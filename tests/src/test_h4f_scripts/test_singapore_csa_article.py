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

def test_selects_advisory_header_summary_and_linked_document():
    page = f"""
        <html><body>{BANNER}<main id="main-content">
        <div><div><h1>Joint agency advisory</h1></div>
        <p class="prose-label-sm-medium">12 November 2025</p>
        <p class="prose-title-lg">The official notice covers device safety.</p></div>
        <div class="w-full overflow-x-auto break-words"><p>Read the
        <a href="/resources/advisory.pdf">full advisory</a>.</p></div>
        <button>Back to top</button></main></body></html>
    """
    article = h4f.extract_article_html(page, ADVISORY_URL)
    assert "Joint agency advisory" in article
    assert "12 November 2025" in article
    assert "The official notice covers device safety." in article
    assert 'href="https://www.csa.gov.sg/resources/advisory.pdf"' in article
    assert "Secure websites use HTTPS" not in article
    assert "Back to top" not in article
