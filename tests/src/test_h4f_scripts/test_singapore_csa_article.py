from unittest.mock import patch

import pytest

from history4feed.h4fscripts import h4f


ADVISORY_URL = "https://www.csa.gov.sg/alerts-and-advisories/alerts/al-2026-068/"
BANNER = (
    "<div><p>Secure websites use HTTPS</p><article>"
    "Look for a <b>lock</b> (<svg><path d='M0 0'/></svg>) or https:// as an added precaution. "
    "Share sensitive information only on official, secure websites.</article></div>"
)


@pytest.mark.parametrize("url", [
    ADVISORY_URL,
    "https://www.csa.gov.sg/alerts-and-advisories/alerts/software-end-of-support/",
    "https://www.csa.gov.sg/alerts-and-advisories/advisories/ad-2025-001/",
])
def test_banner_only_capture_fails_retrieval(url):
    page = f"<html><body>{BANNER}</body></html>"
    fetched = (page.encode(), "text/html", url)
    with (
        patch.object(h4f, "_fetch_article_page", return_value=(fetched, False)),
        pytest.raises(h4f.history4feedException, match="empty body"),
    ):
        h4f.get_full_text(url, use_scrapfly_asp=False)


def test_advisory_retains_short_article_body():
    body = "Administrators should apply the update and verify their installed version."
    page = f"<html><body>{BANNER}<main><article><p>{body}</p></article></main></body></html>"
    article = h4f.extract_article_html(page, ADVISORY_URL)
    assert body in article
    assert "only on official, secure websites." not in article


def test_banner_filter_is_scoped_to_singapore_advisory_urls():
    page = f"<html><body>{BANNER}</body></html>"
    assert "only on official, secure websites." in h4f.extract_article_html(
        page, "https://example.org/alerts-and-advisories/alerts/al-2026-068/"
    )


def test_banner_filter_does_not_apply_to_publisher_navigation():
    page = f"<html><body>{BANNER}</body></html>"
    assert "only on official, secure websites." in h4f.extract_article_html(
        page, "https://www.csa.gov.sg/alerts-and-advisories/"
    )
