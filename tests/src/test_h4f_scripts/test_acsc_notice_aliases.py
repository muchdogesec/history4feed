from unittest.mock import MagicMock, patch

import pytest

from history4feed.app.models import Feed, Job
from history4feed.h4fscripts.h4f import PostDict
from history4feed.h4fscripts.task_helper import acsc_notice_aliases, add_post_to_db


ORIGIN = "https://www.cyber.gov.au"
LEGACY = f"{ORIGIN}/about-us/view-all-content/alerts-and-advisories/notice-2026"


@pytest.mark.parametrize(("rss_path", "article_path"), [("alerts", "alert"), ("advisories", "advisory")])
def test_acsc_poll_reuses_the_previous_article_path(rss_path, article_path):
    feed = MagicMock(spec=Feed)
    feed.url = f"{ORIGIN}/rss/{rss_path}"
    job = MagicMock(spec=Job)
    job.should_skip_post.return_value = False
    article = f"{ORIGIN}/{article_path}/notice-2026"
    item = PostDict(link=article, title="Example notice", pubdate="2026-11-12T00:00:00Z", categories=[])

    with patch("history4feed.h4fscripts.task_helper.models.Post.objects") as posts:
        posts.filter.return_value.exists.return_value = True
        assert add_post_to_db(feed, job, item) is None
        aliases = posts.filter.call_args.kwargs["link__in"]
        assert LEGACY in aliases
        assert article + "/" in aliases
        assert posts.filter.call_args.kwargs["feed"] is feed
        posts.get_or_create.assert_not_called()


def test_acsc_aliases_leave_distinct_article_types_and_other_publishers_separate():
    alerts = f"{ORIGIN}/rss/alerts"
    advisories = f"{ORIGIN}/rss/advisories"
    alert = f"{ORIGIN}/alert/notice-2026"
    advisory = f"{ORIGIN}/advisory/notice-2026"
    assert alert in acsc_notice_aliases(alerts, LEGACY)
    assert advisory in acsc_notice_aliases(advisories, LEGACY)
    mixed_case = f"{ORIGIN}/alert/Notice-2026"
    assert LEGACY.replace("notice-2026", "Notice-2026") in acsc_notice_aliases(alerts, mixed_case)
    assert not acsc_notice_aliases(alerts, advisory)
    assert not acsc_notice_aliases(advisories, alert)
    assert not acsc_notice_aliases(alerts, LEGACY + "/attachment.pdf")
    assert not acsc_notice_aliases(alerts, f"{ORIGIN}/about-us/view-all-content/news/notice-2026")
    assert not acsc_notice_aliases("https://unrelated.test/rss/alerts", alert)
