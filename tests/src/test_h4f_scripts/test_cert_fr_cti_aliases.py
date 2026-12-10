from unittest.mock import MagicMock, patch

from history4feed.app.models import Feed, Job
from history4feed.h4fscripts.h4f import PostDict
from history4feed.h4fscripts.task_helper import add_post_to_db, cert_fr_cti_aliases


FEED = "https://cert.cyber.gouv.fr/cti/feed/"
ARTICLE = "https://www.cert.cyber.gouv.fr/cti/CERTFR-2026-CTI-002/"
LEGACY = "https://www.cert.ssi.gouv.fr/cti/CERTFR-2026-CTI-002/"


def test_cert_fr_poll_keeps_existing_post_on_previous_publisher_host():
    feed = MagicMock(spec=Feed)
    feed.url = FEED
    job = MagicMock(spec=Job)
    job.should_skip_post.return_value = False
    item = PostDict(link=ARTICLE, title="Example notice", pubdate="2026-03-11T00:00:00Z", categories=[])

    with patch("history4feed.h4fscripts.task_helper.models.Post.objects") as posts:
        posts.filter.return_value.exists.return_value = True
        assert add_post_to_db(feed, job, item) is None
        assert LEGACY in posts.filter.call_args.kwargs["link__in"]
        assert posts.filter.call_args.kwargs["feed"] is feed
        posts.get_or_create.assert_not_called()


def test_new_cert_fr_notice_keeps_the_original_feed_item_url():
    feed = MagicMock(spec=Feed)
    feed.url = FEED
    job = MagicMock(spec=Job)
    job.should_skip_post.return_value = False
    item = PostDict(link=ARTICLE, title="Example notice", pubdate="2026-03-11T00:00:00Z", categories=[])

    with patch("history4feed.h4fscripts.task_helper.models.Post.objects") as posts:
        posts.filter.return_value.exists.return_value = False
        new = MagicMock()
        new.deleted_manually = False
        posts.get_or_create.return_value = new, True
        assert add_post_to_db(feed, job, item) is new
        assert posts.get_or_create.call_args.kwargs["link"] == ARTICLE


def test_aliases_only_apply_to_the_official_cert_fr_cti_feed_and_notice_path():
    assert LEGACY in cert_fr_cti_aliases(FEED, ARTICLE.rstrip("/"))
    assert not cert_fr_cti_aliases("https://elsewhere.test/feed/", ARTICLE)
    assert not cert_fr_cti_aliases(FEED, ARTICLE.replace("www.cert.cyber.gouv.fr", "elsewhere.test"))
    assert not cert_fr_cti_aliases(FEED, ARTICLE.replace("/cti/", "/alerte/"))
    assert not cert_fr_cti_aliases(FEED, ARTICLE + "?document=full")
    assert not cert_fr_cti_aliases(FEED, ARTICLE + "annex.pdf")
