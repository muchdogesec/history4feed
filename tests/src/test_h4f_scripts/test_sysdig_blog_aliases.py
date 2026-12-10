from unittest.mock import MagicMock, patch

import pytest

from history4feed.app.models import Feed, Job
from history4feed.h4fscripts.h4f import PostDict
from history4feed.h4fscripts.task_helper import add_post_to_db, sysdig_blog_aliases


FEED_URL = "https://www.sysdig.com/blog/rss.xml"
PATH = "/blog/bringing-oss-runtime-security-to-aws-falco-integration-with-aws-security-hub-cspm"
CURRENT = "https://www.sysdig.com" + PATH
MIRROR = "https://webflow.sysdig.com" + PATH
LEGACY = "https://sysdig.com" + PATH


@pytest.mark.parametrize(("incoming", "existing"), [
    (CURRENT, MIRROR),
    (MIRROR, CURRENT),
    (CURRENT, LEGACY),
    (LEGACY, CURRENT),
])
def test_poll_reuses_a_sysdig_post_stored_on_either_host(incoming, existing):
    feed = MagicMock(spec=Feed, url=FEED_URL)
    job = MagicMock(spec=Job)
    job.should_skip_post.return_value = False
    item = PostDict(link=incoming, title="Sysdig blog post", pubdate="2026-01-29T00:00:00Z", categories=[])

    with patch("history4feed.h4fscripts.task_helper.models.Post.objects") as posts:
        posts.filter.return_value.exists.return_value = True
        assert add_post_to_db(feed, job, item) is None
        assert posts.filter.call_args.kwargs["feed"] is feed
        assert existing in posts.filter.call_args.kwargs["link__in"]
        assert existing + "/" in posts.filter.call_args.kwargs["link__in"]
        posts.get_or_create.assert_not_called()


def test_new_sysdig_article_is_created_with_its_submitted_url():
    feed = MagicMock(spec=Feed, url=FEED_URL)
    job = MagicMock(spec=Job)
    job.should_skip_post.return_value = False
    item = PostDict(link=CURRENT, title="Sysdig blog post", pubdate="2026-01-29T00:00:00Z", categories=[])

    with patch("history4feed.h4fscripts.task_helper.models.Post.objects") as posts:
        posts.filter.return_value.exists.return_value = False
        post = MagicMock(deleted_manually=False)
        posts.get_or_create.return_value = post, True
        assert add_post_to_db(feed, job, item) is post
        assert posts.get_or_create.call_args.kwargs["link"] == CURRENT


@pytest.mark.parametrize("link", [
    CURRENT + "?variant=mobile",
    CURRENT + "#heading",
    CURRENT + "/attachment.pdf",
    CURRENT.replace("/blog/", "/jp/blog/"),
    CURRENT.replace("www.sysdig.com", "docs.sysdig.com"),
])
def test_sysdig_aliases_apply_only_to_approved_blog_urls(link):
    assert not sysdig_blog_aliases(FEED_URL, link)
    assert not sysdig_blog_aliases("https://other.example/feed.xml", CURRENT)
