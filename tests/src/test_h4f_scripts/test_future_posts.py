from datetime import UTC, datetime, timedelta
from unittest import TestCase
from unittest.mock import Mock, patch

from history4feed.app.serializers import CreatePostsSerializer
from history4feed.h4fscripts.h4f import PostDict
from history4feed.h4fscripts.task_helper import add_post_to_db


class FuturePostTests(TestCase):
    def test_poll_skips_future_post_until_publication(self):
        feed = Mock(url="https://example.com/feed")
        job = Mock()
        job.should_skip_post.return_value = False
        now = datetime(2026, 12, 29, 12, tzinfo=UTC)
        future = PostDict("https://example.com/new", "New", "2026-12-29T11:01:00-01:00", categories=[])
        current = PostDict("https://example.com/current", "Current", now, categories=[])
        with (
            patch("history4feed.h4fscripts.task_helper.datetime") as clock,
            patch("history4feed.h4fscripts.task_helper.models.Post.objects") as posts,
        ):
            clock.now.return_value = now
            post = Mock(deleted_manually=False)
            posts.get_or_create.return_value = post, True
            self.assertIsNone(add_post_to_db(feed, job, future))
            posts.get_or_create.assert_not_called()
            self.assertIs(add_post_to_db(feed, job, current), post)
            clock.now.return_value = now + timedelta(minutes=1)
            self.assertIs(add_post_to_db(feed, job, future), post)

    def test_manual_import_rejects_future_pubdate(self):
        serializer = CreatePostsSerializer(data={"posts": [{
            "title": "New", "link": "https://example.com/new",
            "pubdate": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
        }]})
        self.assertFalse(serializer.is_valid())
        self.assertIn("pubdate", serializer.errors["posts"][0])
