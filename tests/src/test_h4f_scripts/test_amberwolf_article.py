from unittest.mock import patch

import pytest

from history4feed.h4fscripts import h4f
from history4feed.h4fscripts.h4f import extract_article_html, history4feedException


ARTICLE_URL = "https://blog.amberwolf.com/blog/2026/july/publisher-article/"
FOOTER_CAPTURE = (
    '<html><body><div><div class="col-lg-12 text-center mt-5">'
    '<p class="mb-0 fw-500 copyright-text content">'
    'Copyright AmberWolf 2024-2026</p></div></div></body></html>'
)


def test_amberwolf_copyright_only_capture_fails_retrieval():
    with (
        patch.object(h4f, "_fetch_article_page", return_value=((FOOTER_CAPTURE.encode(), "text/html", ARTICLE_URL), False)),
        pytest.raises(history4feedException, match="empty body"),
    ):
        h4f.get_full_text(ARTICLE_URL, use_scrapfly_asp=False)


def test_amberwolf_article_with_copyright_footer_passes():
    paragraph = (
        "The publisher describes the maintenance process and gives readers "
        "concrete details about the expected schedule and verification results."
    )
    details = (
        "The maintenance window includes an inventory review, backup checks, "
        "and an independent validation of the configuration. The remaining "
        "sections explain how the team verified its expected service behavior "
        "and when the next scheduled review will happen."
    )
    page = (
        f"<html><body><main><article><h1>Article</h1><div class='article-content'>"
        f"<p>{paragraph}</p><p>{details}</p></div></article></main>"
        "<footer>Copyright AmberWolf 2024-2026</footer></body></html>"
    )
    assert paragraph in extract_article_html(page, ARTICLE_URL)


def test_copyright_text_on_another_domain_is_not_amberwolf_capture():
    assert "Copyright AmberWolf" in extract_article_html(
        FOOTER_CAPTURE, "https://example.org/blog/2026/july/publisher-article/"
    )
