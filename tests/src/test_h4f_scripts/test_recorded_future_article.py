import pytest
from lxml import html

from history4feed.h4fscripts import h4f


CANONICAL = "https://www.recordedfuture.com/research/navigating-2024s-geopolitical-fault-lines"
LEGACY = "https://www.recordedfuture.com/navigating-2024s-geopolitical-fault-lines"

BODY = """
<main>
  <h1>Réunion research note</h1>
  <p>The first editorial paragraph gives the scope.</p>
  <figure>
    <picture>
      <source type="image/webp" srcset="/media/figure-small.webp 640w, /media/figure.webp 1280w">
      <source type="image/png" srcset="/media/figure.png" media="(min-width: 640px)">
      <img src="/media/figure.png" alt="Editorial diagram" width="640" height="320" onload="alert(1)">
    </picture>
    <figcaption>The publisher caption explains the diagram.</figcaption>
  </figure>
  <p>The second editorial paragraph links to the <a href="/reports/example.pdf">written report</a>.</p>
</main>
"""


def page(body=BODY, canonical=CANONICAL):
    return f"""
    <html>
      <head><link rel="canonical" href="{canonical}"></head>
      <body><aside><p>Unrelated sidebar.</p></aside>{body}</body>
    </html>
    """


def test_recorded_future_uses_resolved_canonical_body_and_preserves_responsive_media(monkeypatch):
    class FirstPartyResponse:
        status_code = 200
        headers = {"content-type": "text/html; charset=utf-8"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def iter_content(self, *, chunk_size):
            yield page().encode()

    def fetch(url, *, allow_redirects, stream, timeout):
        assert url == CANONICAL and not allow_redirects and stream
        return FirstPartyResponse()

    def no_proxy(*args, **kwargs):
        pytest.fail("Verified first-party capture should not use the proxy")

    monkeypatch.setattr(h4f.requests, "get", fetch)
    monkeypatch.setattr(h4f, "fetch_page_with_retries", no_proxy)
    result, media_type, _ = h4f.get_full_text_with_preview(LEGACY, use_scrapfly_asp=True)

    capture = html.fromstring(result)
    assert media_type == "text/html"
    assert capture.tag == "main"
    assert capture.xpath(".//h1/text()") == ["Réunion research note"]
    assert capture.xpath(".//p/text()") == [
        "The first editorial paragraph gives the scope.",
        "The second editorial paragraph links to the ",
        ".",
    ]
    assert capture.xpath(".//figcaption/text()") == ["The publisher caption explains the diagram."]
    assert capture.xpath(".//a/@href") == ["https://www.recordedfuture.com/reports/example.pdf"]
    assert capture.xpath(".//picture//source/@srcset") == [
        "https://www.recordedfuture.com/media/figure-small.webp 640w, "
        "https://www.recordedfuture.com/media/figure.webp 1280w",
        "https://www.recordedfuture.com/media/figure.png",
    ]
    assert capture.xpath(".//picture//source/@media") == ["(min-width: 640px)"]
    assert capture.xpath(".//picture//img/@src") == ["https://www.recordedfuture.com/media/figure.png"]
    assert capture.xpath(".//picture//img/@alt") == ["Editorial diagram"]
    assert not capture.xpath(".//img/@onload")
    assert "Unrelated sidebar" not in result


@pytest.mark.parametrize(("url", "canonical", "body"), [
    (CANONICAL, CANONICAL + "-different", BODY),
    (CANONICAL, CANONICAL, BODY + BODY),
    (CANONICAL, CANONICAL, BODY.replace("/media/figure.png", "https://other.example/image.png")),
    (CANONICAL + "?utm_source=rss", CANONICAL, BODY),
    ("https://www.recordedfuture.com/research/ordinary-article", CANONICAL, BODY),
])
def test_recorded_future_other_pages_keep_default_extraction(monkeypatch, url, canonical, body):
    class Summary:
        def __init__(self, *args, **kwargs):
            pass

        def summary(self):
            return "<p>Normal extraction fallback.</p>"

    monkeypatch.setattr(h4f, "ReadabilityDocument", Summary)
    assert h4f.extract_article_html(page(body, canonical), url) == "<p>Normal extraction fallback.</p>"
