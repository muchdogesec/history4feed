from datetime import datetime, timezone
from django.forms import ValidationError
import pytest
from rest_framework import status
from history4feed.app.models import Feed, Job
from unittest.mock import MagicMock, patch

from history4feed.app.serializers import JobSerializer
from history4feed.app.views import feed_post_view

import pytest
from rest_framework import status
from history4feed.app.models import Feed, Job
from unittest.mock import patch



# from .openapi_params import FEED_PARAMS, POST_PARAMS

from history4feed.app.models import Feed, Job
from rest_framework import (
    status,
)

from tests.utils import Transport


@pytest.mark.django_db
def test_create_post_in_feed_success(client, api_schema):
    feed = Feed.objects.create(url="https://example.com/rss.xml", title="Test Feed")
    job = Job.objects.create(feed=feed)

    with (
        patch.object(feed_post_view, "new_create_post_job") as mock_new_create_post_job,
        patch(
            "history4feed.app.views.JobSerializer", wraps=JobSerializer
        ) as mock_job_s_class,
    ):
        mock_new_create_post_job.return_value = job
        url = f"/api/v1/feeds/{feed.id}/posts/"

        payload = {
            "link": "https://example.com/test-post",
            "title": "Test Post",
            "pubdate": "2024-08-20T10:00:00.000Z",
        }

        resp = client.post(url, data=payload, content_type="application/json")
        assert mock_new_create_post_job.call_args[0][1] == feed.id
        assert mock_new_create_post_job.call_args[0][0].data == payload
        assert resp.status_code == status.HTTP_201_CREATED
        mock_job_s_class.assert_called_once_with(job)

        assert resp.data["id"] == str(job.id)
        assert resp.data["feed_id"] == str(job.feed.id)

        api_schema['/api/v1/feeds/{feed_id}/posts/']['POST'].validate_response(Transport.get_st_response(resp))

@pytest.mark.django_db
@pytest.mark.parametrize("historical_backfill", [False, True])
def test_new_create_post_job(feed, historical_backfill):
    posts_data = [
        {
            "link": "https://example.com/test-post",
            "title": "Test Post",
            "pubdate": "2024-08-20T10:00:00.000Z",
        }
    ]
    payload = dict(posts=posts_data)
    request = MagicMock()
    request.data = payload
    with patch(
        "history4feed.app.views.task_helper.new_patch_posts_job"
    ) as mock_new_job:
        job = feed_post_view().new_create_post_job(
            request, feed.id, historical_backfill=historical_backfill
        )
        post = feed.posts.first()
        mock_new_job.assert_called_once_with(
            feed, [post], historical_backfill=historical_backfill
        )
        assert job == mock_new_job.return_value
        assert post.link == posts_data[0]["link"]
        assert post.title == posts_data[0]["title"]
        assert post.feed_id == feed.id

        feed.refresh_from_db()
        expected_pubdate = datetime(2024, 8, 20, 10, tzinfo=timezone.utc)
        assert feed.earliest_item_pubdate == expected_pubdate
        assert feed.latest_item_pubdate == expected_pubdate

        request.data = {"posts": [
            {"link": "https://example.com/newer-post", "title": "Newer post",
             "pubdate": "2024-09-01T00:00:00Z"},
        ]}
        feed_post_view().new_create_post_job(request, feed.id)
        feed.refresh_from_db()
        assert feed.earliest_item_pubdate == expected_pubdate
        assert feed.latest_item_pubdate == datetime(2024, 9, 1, tzinfo=timezone.utc)


@pytest.mark.django_db
def test_new_create_post_job__existing(client, feed_posts):
    feed, (post, *_) = feed_posts
    posts_data = [
        {
            "link": "https://example.com/new-post",
            "title": "New Post",
            "pubdate": "2024-08-20T10:00:00.000Z",
        },
        {
            "link": post.link,  # Same link as existing post
            "title": "Test Post",
            "pubdate": "2024-08-20T10:00:00.000Z",
        }
    ]
    payload = dict(posts=posts_data)
    request = MagicMock()
    request.data = payload
    url = f"/api/v1/feeds/{feed.id}/posts/"
    resp = client.post(url, data=payload, content_type="application/json")
    assert resp.status_code == status.HTTP_400_BAD_REQUEST
    import json
    data = json.loads(resp.content)['details']
    assert isinstance(data['posts'], dict)
    assert 'link' in data['posts']['1']
    assert data['posts']['1']['link'][0] == f'Post at `{post.link}` already exists in feed.'

@pytest.mark.django_db
def test_reindex_feed(client, feed_posts, api_schema):
    feed, posts = feed_posts
    job = Job.objects.create(
        feed=feed,
        extra_data={
            "worker_queue": "backfill",
            "historical_backfill": True,
            "use_scrapfly_asp": False,
        },
    )
    with (
        patch("history4feed.app.views.task_helper.new_patch_posts_job") as mock_new_job,
        patch(
            "history4feed.app.views.JobSerializer",
            wraps=JobSerializer,
        ) as mock_job_s_class,
    ):
        mock_new_job.return_value = job
        resp = client.patch(f"/api/v1/feeds/{feed.id}/posts/reindex/")
        mock_new_job.assert_called_once_with(feed, posts, historical_backfill=True)
        mock_job_s_class.assert_called_once_with(job)
        assert resp.data["id"] == str(job.id)
        assert resp.data["feed_id"] == str(job.feed.id)
        assert resp.data["extra_data"] == {"use_scrapfly_asp": False}
        api_schema['/api/v1/feeds/{feed_id}/posts/reindex/']['PATCH'].validate_response(Transport.get_st_response(resp))

