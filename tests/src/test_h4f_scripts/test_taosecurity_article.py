from unittest.mock import patch

import pytest
from lxml import html

from history4feed.h4fscripts.h4f import extract_article_html, history4feedException


ARTICLE_URL = "https://taosecurity.blogspot.com/2012/09/publisher-article.html"
ARTICLE_TEXT = "The publisher posted an update about the new book."


def make_page(canonical=ARTICLE_URL):
    return (
        f'<html><head><link rel="canonical" href="{canonical}"></head><body>'
        '<aside>Related posts</aside><div class="post-body entry-content float-container">'
        f'<p>{ARTICLE_TEXT}</p><img src="/images/cover.png" alt="Book cover">'
        '</div></body></html>'
    )


@patch("history4feed.h4fscripts.h4f.ReadabilityDocument")
def test_taosecurity_recovers_empty_canonical_article(readability):
    readability.return_value.summary.return_value = "<div></div>"

    body = html.fromstring(extract_article_html(make_page(), ARTICLE_URL))

    assert body.text_content() == ARTICLE_TEXT
    assert body.xpath(".//img/@src") == ["https://taosecurity.blogspot.com/images/cover.png"]


@patch("history4feed.h4fscripts.h4f.ReadabilityDocument")
def test_taosecurity_rejects_mismatched_canonical(readability):
    readability.return_value.summary.return_value = "<div></div>"

    with pytest.raises(history4feedException, match="empty body"):
        extract_article_html(make_page(ARTICLE_URL.replace("publisher-article", "other")), ARTICLE_URL)
