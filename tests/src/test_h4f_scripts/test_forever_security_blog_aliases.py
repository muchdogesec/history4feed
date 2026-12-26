from unittest.mock import MagicMock, patch

import pytest

from history4feed.app.models import Feed, Job
from history4feed.h4fscripts.h4f import PostDict
from history4feed.h4fscripts.task_helper import add_post_to_db, forever_security_blog_aliases


FEED_URL = "https://forever.security/rss.xml"
ARTICLE = "https://forever.security/blog/an-article/"


@pytest.mark.parametrize("url", [ARTICLE, ARTICLE.rstrip("/")])
def test_feed_poll_keeps_existing_alias_and_creates_new_posts_at_the_canonical_url(url):
    feed = MagicMock(spec=Feed, url=FEED_URL)
    job = MagicMock(spec=Job)
    job.should_skip_post.return_value = False

    def new_item():
        return PostDict(link=url, title="An article", pubdate="2026-01-29T00:00:00Z", categories=[])

    with patch("history4feed.h4fscripts.task_helper.models.Post.objects") as posts:
        posts.filter.return_value.exists.return_value = True
        assert add_post_to_db(feed, job, new_item()) is None
        posts.filter.assert_called_once_with(feed=feed, link__in=(ARTICLE, ARTICLE.rstrip("/")))
        posts.get_or_create.assert_not_called()

        posts.filter.return_value.exists.return_value = False
        post = MagicMock(deleted_manually=False)
        posts.get_or_create.return_value = post, True
        assert add_post_to_db(feed, job, new_item()) is post
        assert posts.get_or_create.call_args.kwargs["link"] == ARTICLE
        assert posts.get_or_create.call_args.kwargs["defaults"]["link"] == ARTICLE


@pytest.mark.parametrize("url", [
    ARTICLE + "?edition=fr",
    ARTICLE + "#section",
    ARTICLE + "attachment.pdf",
    ARTICLE.replace("/blog/", "/blog/authors/"),
    ARTICLE.replace("forever.security", "example.test"),
])
def test_alias_scope_is_limited_to_the_verified_publisher_feed_and_article_routes(url):
    assert not forever_security_blog_aliases(FEED_URL, url)
    assert not forever_security_blog_aliases("https://example.test/rss.xml", ARTICLE)
