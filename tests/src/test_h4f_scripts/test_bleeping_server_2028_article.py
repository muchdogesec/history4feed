from unittest.mock import patch

from lxml import html
import pytest

from history4feed.h4fscripts.h4f import extract_article_html, get_full_text_with_preview


ARTICLE_URL = (
    "https://www.bleepingcomputer.com/news/microsoft/"
    "microsoft-announces-windows-server-2028-with-hardened-security/"
)
HERO_URL = "https://www.bleepstatic.com/content/hl-images/2026/11/18/Windows__Server.jpg"
BODY = (
    f'<p><img src="{HERO_URL}" alt="Windows Server"></p>'
    '<p>The publisher reported a product announcement.</p>'
    '<div align="center" style="text-align:center">'
    '<a href="https://www.wiz.io/lp/incident-response-starter-pack'
    '?utm_source=bleepingcomputer&amp;utm_medium=display"><img src="/sponsor.png"></a></div>'
    '<ul><li>One announced feature.</li><li>Another announced feature.</li></ul>'
    '<div align="center"><a href="/editorial-source"><img src="/diagram.png" alt="Diagram"></a></div>'
    '<p>See the <a href="/release-notes">release notes</a>.</p>'
    '<div class="article-callout"><div class="article-body">'
    '<a class="article-link" href="https://sponsor.example/event?utm_source=BleepingComputer'
    '&amp;utm_medium=paid_media">Paid event</a></div></div>'
    '<style>.banner { display: none }</style>'
    '<div class="cz-related-article-wrapp"><h2>Related Articles</h2><a href="/related">Other news</a></div>'
)


def publisher_page(canonical=ARTICLE_URL, body=BODY):
    return (
        f'<html><head><link rel="canonical" href="{canonical}"></head><body>'
        f'<article><div class="articleBody">{body}</div></article></body></html>'
    )


@pytest.mark.parametrize("campaign", ["incident-response-starter-pack", "the-ctos-guide-to-ai-coding-agents"])
def test_server_2028_preserves_editorial_order_links_and_media(campaign):
    page = publisher_page(body=BODY.replace("incident-response-starter-pack", campaign))
    with (
        patch("history4feed.h4fscripts.h4f.fetch_page_with_retries",
              return_value=(page.encode(), "text/html", ARTICLE_URL)),
        patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability,
    ):
        article, content_type, _ = get_full_text_with_preview(ARTICLE_URL, False)

    readability.assert_not_called()
    assert content_type == "text/html"
    body = html.fragment_fromstring(article)
    assert list(body.itertext()) == [
        "The publisher reported a product announcement.",
        "One announced feature.",
        "Another announced feature.",
        "See the ",
        "release notes",
        ".",
    ]
    assert body.xpath(".//img/@src") == [HERO_URL, "https://www.bleepingcomputer.com/diagram.png"]
    assert body.xpath(".//img/@alt") == ["Windows Server", "Diagram"]
    assert body.xpath(".//a/@href") == [
        "https://www.bleepingcomputer.com/editorial-source",
        "https://www.bleepingcomputer.com/release-notes",
    ]


@pytest.mark.parametrize(("url", "page"), [
    (ARTICLE_URL.replace("2028", "2029"), publisher_page()),
    (ARTICLE_URL, publisher_page(canonical=ARTICLE_URL.replace("2028", "2029"))),
    (ARTICLE_URL, publisher_page(body=BODY.replace(HERO_URL, "https://example.com/unreviewed.jpg"))),
])
def test_server_2028_keeps_normal_parser_outside_verified_shape(url, page):
    summary = "<div>Ordinary parser output.</div>"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = summary
        assert extract_article_html(page, url) == summary
