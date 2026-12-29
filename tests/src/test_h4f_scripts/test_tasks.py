from unittest.mock import MagicMock, patch, call

import celery
import celery.canvas
import pytest
from history4feed.app import models
from history4feed.app.models import Feed, FeedType, FullTextState, FulltextJob, Job, Post
from history4feed.h4fscripts import exceptions
from history4feed.h4fscripts.h4f import PostDict
from history4feed.h4fscripts.task_helper import (
    INITIAL_INDEX_GENERATION_HEADER,
    JobCancelled,
    add_post_to_db,
    create_fulltexts_task_chain,
    backfill_queue,
    new_job,
    new_patch_posts_job,
    get_lock_id,
    remove_lock,
    recover_pending_retrieval_jobs,
    recover_running_retrieval_jobs,
    resume_fulltext_retrieval,
    claim_fulltext,
    mark_old_jobs_as_failed,
    retrieve_full_text,
    retrieve_posts_from_links,
    retrieve_posts_from_serper,
    retrieve_posts_from_url,
    start_job,
    start_post_job,
)
from rest_framework.exceptions import APIException, Throttled
from datetime import UTC, datetime as dt
from .rss_data import atom_example


@pytest.fixture(autouse=True, scope="module")
def celery_eager():
    from history4feed.h4fscripts.celery import app

    app.conf.task_always_eager = True
    app.conf.broker_url = None
    yield
    app.conf.task_always_eager = False


@pytest.mark.django_db
def test_new_job(django_capture_on_commit_callbacks):
    feed = Feed.objects.create(url="https://example.com/rss.xml", title="Test Feed")

    with (
        patch(
            "history4feed.h4fscripts.task_helper.retrieve_posts_from_links.run"
        ) as mock_retrieve_posts,
        patch("history4feed.h4fscripts.task_helper.start_job.run") as mock_start_job,
        patch(
            "history4feed.h4fscripts.task_helper.error_handler.run"
        ) as mock_error_handler,
        patch(
            "history4feed.h4fscripts.task_helper.queue_lock", return_value=True
        ) as mock_queue_lock,
    ):
        with django_capture_on_commit_callbacks(execute=True):
            new_job(feed, include_remote_blogs=False, use_feed_url_only=True)
            mock_start_job.assert_not_called()
        job: Job = mock_queue_lock.call_args[0][1]
        assert job.feed == feed
        mock_queue_lock.assert_called_once_with(feed, job)
        mock_retrieve_posts.assert_called_once_with(mock_start_job.return_value, job.id)
        mock_start_job.assert_called_once_with(job.id)
        mock_error_handler.assert_not_called(), "should not be called unless there is an error"


@pytest.mark.django_db
def test_new_job_with_force_full_fetch():
    from history4feed.app.settings import history4feed_server_settings as settings
    feed = Feed.objects.create(
        url="https://example.com/rss.xml", 
        title="Test Feed",
        latest_item_pubdate=dt(2024, 6, 1, tzinfo=UTC)
    )

    with (
        patch(
            "history4feed.h4fscripts.task_helper.retrieve_posts_from_links.run"
        ) as mock_retrieve_posts,
        patch("history4feed.h4fscripts.task_helper.start_job.run") as mock_start_job,
        patch(
            "history4feed.h4fscripts.task_helper.queue_lock", return_value=True
        ) as mock_queue_lock,
    ):
        new_job(feed, include_remote_blogs=False, use_feed_url_only=True, force_full_fetch=True)
        job: Job = mock_queue_lock.call_args[0][1]
        assert job.feed == feed
        assert job.earliest_item_requested == settings.EARLIEST_SEARCH_DATE
        mock_queue_lock.assert_called_once_with(feed, job)


@pytest.mark.django_db
def test_new_job_without_force_full_fetch():
    from history4feed.app.settings import history4feed_server_settings as settings
    latest_pubdate = dt(2024, 6, 1, tzinfo=UTC)
    feed = Feed.objects.create(
        url="https://example.com/rss.xml", 
        title="Test Feed",
    )
    # Manually set latest_item_pubdate after creation to simulate existing data
    Feed.objects.filter(pk=feed.pk).update(latest_item_pubdate=latest_pubdate)
    feed.refresh_from_db()

    with (
        patch(
            "history4feed.h4fscripts.task_helper.retrieve_posts_from_links.run"
        ) as mock_retrieve_posts,
        patch("history4feed.h4fscripts.task_helper.start_job.run") as mock_start_job,
        patch(
            "history4feed.h4fscripts.task_helper.queue_lock", return_value=True
        ) as mock_queue_lock,
    ):
        new_job(feed, include_remote_blogs=False, use_feed_url_only=True, force_full_fetch=False)
        job: Job = mock_queue_lock.call_args[0][1]
        assert job.feed == feed
        assert job.earliest_item_requested == latest_pubdate
        mock_queue_lock.assert_called_once_with(feed, job)


@pytest.mark.django_db
def test_new_job_full_fetch_without_latest_item_pubdate():
    from history4feed.app.settings import history4feed_server_settings as settings
    feed = Feed.objects.create(
        url="https://example.com/rss.xml", 
        title="Test Feed",
        latest_item_pubdate=None
    )

    with (
        patch(
            "history4feed.h4fscripts.task_helper.retrieve_posts_from_links.run"
        ) as mock_retrieve_posts,
        patch("history4feed.h4fscripts.task_helper.start_job.run") as mock_start_job,
        patch(
            "history4feed.h4fscripts.task_helper.queue_lock", return_value=True
        ) as mock_queue_lock,
    ):
        # When latest_item_pubdate is None, should use EARLIEST_SEARCH_DATE regardless
        new_job(feed, include_remote_blogs=False, use_feed_url_only=True, force_full_fetch=False)
        job: Job = mock_queue_lock.call_args[0][1]
        assert job.feed == feed
        assert job.earliest_item_requested == settings.EARLIEST_SEARCH_DATE
        mock_queue_lock.assert_called_once_with(feed, job)
        assert job.extra_data['use_feed_url_only'] == True


@pytest.mark.django_db
def test_new_job_error_handler_called(django_capture_on_commit_callbacks):
    feed = Feed.objects.create(url="https://example.com/rss.xml", title="Test Feed")

    with (
        patch("history4feed.h4fscripts.task_helper.start_job.run", side_effect=Exception("Start job failed")) as mock_start_job,
        patch(
            "history4feed.h4fscripts.task_helper.error_handler.run"
        ) as mock_error_handler,
        patch(
            "history4feed.h4fscripts.task_helper.queue_lock", return_value=True
        ) as mock_queue_lock,
        pytest.raises(Exception, match="Start job failed"),
    ):
        with django_capture_on_commit_callbacks(execute=True):
            new_job(feed, include_remote_blogs=False, use_feed_url_only=True)
        
    # After the exception, error_handler should have been called
    job: Job = mock_queue_lock.call_args[0][1]
    mock_error_handler.assert_called_once()
    # error_handler is called with positional args: (request, exc, traceback, job_id)
    call_args = mock_error_handler.call_args[0]
    assert call_args[3] == job.id  # job_id is the 4th positional arg
    assert 'Start job failed' in str(call_args[1])  # exc is the 2nd positional arg


@pytest.mark.django_db
def test_job_queue_fail():
    feed = Feed.objects.create(url="https://example.com/rss.xml", title="Test Feed")

    with (
        patch(
            "history4feed.h4fscripts.task_helper.cache.get", return_value={}
        ) as mock_get_cache,
        patch(
            "history4feed.h4fscripts.task_helper.queue_lock", return_value=False
        ) as mock_queue_lock,
        pytest.raises(Throttled),
    ):
        new_job(feed, include_remote_blogs=False, use_feed_url_only=False)
        job: Job = mock_queue_lock.call_args[0][1]
        assert job.extra_data['use_feed_url_only'] == False


@pytest.mark.django_db
@pytest.mark.parametrize("reviewed", [False, True])
def test_new_patch_posts_job(feed_posts, django_capture_on_commit_callbacks, reviewed):
    feed, posts = feed_posts
    digests = {str(posts[0].pk): "a" * 64} if reviewed else None

    with (
        patch(
            "history4feed.h4fscripts.task_helper.retrieve_full_text.run"
        ) as mock_retrieve_full_text,
        # patch("history4feed.h4fscripts.task_helper.start_post_job.run") as mock_start_post_job,
        patch(
            "history4feed.h4fscripts.task_helper.collect_and_schedule_removal.run"
        ) as mock_collect_and_schedule_removal,
        patch(
            "history4feed.h4fscripts.task_helper.error_handler.run"
        ) as mock_error_handler,
        patch(
            "history4feed.h4fscripts.task_helper.queue_lock", return_value=True
        ) as mock_queue_lock,
    ):
        with django_capture_on_commit_callbacks(execute=True):
            job = new_patch_posts_job(
                feed, posts, include_remote_blogs=False, expected_html_digests=digests
            )
            mock_retrieve_full_text.assert_not_called()
        job.refresh_from_db()
        assert job.extra_data.get("expected_html_digests") == digests
        assert job.feed == feed
        mock_queue_lock.assert_called_once_with(feed, job)
        # assert job.state == models.JobState.RUNNING

        [
            models.FulltextJob.objects.get(pk=call[0][0]).post.id
            for call in mock_retrieve_full_text.call_args_list
        ] == [post.id for post in posts]

        mock_collect_and_schedule_removal.assert_called_once_with(job.id)
        mock_error_handler.assert_not_called(), "should not be called unless there is an error"


@pytest.mark.django_db
def test_start_post_job_already_cancelled():
    job_obj = models.Job.objects.create(
        feed=Feed.objects.create(url="https://example.com/rss.xml", title="Test Feed"),
        state=models.JobState.PENDING,
    )
    job_obj.update_state(models.JobState.CANCELLED)
    with (
        patch(
            "history4feed.h4fscripts.task_helper.queue_lock", return_value=True
        ) as mock_queue_lock,
    ):
        result = start_post_job.si(job_obj.id).delay()
        assert result.get() == False
        mock_queue_lock.assert_not_called()

@pytest.mark.django_db
def test_start_post_job_retries_until_queue_no_longer_locked():
    job_obj = models.Job.objects.create(
        feed=Feed.objects.create(url="https://example.com/rss.xml", title="Test Feed"),
        state=models.JobState.PENDING,
    )
    with (
        patch(
            "history4feed.h4fscripts.task_helper.queue_lock",
            side_effect=[False, False, True],
        ) as mock_queue_lock,
    ):
        result = start_post_job.si(job_obj.id).delay()
        job_obj.refresh_from_db()
        assert result.get() == True
        assert job_obj.state == models.JobState.RUNNING
        mock_queue_lock.assert_called()
        assert len(mock_queue_lock.call_args_list) == 3


@pytest.mark.django_db
def test_start_job__search_index():
    job_obj = models.Job.objects.create(
        feed=Feed.objects.create(
            url="https://example.com/rss.xml",
            title="Test Feed",
            feed_type=models.FeedType.SEARCH_INDEX,
        ),
        state=models.JobState.PENDING,
    )
    result = start_job(job_obj.id)
    assert result == [job_obj.feed.url]
    job_obj.refresh_from_db()
    assert job_obj.state == models.JobState.RUNNING


@pytest.mark.django_db
def test_start_job__atom_or_rss():
    job_obj = models.Job.objects.create(
        feed=Feed.objects.create(
            url="https://example.com/rss.xml",
            title="Test Feed",
            feed_type=models.FeedType.RSS,
        ),
        state=models.JobState.PENDING,
        extra_data={"use_feed_url_only": False},
    )
    with patch(
        "history4feed.h4fscripts.wayback_helpers.get_wayback_urls"
    ) as mock_get_wayback_urls:
        result = start_job(job_obj.id)
        assert result == mock_get_wayback_urls.return_value
        job_obj.refresh_from_db()
        assert job_obj.state == models.JobState.RUNNING


@pytest.mark.django_db
def test_start_job__atom_or_rss__use_feed_url_only():
    job_obj = models.Job.objects.create(
        feed=Feed.objects.create(
            url="https://example.com/rss.xml",
            title="Test Feed",
            feed_type=models.FeedType.RSS,
        ),
        state=models.JobState.PENDING,
        extra_data={"use_feed_url_only": True},
    )
    with patch(
        "history4feed.h4fscripts.wayback_helpers.get_wayback_urls"
    ) as mock_get_wayback_urls:
        result = start_job(job_obj.id)
        assert result == [job_obj.feed.url]
        mock_get_wayback_urls.assert_not_called()
        job_obj.refresh_from_db()
        assert job_obj.state == models.JobState.RUNNING


@pytest.mark.django_db
def test_start_job__atom_or_rss__fails():
    job_obj = models.Job.objects.create(
        feed=Feed.objects.create(
            url="https://example.com/rss.xml",
            title="Test Feed",
            feed_type=models.FeedType.RSS,
        ),
        state=models.JobState.PENDING,
    )
    with patch(
        "history4feed.h4fscripts.wayback_helpers.get_wayback_urls",
        side_effect=Exception,
    ) as mock_get_wayback_urls:
        result = start_job(job_obj.id)
        assert result == []
        job_obj.refresh_from_db()
        assert job_obj.state == models.JobState.FAILED


@pytest.mark.parametrize(
    "feed_type",
    [
        models.FeedType.RSS,
        models.FeedType.ATOM,
        models.FeedType.SEARCH_INDEX,
    ],
)
@pytest.mark.django_db
def test_retrieve_posts_from_links(feed_type):
    job_obj = models.Job.objects.create(
        feed=Feed.objects.create(
            url="https://example.com/rss.xml",
            title="Test Feed",
            feed_type=feed_type,
        ),
        state=models.JobState.PENDING,
    )
    chains = [MagicMock(), MagicMock()]
    with (
        patch(
            "history4feed.h4fscripts.task_helper.retrieve_posts_from_serper",
            return_value=MagicMock(),
        ) as mock_retrieve_serp,
        patch(
            "history4feed.h4fscripts.task_helper.retrieve_posts_from_url",
            return_value=[{}, MagicMock(), None],
        ) as mock_retrieve_rss,
        patch(
            "history4feed.h4fscripts.task_helper.create_fulltexts_task_chain",
            side_effect=chains,
        ) as mock_ft_chain,
        patch("history4feed.h4fscripts.task_helper.celery.chord") as mock_chord,
        patch.object(retrieve_posts_from_links, 'replace') as mock_replace,
    ):
        retrieve_posts_from_links.run(
            ["https://goo.gl", "http://example.com"], job_obj.id
        )
        job_obj.refresh_from_db()
        assert job_obj.feed.freshness == job_obj.run_datetime
        if job_obj.feed.feed_type == models.FeedType.SEARCH_INDEX:
            mock_retrieve_serp.assert_has_calls(
                [
                    call(job_obj.feed, job_obj, "https://goo.gl"),
                    call(job_obj.feed, job_obj, "http://example.com"),
                ]
            )
            mock_ft_chain.call_count == 2
            mock_ft_chain.assert_called_with(
                job_obj.id, mock_retrieve_serp.return_value, queue=None
            )
        else:
            mock_retrieve_rss.assert_has_calls(
                [
                    call(
                        "https://goo.gl",
                        job_obj.feed,
                        job_obj,
                    ),
                    call("http://example.com", job_obj.feed, job_obj),
                ]
            )
            mock_ft_chain.call_count == 2
            mock_ft_chain.assert_called_with(
                job_obj.id, mock_retrieve_rss.return_value[1], queue=None
            )
        
        mock_chord.assert_called_once()
        args = mock_chord.call_args[0]
        assert args[0] == chains
        mock_replace.assert_called_once_with(mock_chord.return_value)


@pytest.mark.django_db
def test_first_index_persists_all_posts_before_bounded_dispatch(feed_posts):
    feed, posts = feed_posts
    job = Job.objects.create(
        feed=feed,
        state=models.JobState.RUNNING,
        dispatch_after=dt.now(UTC),
        extra_data={"initial_index": True, "worker_queue": "backfill"},
    )
    sources = ["https://archive.example.org/rss", feed.url]
    with (
        patch(
            "history4feed.h4fscripts.task_helper.retrieve_posts_from_url",
            side_effect=[({}, posts[:1], None), ({}, posts[1:], None)],
        ) as retrieve,
        patch("history4feed.h4fscripts.task_helper.celery.chord") as chord,
        patch.object(retrieve_posts_from_links, "replace") as replace,
    ):
        retrieve_posts_from_links.run(sources, job.id)

    assert [call.args[0] for call in retrieve.call_args_list] == sources
    assert set(FulltextJob.objects.filter(job=job).values_list("post_id", flat=True)) == {
        post.pk for post in posts
    }
    job.refresh_from_db()
    assert job.extra_data["fulltext_ready"] is True
    chord.assert_not_called()
    dispatch = replace.call_args.args[0]
    assert dispatch.task == resume_fulltext_retrieval.name
    assert dispatch.args == (job.id,)
    assert dispatch.options["queue"] == "backfill"


@pytest.mark.django_db
def test_first_index_dispatches_a_complete_manifest_in_bounded_turns(feed):
    from history4feed.h4fscripts.task_helper import collect_and_schedule_removal

    job = Job.objects.create(
        feed=feed, state=models.JobState.RUNNING, dispatch_after=dt.now(UTC),
        extra_data={
            "initial_index": True, "fulltext_ready": True,
            "worker_queue": "backfill", "use_scrapfly_asp": False,
        },
    )
    for index in range(33):
        url = f"https://example.net/body/{index}"
        post = Post.objects.create(feed=feed, title=str(index), link=url, pubdate=dt.now(UTC))
        FulltextJob.objects.create(job=job, post=post, link=url)

    with patch(
        "history4feed.h4fscripts.task_helper.h4f.get_full_text_with_preview",
        return_value=("<p>Publisher article body</p>", "text/html", None),
    ) as fetch:
        for generation, expected_count in enumerate([16, 16, 1]):
            with patch.object(resume_fulltext_retrieval, "replace") as replace:
                for _ in range(2):
                    with patch.object(resume_fulltext_retrieval.request, "headers", {
                        INITIAL_INDEX_GENERATION_HEADER: generation,
                    }):
                        resume_fulltext_retrieval.run(job.id)
            replace.assert_called_once()
            workflow = replace.call_args.args[0]
            body_tasks = workflow.tasks[:-1]
            assert len(body_tasks) == expected_count
            assert workflow.tasks[-1].task == resume_fulltext_retrieval.name
            assert workflow.tasks[-1].args == (job.id,)
            assert workflow.tasks[-1].options["headers"] == {
                INITIAL_INDEX_GENERATION_HEADER: generation + 1,
            }
            assert all(unit.options["queue"] == "backfill" for unit in workflow.tasks)
            for unit in body_tasks:
                unit.apply(throw=True)
        assert fetch.call_count == 33

    assert job.fulltext_jobs.filter(status=FullTextState.RETRIEVED).count() == 33
    with patch.object(resume_fulltext_retrieval, "replace") as replace:
        resume_fulltext_retrieval.run(job.id, 3)
        resume_fulltext_retrieval.run(job.id, 3)
    replace.assert_called_once()
    assert replace.call_args.args[0].task == collect_and_schedule_removal.name
    replace.call_args.args[0].apply(throw=True)
    job.refresh_from_db()
    assert job.state == models.JobState.SUCCESS


@pytest.mark.django_db
def test_create_fulltexts_task_chain(feed_posts):
    feed, posts = feed_posts
    job_obj = models.Job.objects.create(
        feed=feed,
        state=models.JobState.PENDING,
    )

    with (
        patch(
            "history4feed.h4fscripts.task_helper.retrieve_full_text.run"
        ) as mock_retrieve_ft,
    ):
        chain = create_fulltexts_task_chain(job_obj.id, posts)
        chain.apply_async()
        assert isinstance(chain, (celery.chain, celery.canvas._chain)), type(chain)
        fts = models.FulltextJob.objects.filter(job_id=job_obj.id)
        mock_retrieve_ft.assert_has_calls([call(ft.pk) for ft in fts], any_order=True)


@pytest.mark.django_db
def test_retrieve_posts_from_serper():
    job_obj = models.Job.objects.create(
        feed=Feed.objects.create(
            url="https://example.com/rss.xml",
            title="Test Feed",
            feed_type=models.FeedType.SEARCH_INDEX,
            freshness=dt(2024, 1, 1, tzinfo=UTC),
        ),
        state=models.JobState.PENDING,
        earliest_item_requested=dt(2023, 1, 2, tzinfo=UTC),
    )
    with (
        patch(
            "history4feed.h4fscripts.task_helper.fetch_posts_links_with_serper",
            return_value={
                post.link: post
                for post in [
                    PostDict(
                        title="random title",
                        link="https://example.com/post/1",
                        pubdate=dt.now(UTC),
                    ),
                    PostDict(
                        title="random title",
                        link="https://example.com/post/2",
                        pubdate=dt.now(UTC)
                    ),
                    PostDict(
                        title="random title",
                        link="https://example.com/post/3",
                        pubdate=dt.now(UTC)
                    ),
                    PostDict(
                        title="random title",
                        link="https://example.com/post/4",
                        pubdate=dt.now(UTC)
                    ),
                ]
            },
        ) as mock_fetch,
        patch(
            "history4feed.h4fscripts.task_helper.add_post_to_db",
            side_effect=add_post_to_db,
        ) as mock_add_post_to_db,
    ):
        url = "https://example.net"
        results = retrieve_posts_from_serper(job_obj.feed, job_obj, url)
        mock_fetch.assert_called_once_with(
            url, from_time=dt(2023, 1, 2, tzinfo=UTC), to_time=job_obj.run_datetime
        )
        assert len(results) == 4
        mock_add_post_to_db.call_count == 4

def test_retrieve_posts_from_url():
    pass


@pytest.fixture
def dummy_feed():
    return MagicMock(spec=Feed)


@pytest.fixture
def dummy_job():
    job = MagicMock(spec=Job)
    job.is_cancelled.return_value = False
    return job


@patch("history4feed.h4fscripts.task_helper.add_post_to_db")
@patch("history4feed.h4fscripts.task_helper.h4f.parse_posts_from_rss_feed")
@patch("history4feed.h4fscripts.task_helper.h4f.parse_feed_from_content")
@patch("history4feed.h4fscripts.task_helper.h4f.fetch_page_with_retries")
@patch("history4feed.h4fscripts.task_helper.time.sleep")
def test_retrieve_posts_rss_success(mock_sleep, mock_fetch, mock_parse_feed, mock_parse_rss, mock_add_post, dummy_feed, dummy_job):
    url = "https://example.com/rss"

    mock_fetch.return_value = (b"<xml>RSS</xml>", "text/xml", url)
    mock_parse_feed.return_value = {"feed_type": FeedType.RSS}
    mock_parse_rss.return_value = {"1": {"title": "Post 1"}, "2": {"title": "Post 2"}}
    post1 = MagicMock(spec=Post)
    post2 = MagicMock(spec=Post)
    mock_add_post.side_effect = [post1, post2]

    parsed_feed, all_posts, error = retrieve_posts_from_url(url, dummy_feed, dummy_job)

    assert parsed_feed['feed_type'] == FeedType.RSS
    assert all_posts == [post1, post2]
    assert error is None
    mock_fetch.assert_called_once_with(url)
    dummy_feed.save.assert_called_once()


@patch("history4feed.h4fscripts.task_helper.add_post_to_db")
@patch("history4feed.h4fscripts.task_helper.h4f.parse_posts_from_atom_feed")
@patch("history4feed.h4fscripts.task_helper.h4f.parse_feed_from_content")
@patch("history4feed.h4fscripts.task_helper.h4f.fetch_page_with_retries")
@patch("time.sleep")
def test_retrieve_posts_atom_success(mock_sleep, mock_fetch, mock_parse_feed, mock_parse_atom, mock_add_post, dummy_feed, dummy_job):
    url = "https://example.com/atom"
    mock_fetch.return_value = (b"<xml>ATOM</xml>", "text/xml", url)
    mock_parse_feed.return_value = {"feed_type": FeedType.ATOM}
    mock_parse_atom.return_value = {"1": {"title": "A1"}}
    post = MagicMock(spec=Post)
    mock_add_post.return_value = post

    parsed_feed, all_posts, error = retrieve_posts_from_url(url, dummy_feed, dummy_job)

    assert parsed_feed['feed_type'] == FeedType.ATOM
    assert all_posts == [post]
    assert error is None


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("direct_poll", "destination_tracked", "allow_redirected_post"),
    [(True, False, True), (False, False, False), (True, True, False)],
)
def test_retrieve_posts_checks_domain_after_feed_redirect(
    direct_poll, destination_tracked, allow_redirected_post
):
    feed = Feed.objects.create(url="https://old.example.com/feed.xml", title="Test Feed")
    job = Job.objects.create(feed=feed, include_remote_blogs=False)
    resolved_url = "https://publisher.example.org/atom.xml"
    if destination_tracked:
        Feed.objects.create(url=resolved_url, title="Existing destination feed")
    requested_url = feed.url if direct_poll else "https://archive.example.net/feed.xml"
    configured_post = "https://old.example.com/original"
    redirected_post = "https://publisher.example.org/new"
    unrelated_post = "https://elsewhere.example.net/unrelated"
    parsed_posts = {
        link: PostDict(title=link, link=link, pubdate=dt.now(UTC))
        for link in (configured_post, redirected_post, unrelated_post)
    }

    with (
        patch(
            "history4feed.h4fscripts.task_helper.h4f.fetch_page_with_retries",
            return_value=(b"atom", "application/atom+xml", resolved_url),
        ),
        patch(
            "history4feed.h4fscripts.task_helper.h4f.parse_feed_from_content",
            return_value={"feed_type": FeedType.ATOM},
        ),
        patch(
            "history4feed.h4fscripts.task_helper.h4f.parse_posts_from_atom_feed",
            return_value=parsed_posts,
        ) as parse_posts,
    ):
        _, posts, error = retrieve_posts_from_url(requested_url, feed, job)

    assert error is None
    parse_posts.assert_called_once_with(resolved_url, b"atom")
    assert [post.link for post in posts] == (
        [configured_post, redirected_post] if allow_redirected_post else [configured_post]
    )
    assert set(job.fulltext_jobs.filter(status=FullTextState.SKIPPED).values_list(
        "link", flat=True
    )) == ({unrelated_post} if allow_redirected_post else {redirected_post, unrelated_post})


@patch("history4feed.h4fscripts.task_helper.h4f.fetch_page_with_retries")
@patch("history4feed.h4fscripts.task_helper.h4f.parse_feed_from_content")
@patch("time.sleep")
def test_retrieve_posts_unknown_feedtype(mock_sleep, mock_parse_feed, mock_fetch, dummy_feed, dummy_job):
    url = "https://unknown.feed"
    mock_fetch.return_value = (b"<xml>???</xml>", "text/xml", url)
    mock_parse_feed.return_value = {"feed_type": "UNKNOWN"}

    _, _, err = retrieve_posts_from_url(url, dummy_feed, dummy_job)
    assert isinstance(err,  exceptions.UnknownFeedtypeException)


@patch("history4feed.h4fscripts.task_helper.h4f.fetch_page_with_retries")
def test_retrieve_posts_job_cancelled(mock_fetch, dummy_feed, dummy_job):
    dummy_job.is_cancelled.return_value = True
    url = "https://cancel.test"

    _, _, err =retrieve_posts_from_url(url, dummy_feed, dummy_job)
    assert isinstance(err,  JobCancelled)


@patch("history4feed.h4fscripts.task_helper.h4f.fetch_page_with_retries", side_effect=ConnectionError("Timeout"))
@patch("time.sleep")
def test_retrieve_posts_connection_error_retries(mock_sleep, mock_fetch, dummy_feed, dummy_job, settings):
    settings.REQUEST_RETRY_COUNT = 3
    settings.WAYBACK_SLEEP_SECONDS = 1

    url = "https://retry.fail"

    parsed_feed, all_posts, error = retrieve_posts_from_url(url, dummy_feed, dummy_job)

    assert parsed_feed == {}
    assert all_posts == []
    assert isinstance(error, ConnectionError)
    assert mock_fetch.call_count == 3
    assert mock_sleep.call_count == 2  # called only after the first attempt fails


@pytest.mark.parametrize(
    ("options", "attempts", "fetch_options"),
    [
        ({"use_feed_url_only": True}, 2, {"retry_count": 0, "timeout": (10, 90)}),
        ({"use_feed_url_only": True, "force_full_fetch": True}, 5, {}),
        ({"use_feed_url_only": True, "historical_backfill": True}, 5, {}),
        ({"use_feed_url_only": False}, 5, {}),
    ],
)
@patch("history4feed.h4fscripts.task_helper.h4f.fetch_page_with_retries", side_effect=ConnectionError("Timeout"))
@patch("history4feed.h4fscripts.task_helper.time.sleep")
def test_scheduled_discovery_has_one_bounded_retry(
    mock_sleep, mock_fetch, dummy_feed, dummy_job, settings, options, attempts, fetch_options,
):
    settings.HISTORY4FEED_SETTINGS = {**getattr(settings, "HISTORY4FEED_SETTINGS", {}), "REQUEST_RETRY_COUNT": 5}
    dummy_job.extra_data = options
    url = "https://example.test/rss"

    parsed, posts, error = retrieve_posts_from_url(url, dummy_feed, dummy_job)

    assert parsed == {}
    assert posts == []
    assert isinstance(error, ConnectionError)
    assert mock_fetch.call_count == attempts
    assert mock_sleep.call_count == attempts - 1
    mock_fetch.assert_called_with(url, **fetch_options)


@pytest.mark.parametrize(("status", "attempts"), [(401, 1), (403, 1), (404, 1), (410, 1), (429, 2), (503, 2)])
@patch("history4feed.h4fscripts.task_helper.time.sleep")
@patch("history4feed.h4fscripts.h4f.requests.Session.get")
def test_scheduled_discovery_retries_only_transient_http_failures(
    mock_get, mock_sleep, dummy_feed, dummy_job, settings, status, attempts,
):
    settings.HISTORY4FEED_SETTINGS = {
        **settings.HISTORY4FEED_SETTINGS, "REQUEST_RETRY_COUNT": 5, "SCRAPFLY_APIKEY": "",
    }
    dummy_job.extra_data = {"use_feed_url_only": True}
    mock_get.return_value.ok = False
    mock_get.return_value.status_code = status

    parsed, posts, error = retrieve_posts_from_url("https://example.test/rss", dummy_feed, dummy_job)

    assert parsed == {} and posts == []
    assert isinstance(error, ConnectionError)
    assert error.__cause__.status_code == status
    assert mock_get.call_count == attempts
    assert mock_sleep.call_count == attempts - 1


@patch("history4feed.h4fscripts.task_helper.h4f.fetch_page_with_retries")
@patch("history4feed.h4fscripts.task_helper.add_post_to_db")
@patch("time.sleep")
def test_retrieve_posts_connection_error_successful_after_retry(mock_sleep, mock_add_post, mock_fetch, dummy_feed, dummy_job, settings):
    settings.REQUEST_RETRY_COUNT = 3
    settings.WAYBACK_SLEEP_SECONDS = 1
    url = "https://retry.fail"

    mock_fetch.side_effect = [
        ConnectionError("Timeout"),
        ConnectionError("Timeout"),
        (atom_example.encode("utf-8"), "text/xml", url)
    ]

    parsed_feed, all_posts, error = retrieve_posts_from_url(url, dummy_feed, dummy_job)
    assert parsed_feed == {
        "description": "ATOM -- Contains decoded html inside CDATA tags -- PARTIAL CONTENT ONLY",
        "title": "Your awesome title",
        "feed_type": "atom",
        "url": "https://retry.fail",
    }
    mock_add_post.assert_called()
    assert mock_add_post.call_count == 7
    assert len(all_posts) == 7
    assert mock_fetch.call_count == 3
    assert mock_sleep.call_count == 2  # called only after the first attempt fails


@patch("history4feed.h4fscripts.task_helper.h4f.fetch_page_with_retries", side_effect=ValueError("boom"))
@patch("time.sleep")
def test_retrieve_posts_general_exception(mock_sleep, mock_fetch, dummy_feed, dummy_job):
    url = "https://explode.me"
    parsed_feed, all_posts, error = retrieve_posts_from_url(url, dummy_feed, dummy_job)

    assert parsed_feed == {}
    assert all_posts == []
    assert isinstance(error, ValueError)
    assert mock_fetch.call_count == 1


@pytest.fixture
def dummy_ftjob(dummy_post):
    ftjob = MagicMock(spec=FulltextJob)
    ftjob.post = dummy_post
    ftjob.pk = 1
    ftjob.status = None
    ftjob.error_str = ""
    ftjob.job.extra_data = {"use_scrapfly_asp": False}
    return ftjob
@pytest.fixture
def dummy_post():
    post = MagicMock(spec=Post)
    post.link = "https://example.com/article"
    return post

@patch("history4feed.h4fscripts.task_helper.logger")
@patch("history4feed.h4fscripts.task_helper.h4f.get_full_text_with_preview")
@patch("history4feed.h4fscripts.task_helper.models.FulltextJob.objects.get")
@pytest.mark.parametrize("use_scrapfly_asp", [True, False])
def test_retrieve_full_text_success(mock_get_job, mock_get_full_text, mock_logger, dummy_ftjob, use_scrapfly_asp):
    mock_get_job.return_value = dummy_ftjob
    dummy_ftjob.is_cancelled.return_value = False
    mock_get_full_text.return_value = ("<p>Content</p>", "text/html", "https://cdn.example.com/preview.jpg")
    dummy_ftjob.job.extra_data = {"use_scrapfly_asp": use_scrapfly_asp}

    retrieve_full_text(dummy_ftjob.pk)

    mock_get_full_text.assert_called_once_with(dummy_ftjob.post.link, use_scrapfly_asp=use_scrapfly_asp)
    assert dummy_ftjob.status == FullTextState.RETRIEVED
    assert dummy_ftjob.error_str == ""
    assert dummy_ftjob.post.description == "<p>Content</p>"
    assert dummy_ftjob.post.content_type == "text/html"
    assert dummy_ftjob.post.og_image_url == "https://cdn.example.com/preview.jpg"
    assert dummy_ftjob.post.is_full_text is True
    dummy_ftjob.save.assert_called_once()
    dummy_ftjob.post.save.assert_called_once()


@pytest.mark.django_db
def test_retrieve_full_text_preserves_capture_with_large_inline_image(feed_posts):
    feed, (post, _) = feed_posts
    job = Job.objects.create(
        feed=feed,
        state=models.JobState.RUNNING,
        extra_data={"use_scrapfly_asp": False},
    )
    fulltext_job = FulltextJob.objects.create(post=post, job=job, link=post.link)
    encoded_image = "AAAA" * (1100 * 1024)
    article = f'<p>Article text</p><img src="data:image/png;base64,{encoded_image}">'

    with patch(
        "history4feed.h4fscripts.task_helper.h4f.get_full_text_with_preview",
        return_value=(article, "text/html", None),
    ):
        retrieve_full_text(fulltext_job.pk)

    fulltext_job.refresh_from_db()
    post.refresh_from_db()
    assert fulltext_job.status == FullTextState.RETRIEVED
    assert post.is_full_text is True
    assert post.description == article


@pytest.mark.parametrize("matches", [True, False])
@pytest.mark.parametrize("source", ["direct", "archive", "archive_pdf", "syndicated"])
def test_retrieve_full_text_checks_reviewed_html_before_saving(dummy_ftjob, matches, source):
    from hashlib import sha256

    content_type = "application/pdf" if source == "archive_pdf" else "text/html"
    article = (
        '<body id="readabilityBody">JVBERi0xLjcKJSVFT0YK</body>'
        if source == "archive_pdf" else "<p>Reviewed article</p>"
    )
    reviewed = article if matches else "<p>Different article</p>"
    dummy_ftjob.post_id = 5
    dummy_ftjob.post.description = "<p>Previously stored article</p>"
    dummy_ftjob.is_cancelled.return_value = False
    dummy_ftjob.job.extra_data = {
        "use_scrapfly_asp": False,
        "expected_html_digests": {"5": sha256(reviewed.encode()).hexdigest()},
    }
    fetch_method = "get_full_text_with_preview"
    if source in ("archive", "archive_pdf"):
        dummy_ftjob.job.extra_data["reviewed_archive_timestamps"] = {"5": "20261202075031"}
        fetch_method = "get_reviewed_archive_text"
    elif source == "syndicated":
        fetch_method = "get_reviewed_syndicated_text"
    with (
        patch("history4feed.h4fscripts.task_helper.models.FulltextJob.objects.get", return_value=dummy_ftjob),
        patch(f"history4feed.h4fscripts.task_helper.h4f.{fetch_method}", return_value=(article, content_type, None)),
    ):
        retrieve_full_text(dummy_ftjob.pk)

    if matches:
        assert dummy_ftjob.status == FullTextState.RETRIEVED
        assert dummy_ftjob.post.description == article
        assert dummy_ftjob.post.content_type == content_type
        dummy_ftjob.post.save.assert_called_once()
    else:
        assert dummy_ftjob.status == FullTextState.FAILED
        assert dummy_ftjob.post.description == "<p>Previously stored article</p>"
        dummy_ftjob.post.save.assert_not_called()


@patch("history4feed.h4fscripts.task_helper.models.FulltextJob.objects.get")
def test_retrieve_full_text_cancelled(mock_get_job, dummy_ftjob):
    mock_get_job.return_value = dummy_ftjob
    dummy_ftjob.is_cancelled.return_value = True

    retrieve_full_text(dummy_ftjob.pk)

    assert dummy_ftjob.status == FullTextState.CANCELLED
    assert "cancelled" in dummy_ftjob.error_str.lower()
    dummy_ftjob.save.assert_called_once()
    dummy_ftjob.post.save.assert_not_called()


@patch("history4feed.h4fscripts.task_helper.h4f.get_full_text_with_preview", side_effect=Exception("boom"))
@patch("history4feed.h4fscripts.task_helper.models.FulltextJob.objects.get")
def test_retrieve_full_text_exception(mock_get_job, mock_get_text, dummy_ftjob):
    mock_get_job.return_value = dummy_ftjob
    dummy_ftjob.is_cancelled.return_value = False

    retrieve_full_text(dummy_ftjob.pk)

    assert dummy_ftjob.status == FullTextState.FAILED
    assert dummy_ftjob.error_str == "boom"
    dummy_ftjob.save.assert_called_once()
    dummy_ftjob.post.save.assert_not_called()


@patch("history4feed.h4fscripts.task_helper.logger")
@patch(
    "history4feed.h4fscripts.task_helper.h4f.get_full_text_with_preview",
    return_value=("<p>Content</p>", "text/html", "https://cdn.example.com/preview.jpg"),
)
@patch("history4feed.h4fscripts.task_helper.models.FulltextJob.objects.get")
def test_retrieve_full_text_post_save_exception(
    mock_get_job, mock_get_text, mock_logger, dummy_ftjob
):
    mock_get_job.return_value = dummy_ftjob
    dummy_ftjob.is_cancelled.return_value = False
    dummy_ftjob.post.save.side_effect = Exception("db write failed")
    dummy_ftjob.job.extra_data = {"use_scrapfly_asp": False}

    retrieve_full_text(dummy_ftjob.pk)

    assert dummy_ftjob.status == FullTextState.FAILED
    assert dummy_ftjob.error_str == "Error saving fulltext: db write failed"
    dummy_ftjob.save.assert_called_once()
    dummy_ftjob.post.save.assert_called_once()
    mock_logger.error.assert_called_once()


@patch("history4feed.h4fscripts.task_helper.h4f.get_full_text_with_preview")
@patch("history4feed.h4fscripts.task_helper.models.FulltextJob.objects.get")
def test_retrieve_full_text_soft_timeout(mock_get_job, mock_get_text, dummy_ftjob):
    from celery.exceptions import SoftTimeLimitExceeded
    mock_get_job.return_value = dummy_ftjob
    dummy_ftjob.is_cancelled.return_value = False
    mock_get_text.side_effect = SoftTimeLimitExceeded()

    retrieve_full_text(dummy_ftjob.pk)

    assert dummy_ftjob.status == FullTextState.TIMED_OUT
    assert "timed out" in dummy_ftjob.error_str.lower()
    assert "SoftTimeLimitExceeded" in dummy_ftjob.error_str
    dummy_ftjob.save.assert_called_once()
    dummy_ftjob.post.save.assert_not_called()


@patch("history4feed.h4fscripts.task_helper.h4f.get_full_text_with_preview")
@patch("history4feed.h4fscripts.task_helper.models.FulltextJob.objects.get")
def test_retrieve_full_text_hard_timeout(mock_get_job, mock_get_text, dummy_ftjob):
    from celery.exceptions import TimeLimitExceeded
    mock_get_job.return_value = dummy_ftjob
    dummy_ftjob.is_cancelled.return_value = False
    mock_get_text.side_effect = TimeLimitExceeded()

    retrieve_full_text(dummy_ftjob.pk)

    assert dummy_ftjob.status == FullTextState.TIMED_OUT
    assert "timed out" in dummy_ftjob.error_str.lower()
    assert "TimeLimitExceeded" in dummy_ftjob.error_str
    dummy_ftjob.save.assert_called_once()
    dummy_ftjob.post.save.assert_not_called()

@pytest.mark.django_db
def test_add_post_to_db__logs_failure(jobs):
    job = jobs[0]
    job.include_remote_blogs = True
    feed = job.feed

    mdict = PostDict('http://example.com/post', '', dt(2024, 1, 1, tzinfo=UTC), '', [])

    with (
        patch(
            "history4feed.h4fscripts.task_helper.models.Post.objects.get_or_create",
            side_effect=ValueError('failed because of unreasonable reasons'),
        ) as mock_get_or_create,
    ):
        post = add_post_to_db(feed, job, mdict)
        assert post == None
        ft_jobs = models.FulltextJob.objects.filter(job_id=job.id, link=mdict.link)
        assert len(ft_jobs) == 1
        assert ft_jobs[0].status == FullTextState.FAILED
        assert ft_jobs[0].error_str == 'add post to db failed: failed because of unreasonable reasons'



@pytest.mark.django_db
def test_add_post_to_db__truncates_title(jobs):
    job = jobs[0]
    job.include_remote_blogs = True
    feed = job.feed

    orig_title = 'random bs+'*50
    mdict = PostDict('http://example.com/post', orig_title, dt.now(UTC), '', [])
    post = add_post_to_db(feed, job, mdict)
    assert post.title <= orig_title
    assert orig_title.startswith(post.title)
    assert len(post.title) <= 300



def test_retrieval_cleanup_passes_exact_owner_to_shared_cache():
    job = MagicMock()
    with patch("history4feed.h4fscripts.task_helper.caches") as caches:
        backend = caches.__getitem__.return_value
        remove_lock(job)

    backend.change_lock.assert_called_once_with(
        get_lock_id(job.feed),
        {"feed_id": str(job.feed_id), "job_id": str(job.id)},
    )


def test_retrieval_cleanup_preserves_extraction_lock_with_same_job_id(settings):
    from django.core.cache import cache

    settings.CACHES = {
        "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"},
    }

    job = MagicMock()
    job.id = "job-id"
    job.feed.id = job.feed_id = "feed-id"
    key = get_lock_id(job.feed)
    owner = {"feed_id": str(job.feed_id), "job_id": str(job.id)}
    cache.set(key, {**owner, "stage": "extraction"})
    try:
        assert not remove_lock(job)
        assert cache.get(key) == {**owner, "stage": "extraction"}
        cache.set(key, owner)
        assert remove_lock(job)
        assert cache.get(key) is None
    finally:
        cache.delete(key)



@pytest.mark.parametrize("cancel_on_startup", [False, True])
def test_worker_ready_respects_retrieval_recovery_policy(settings, cancel_on_startup):
    settings.HISTORY4FEED_SETTINGS = {
        **settings.HISTORY4FEED_SETTINGS,
        "CANCEL_JOBS_ON_WORKER_READY": cancel_on_startup,
    }
    with patch("history4feed.h4fscripts.task_helper.models.Job.objects") as jobs:
        mark_old_jobs_as_failed()
    if cancel_on_startup:
        jobs.filter.assert_called_once_with(
            state__in=[models.JobState.PENDING, models.JobState.RUNNING]
        )
        jobs.filter.return_value.update.assert_called_once_with(
            state=models.JobState.CANCELLED,
            info="job cancelled automatically on server startup",
        )
    else:
        jobs.filter.assert_not_called()



@pytest.mark.parametrize(
    ("metadata", "expected"),
    [
        ({"force_full_fetch": False, "use_feed_url_only": True}, None),
        ({"force_full_fetch": True, "use_feed_url_only": True}, "backfill"),
        ({"force_full_fetch": False, "use_feed_url_only": False}, "backfill"),
        ({"historical_backfill": True}, "backfill"),
        ({}, None),
    ],
)
def test_only_historical_retrieval_uses_backfill_queue(settings, metadata, expected):
    settings.HISTORY4FEED_SETTINGS = {
        **settings.HISTORY4FEED_SETTINGS, "BACKFILL_QUEUE": "backfill"
    }
    assert backfill_queue(metadata) == expected
    assert metadata.get("worker_queue") == expected



@pytest.mark.django_db
@pytest.mark.parametrize("is_patch", [False, True])
def test_recover_pending_retrieval_republishes_after_commit(
    feed_posts, is_patch, django_capture_on_commit_callbacks
):
    from datetime import timedelta

    feed, posts = feed_posts
    with patch("history4feed.h4fscripts.task_helper.queue_lock", return_value=True):
        if is_patch:
            job = new_patch_posts_job(feed, posts)
        else:
            job = new_job(feed, include_remote_blogs=False, use_feed_url_only=True)

    assert job.dispatch_after > dt.now(UTC)
    if is_patch:
        assert job.extra_data["patch_post_ids"] == [str(post.id) for post in posts]

    with patch("history4feed.h4fscripts.task_helper.publish_retrieval") as publish:
        Job.objects.filter(pk=job.id).update(dispatch_after=dt.now(UTC) - timedelta(seconds=1))
        with django_capture_on_commit_callbacks(execute=True):
            recover_pending_retrieval_jobs.run()
            publish.assert_not_called()
        publish.assert_called_once_with(job)

        with django_capture_on_commit_callbacks(execute=True):
            recover_pending_retrieval_jobs.run()
        assert publish.call_count == 1


@pytest.mark.django_db
@pytest.mark.parametrize("queue", ["backfill", "old-backfill"])
def test_pending_historical_patch_waits_for_another_feed_owner(
    feed_posts, settings, queue, django_capture_on_commit_callbacks
):
    from datetime import timedelta
    from history4feed.h4fscripts import task_helper

    settings.CACHES = {
        "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}
    }
    settings.HISTORY4FEED_SETTINGS = {
        **settings.HISTORY4FEED_SETTINGS,
        "BACKFILL_QUEUE": "backfill",
        "DRAINING_BACKFILL_QUEUES": ("old-backfill",),
    }
    feed, posts = feed_posts
    now = dt.now(UTC)
    owner = Job.objects.create(feed=feed, state=models.JobState.RUNNING)
    waiting = Job.objects.create(
        feed=feed,
        dispatch_after=now - timedelta(seconds=1),
        extra_data={"worker_queue": queue, "patch_post_ids": [str(posts[0].pk)]},
    )
    live = Job.objects.create(
        feed=feed,
        dispatch_after=now - timedelta(seconds=1),
        extra_data={"use_feed_url_only": True},
    )
    assert task_helper.queue_lock(feed, owner)

    with patch.object(task_helper, "publish_retrieval") as publish:
        with django_capture_on_commit_callbacks(execute=True):
            recover_pending_retrieval_jobs.run()
        publish.assert_called_once_with(live)
        waiting.refresh_from_db()
        assert waiting.state == models.JobState.PENDING
        assert now < waiting.dispatch_after <= dt.now(UTC) + task_helper.HISTORICAL_PATCH_LOCK_DELAY

        publish.reset_mock()
        with django_capture_on_commit_callbacks(execute=True):
            assert task_helper.remove_lock(owner)
        with django_capture_on_commit_callbacks(execute=True):
            recover_pending_retrieval_jobs.run()
        publish.assert_called_once_with(waiting)


@pytest.mark.django_db
def test_retrieval_only_allows_one_initial_claim(feed_posts):
    from celery.exceptions import Ignore

    feed, _ = feed_posts
    job = Job.objects.create(feed=feed, extra_data={"use_feed_url_only": True})

    assert start_job.run(job.id) == [feed.url]
    with pytest.raises(Ignore):
        start_job.run(job.id)
    job.refresh_from_db()
    assert job.state == models.JobState.RUNNING


@pytest.mark.django_db
def test_repeat_patch_dispatch_reuses_fulltext_rows(
    feed_posts, django_capture_on_commit_callbacks
):
    feed, posts = feed_posts
    job = Job.objects.create(feed=feed)
    ids = [str(post.id) for post in posts]
    from history4feed.h4fscripts.task_helper import create_celery_tasks_for_post_patch

    with patch("celery.canvas._chain.apply_async"):
        with django_capture_on_commit_callbacks(execute=True):
            create_celery_tasks_for_post_patch.run(job.id, ids)
            create_celery_tasks_for_post_patch.run(job.id, ids)

    assert FulltextJob.objects.filter(job=job).count() == len(posts)



@pytest.mark.django_db
@pytest.mark.parametrize(("saved_queue", "backfill_queue", "resume_queue"), [
    ("old-backfill", "backfill", "backfill"),
    ("backfill", "backfill", "backfill"),
    ("old-backfill", None, "old-backfill"),
    (None, "backfill", None),
    ("celery", "backfill", "celery"),
])
def test_recovery_republishes_committed_fulltext_manifest(
    feed_posts, django_capture_on_commit_callbacks, settings, saved_queue, backfill_queue, resume_queue
):
    from datetime import timedelta

    settings.HISTORY4FEED_SETTINGS = {
        **settings.HISTORY4FEED_SETTINGS,
        "BACKFILL_QUEUE": backfill_queue,
        "DRAINING_BACKFILL_QUEUES": ("old-backfill",),
    }
    feed, posts = feed_posts
    job = Job.objects.create(
        feed=feed,
        state=models.JobState.RUNNING,
        dispatch_after=dt.now(UTC) - timedelta(seconds=1),
        extra_data={"fulltext_ready": True, "worker_queue": saved_queue},
    )
    finished = FulltextJob.objects.create(job=job, post=posts[0], status=FullTextState.RETRIEVED)
    interrupted = FulltextJob.objects.create(
        job=job, post=posts[1], worker_task_id="lost-worker",
        worker_deadline=dt.now(UTC) - timedelta(seconds=1),
    )

    with patch.object(resume_fulltext_retrieval, "apply_async") as publish:
        with django_capture_on_commit_callbacks(execute=True):
            recover_running_retrieval_jobs.run()
            publish.assert_not_called()
        publish.assert_called_once_with((str(job.id),), queue=resume_queue)

    with patch.object(resume_fulltext_retrieval, "replace") as replace:
        resume_fulltext_retrieval.run(job.id)
    chain = replace.call_args.args[0]
    assert [task.args for task in chain.tasks] == [(interrupted.pk,), (job.id,)]
    assert all(task.options["queue"] == resume_queue for task in chain.tasks)
    job.refresh_from_db()
    assert job.extra_data["worker_queue"] == saved_queue
    finished.refresh_from_db()
    assert finished.status == FullTextState.RETRIEVED


@pytest.mark.django_db
def test_initial_index_recovery_keeps_unclaimed_rows_after_worker_losses(
    feed_posts, django_capture_on_commit_callbacks,
):
    from datetime import timedelta

    feed, posts = feed_posts
    expired = dt.now(UTC) - timedelta(seconds=1)
    job = Job.objects.create(
        feed=feed, state=models.JobState.RUNNING, dispatch_after=expired,
        extra_data={
            "initial_index": True, "fulltext_ready": True,
            "fulltext_recovery_attempts": 2, "worker_queue": "backfill",
            "initial_index_generation": 5,
        },
    )
    waiting = FulltextJob.objects.create(job=job, post=posts[0])
    abandoned = FulltextJob.objects.create(
        job=job, post=posts[1], worker_task_id="lost", worker_deadline=expired,
    )
    with patch.object(resume_fulltext_retrieval, "apply_async") as publish:
        with django_capture_on_commit_callbacks(execute=True):
            recover_running_retrieval_jobs.run()
        publish.assert_called_once_with(
            (str(job.id),), queue="backfill",
            headers={INITIAL_INDEX_GENERATION_HEADER: 5},
        )

    waiting.refresh_from_db()
    abandoned.refresh_from_db()
    assert waiting.status == FullTextState.RETRIEVING
    assert abandoned.status == FullTextState.TIMED_OUT


@pytest.mark.django_db
def test_expired_discovery_fails_without_reporting_partial_success(
    feed_posts, django_capture_on_commit_callbacks
):
    from datetime import timedelta

    feed, _ = feed_posts
    job = Job.objects.create(
        feed=feed, state=models.JobState.RUNNING,
        dispatch_after=dt.now(UTC) - timedelta(seconds=1),
    )
    with patch("history4feed.h4fscripts.task_helper.remove_lock") as release:
        with django_capture_on_commit_callbacks(execute=True):
            recover_running_retrieval_jobs.run()
        release.assert_called_once_with(job)

    job.refresh_from_db()
    assert job.state == models.JobState.FAILED
    assert "discovery" in job.info


@pytest.mark.django_db
def test_fulltext_claim_rejects_second_worker(feed_posts):
    feed, posts = feed_posts
    job = Job.objects.create(feed=feed, state=models.JobState.RUNNING)
    fulltext = FulltextJob.objects.create(job=job, post=posts[0])
    with patch("history4feed.h4fscripts.task_helper.change_retrieval_lock", return_value=True):
        assert claim_fulltext(fulltext, "active")
        assert not claim_fulltext(fulltext, "duplicate")
    fulltext.refresh_from_db()
    assert fulltext.worker_task_id == "active"


@pytest.mark.django_db
def test_running_recovery_requeues_marked_discovery_under_the_same_id(feed):
    from datetime import timedelta
    from celery.exceptions import Ignore

    job = Job.objects.create(
        feed=feed,
        state=models.JobState.RUNNING,
        dispatch_after=dt.now(UTC) - timedelta(minutes=1),
        extra_data={
            "restartable_discovery": True,
            "discovery_token": "old-delivery",
            "feed_urls": [{"link": feed.url, "state": "completed", "posts_added": 1}],
        },
    )
    recover_running_retrieval_jobs.run()
    job.refresh_from_db()
    assert job.state == models.JobState.PENDING
    assert job.extra_data["feed_urls"][0]["state"] == "completed"
    assert "discovery_token" not in job.extra_data
    with pytest.raises(Ignore):
        retrieve_posts_from_links.run({"urls": [feed.url], "discovery_token": "old-delivery"}, job.id)


@pytest.mark.django_db
def test_discovery_soft_timeout_resumes_only_unfinished_sources(feed_posts):
    from datetime import timedelta
    from celery.exceptions import Ignore, SoftTimeLimitExceeded

    feed, posts = feed_posts
    second_url = "https://example.com/archived-feed/"
    sources = [
        {"link": feed.url, "state": "completed", "posts_added": 1},
        {"link": second_url, "state": "queued", "posts_added": 0},
    ]
    job = Job.objects.create(
        feed=feed, state=models.JobState.RUNNING,
        dispatch_after=dt.now(UTC) + timedelta(minutes=2),
        extra_data={
            "restartable_discovery": True, "discovery_token": "old-delivery",
            "feed_urls": sources, "use_feed_url_only": False,
        },
    )
    FulltextJob.objects.create(job=job, post=posts[0], link=posts[0].link)
    old_delivery = {"urls": [feed.url, second_url], "discovery_token": "old-delivery"}
    with patch(
        "history4feed.h4fscripts.task_helper.h4f.fetch_page_with_retries",
        side_effect=SoftTimeLimitExceeded,
    ) as fetch:
        with pytest.raises(Ignore):
            retrieve_posts_from_links.run(old_delivery, job.pk)
        fetch.assert_called_once_with(second_url)

    job.refresh_from_db()
    assert job.state == models.JobState.RUNNING
    assert job.dispatch_after <= dt.now(UTC)
    assert job.extra_data["feed_urls"] == sources
    assert "discovery_token" not in job.extra_data

    recover_running_retrieval_jobs.run()
    job.refresh_from_db()
    assert job.state == models.JobState.PENDING
    assert job.extra_data["discovery_recovery_attempts"] == 1
    assert list(job.fulltext_jobs.values_list("post_id", flat=True)) == [posts[0].pk]

    with patch("history4feed.h4fscripts.task_helper.queue_lock", return_value=True):
        new_delivery = start_job.run(job.pk)
    assert new_delivery["discovery_token"] != old_delivery["discovery_token"]
    with (
        patch("history4feed.h4fscripts.task_helper.retrieve_posts_from_url", return_value=({}, [posts[1]], None)) as fetch,
        patch.object(retrieve_posts_from_links, "replace"),
    ):
        retrieve_posts_from_links.run(new_delivery, job.pk)
        assert fetch.call_count == 1 and fetch.call_args.args[0] == second_url

    job.refresh_from_db()
    assert job.extra_data["fulltext_ready"] is True
    assert set(job.fulltext_jobs.values_list("post_id", flat=True)) == {posts[0].pk, posts[1].pk}


@pytest.mark.django_db
def test_restartable_initial_discovery_timeout_is_due_for_recovery(feed):
    from datetime import timedelta
    from celery.exceptions import Ignore, SoftTimeLimitExceeded

    job = Job.objects.create(
        feed=feed, dispatch_after=dt.now(UTC) - timedelta(seconds=1),
        extra_data={"restartable_discovery": True, "use_feed_url_only": False},
    )
    with (
        patch("history4feed.h4fscripts.task_helper.queue_lock", return_value=True),
        patch("history4feed.h4fscripts.task_helper.wayback_helpers.get_wayback_urls", side_effect=SoftTimeLimitExceeded),
        pytest.raises(Ignore),
    ):
        start_job.run(job.pk)

    job.refresh_from_db()
    assert job.state == models.JobState.RUNNING
    assert job.dispatch_after <= dt.now(UTC)
    assert "discovery_token" not in job.extra_data


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("queue", "outcome", "deferred"),
    [
        ("backfill", "accepted", True),
        ("old-backfill", "accepted", True),
        ("unrelated", "accepted", False),
        ("backfill", "failed", False),
        ("backfill", "claimed", False),
        ("backfill", "superseded", False),
        (None, "accepted", False),
    ],
)
def test_pending_retrieval_deadline_after_broker_publish(feed_posts, settings, queue, outcome, deferred):
    from datetime import timedelta

    from kombu.exceptions import OperationalError
    from history4feed.h4fscripts.task_helper import publish_retrieval

    settings.HISTORY4FEED_SETTINGS = {
        **settings.HISTORY4FEED_SETTINGS, "BACKFILL_QUEUE": "backfill",
        "DRAINING_BACKFILL_QUEUES": ("old-backfill",),
    }
    feed, posts = feed_posts
    now = dt.now(UTC)
    short_deadline = now + timedelta(minutes=5)
    job = Job.objects.create(
        feed=feed,
        dispatch_after=short_deadline,
        extra_data={"patch_post_ids": [str(posts[0].pk)], "worker_queue": queue},
    )

    def send(**_):
        if outcome == "failed":
            raise OperationalError("broker unavailable")
        if outcome == "claimed":
            Job.objects.filter(pk=job.pk).update(state=models.JobState.RUNNING)
        if outcome == "superseded":
            Job.objects.filter(pk=job.pk).update(dispatch_after=short_deadline + timedelta(seconds=1))

    with patch("celery.canvas.Signature.apply_async", side_effect=send) as apply:
        if outcome == "failed":
            with pytest.raises(OperationalError):
                publish_retrieval(job)
        else:
            publish_retrieval(job)
        apply.assert_called_once()
    job.refresh_from_db()
    if deferred:
        assert job.dispatch_after >= now + timedelta(minutes=30)
    elif outcome == "superseded":
        assert job.dispatch_after == short_deadline + timedelta(seconds=1)
    else:
        assert job.dispatch_after == short_deadline


@pytest.mark.django_db
@pytest.mark.parametrize("broker_accepts", [True, False])
@pytest.mark.parametrize("queue", ["backfill", "old-backfill"])
def test_historical_patch_keeps_one_nested_dispatch_until_recovery(
    feed_posts, settings, django_capture_on_commit_callbacks, broker_accepts, queue
):
    from datetime import timedelta

    from kombu.exceptions import OperationalError
    from history4feed.h4fscripts.task_helper import create_celery_tasks_for_post_patch

    settings.HISTORY4FEED_SETTINGS = {
        **settings.HISTORY4FEED_SETTINGS, "BACKFILL_QUEUE": "backfill",
        "DRAINING_BACKFILL_QUEUES": ("old-backfill",),
    }
    feed, posts = feed_posts
    now = dt.now(UTC)
    job = Job.objects.create(
        feed=feed,
        dispatch_after=now + timedelta(minutes=30),
        extra_data={"worker_queue": queue, "patch_post_ids": [str(posts[0].pk)]},
    )
    ids = [str(posts[0].pk)]

    def dispatch():
        with django_capture_on_commit_callbacks(execute=True):
            create_celery_tasks_for_post_patch.run(job.pk, ids)

    with patch("celery.canvas._chain.apply_async") as publish:
        if broker_accepts:
            dispatch()
        else:
            publish.side_effect = OperationalError("broker unavailable")
            with pytest.raises(OperationalError):
                dispatch()
        dispatch()
        publish.assert_called_once()
        job.refresh_from_db()
        expected_minutes = 30 if broker_accepts else 5
        assert now + timedelta(minutes=expected_minutes) <= job.dispatch_after
        assert job.dispatch_after < now + timedelta(minutes=expected_minutes + 1)

        expired = now - timedelta(seconds=1)
        job.extra_data["patch_publish_after"] = expired.isoformat()
        job.dispatch_after = expired
        job.save(update_fields=["extra_data", "dispatch_after"])
        publish.side_effect = None
        dispatch()
        assert publish.call_count == 2
    assert FulltextJob.objects.filter(job=job).count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize("queue", ["backfill", "old-backfill"])
def test_historical_patch_lock_uses_one_durable_recovery_deadline(
    feed_posts, settings, django_capture_on_commit_callbacks, queue
):
    from datetime import timedelta

    from celery.exceptions import Ignore
    from history4feed.h4fscripts import task_helper

    settings.HISTORY4FEED_SETTINGS = {
        **settings.HISTORY4FEED_SETTINGS, "BACKFILL_QUEUE": "backfill",
        "DRAINING_BACKFILL_QUEUES": ("old-backfill",),
    }
    feed, posts = feed_posts
    now = dt.now(UTC)
    original_deadline = now + timedelta(minutes=30)
    job = Job.objects.create(
        feed=feed, state=models.JobState.PENDING, dispatch_after=original_deadline,
        extra_data={
            "worker_queue": queue,
            "patch_post_ids": [str(posts[0].pk)],
            "patch_publish_after": original_deadline.isoformat(),
        },
    )

    with patch.object(task_helper, "queue_lock", return_value=False):
        with pytest.raises(Ignore):
            start_post_job.run(job.pk)
        job.refresh_from_db()
        deferred_deadline = job.dispatch_after
        assert now < deferred_deadline < original_deadline
        assert job.state == models.JobState.PENDING
        assert "patch_publish_after" not in job.extra_data

        with pytest.raises(Ignore):
            start_post_job.run(job.pk)
        job.refresh_from_db()
        assert job.dispatch_after == deferred_deadline

        job.dispatch_after = now - timedelta(seconds=1)
        job.save(update_fields=["dispatch_after"])
        with patch.object(task_helper, "publish_retrieval") as publish:
            with django_capture_on_commit_callbacks(execute=True):
                task_helper.recover_pending_retrieval_jobs.run()
                task_helper.recover_pending_retrieval_jobs.run()
            publish.assert_called_once()
            assert publish.call_args.args[0].pk == job.pk

    with patch.object(task_helper, "queue_lock", return_value=True):
        assert start_post_job.run(job.pk) is True
    job.refresh_from_db()
    assert job.state == models.JobState.RUNNING
    assert job.extra_data["fulltext_ready"] is True


@pytest.mark.django_db
def test_released_feed_makes_one_unpublished_historical_patch_due(
    feeds, settings, django_capture_on_commit_callbacks
):
    from datetime import timedelta

    from history4feed.h4fscripts import task_helper

    settings.HISTORY4FEED_SETTINGS = {
        **settings.HISTORY4FEED_SETTINGS,
        "BACKFILL_QUEUE": "backfill",
        "DRAINING_BACKFILL_QUEUES": ("old-backfill",),
    }
    feed, other_feed, _ = feeds
    now = dt.now(UTC)
    deadline = now + timedelta(minutes=30)
    owner = Job.objects.create(feed=feed, state=models.JobState.SUCCESS)

    def pending(queue, minutes, *, target=feed, **extra):
        return Job.objects.create(
            feed=target,
            state=models.JobState.PENDING,
            dispatch_after=deadline + timedelta(minutes=minutes),
            extra_data={"worker_queue": queue, "patch_post_ids": [], **extra},
        )

    published = pending("old-backfill", -3, patch_publish_after=deadline.isoformat())
    live = pending("celery", -2)
    other = pending("old-backfill", -1, target=other_feed)
    first = pending("old-backfill", 0)
    second = pending("backfill", 1)

    with patch.object(task_helper, "change_retrieval_lock", return_value=False):
        with django_capture_on_commit_callbacks(execute=True) as callbacks:
            assert not remove_lock(owner)
        assert not callbacks

    with (
        patch.object(task_helper, "change_retrieval_lock", return_value=True),
        patch.object(task_helper, "publish_retrieval") as publish,
    ):
        with django_capture_on_commit_callbacks(execute=True):
            assert remove_lock(owner)
            first.refresh_from_db()
            assert first.dispatch_after == deadline
        publish.assert_not_called()

    first.refresh_from_db()
    assert now <= first.dispatch_after <= dt.now(UTC)
    for untouched, offset in ((published, -3), (live, -2), (other, -1), (second, 1)):
        untouched.refresh_from_db()
        assert untouched.dispatch_after == deadline + timedelta(minutes=offset)
