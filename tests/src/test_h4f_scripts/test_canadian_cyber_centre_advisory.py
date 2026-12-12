import pytest
from lxml import html

from history4feed.h4fscripts import h4f


ADVISORY = "https://www.cyber.gc.ca/en/alerts-advisories/example-security-advisory"
BODY = """
<main>
    <h1 id="wb-cont">Example security advisory</h1>
    <div class="block block-field-blocknodecccs-threatsbody clearfix">
        <div class="field field--name-body field--type-text-with-summary field--item">
            <p>Updates are available for a component in the product.</p>
            <ul><li>Example Manager<ul><li>Versions before 2.4</li></ul></li></ul>
            <p>Consult the accompanying guidance for your environment.</p>
            <ul><li><a href="/en/guidance/example">Read guidance</a></li></ul>
        </div>
    </div>
    <aside>Related publications</aside>
</main>
"""


@pytest.mark.parametrize("host", ["www.cyber.gc.ca", "cyber.gc.ca"])
def test_canadian_advisory_preserves_nested_versions_without_canonical(monkeypatch, host):
    monkeypatch.setattr(h4f, "ReadabilityDocument", lambda *args, **kwargs: pytest.fail("used summary"))
    url = ADVISORY.replace("www.cyber.gc.ca", host)

    notice = html.fromstring(h4f.extract_article_html(BODY, url))

    assert notice.xpath(".//li/ul/li/text()") == ["Versions before 2.4"]
    assert notice.xpath(".//a/@href") == [f"https://{host}/en/guidance/example"]
    assert "Related publications" not in notice.text_content()


@pytest.mark.parametrize(("url", "head"), [
    (ADVISORY.replace("www.cyber.gc.ca", "example.com"), ""),
    (ADVISORY, '<link rel="canonical" href="https://www.cyber.gc.ca/en/alerts-advisories/other-advisory">'),
])
def test_canadian_advisory_falls_back_for_wrong_source(monkeypatch, url, head):
    class Summary:
        def __init__(self, *args, **kwargs):
            pass

        def summary(self):
            return "<p>Normal extraction fallback.</p>"

    monkeypatch.setattr(h4f, "ReadabilityDocument", Summary)
    page = f"<html><head>{head}</head><body>{BODY}</body></html>"
    assert h4f.extract_article_html(page, url) == "<p>Normal extraction fallback.</p>"
