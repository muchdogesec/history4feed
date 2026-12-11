import pytest
from lxml import html

from history4feed.h4fscripts import h4f


URL = "https://www.esentire.com/blog/example-post"
BODY = """
<div class="BlogBodyV2__ContentLeft">
  <p>The article begins with a substantive introduction.</p>
  <ul><li>First observation<ul><li><a href="/blog/supporting-post">Supporting detail</a></li></ul></li>
      <li>Second observation</li></ul>
  <table><tr><td>Observed result</td></tr></table>
  <div class="BlogBodyV2__GetStarted"><p>Talk to sales.</p></div>
  <div class="BlogAuthorV2"><p>Author biography.</p></div>
</div>
"""


def page(canonical, body):
    return f'<html><head><link rel="canonical" href="{canonical}"></head><body>{body}</body></html>'


def test_esentire_preserves_the_canonical_article_lists_and_table():
    capture = html.fromstring(h4f.extract_article_html(page(URL, BODY), URL + "?source=rss"))

    assert capture.xpath(".//li/text()") == ["First observation", "Second observation"]
    assert capture.xpath(".//li//li/a/text()") == ["Supporting detail"]
    assert capture.xpath(".//li//li/a/@href") == ["https://www.esentire.com/blog/supporting-post"]
    assert capture.xpath(".//td/text()") == ["Observed result"]
    assert capture.xpath(".//p/text()") == ["The article begins with a substantive introduction."]


@pytest.mark.parametrize(
    ("request_url", "canonical", "body"),
    [
        (URL, URL + "-different", BODY),
        (URL, URL, BODY + BODY),
        (URL, URL, "<p>Old publisher template.</p>"),
        (URL.replace("www.esentire.com", "example.org"), URL, BODY),
    ],
)
def test_esentire_unmatched_pages_use_default_extraction(monkeypatch, request_url, canonical, body):
    class Summary:
        def __init__(self, *args, **kwargs):
            pass

        def summary(self):
            return "<p>Normal extraction fallback.</p>"

    monkeypatch.setattr(h4f, "ReadabilityDocument", Summary)
    assert h4f.extract_article_html(page(canonical, body), request_url) == "<p>Normal extraction fallback.</p>"
