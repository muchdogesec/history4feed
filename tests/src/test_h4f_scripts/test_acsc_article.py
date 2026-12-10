import pytest
from lxml import html

from history4feed.h4fscripts import h4f


@pytest.mark.parametrize("kind, node_type", [("alert", "alert"), ("advisory", "advisories")])
def test_acsc_uses_the_complete_published_notice(monkeypatch, kind, node_type):
    url = f"https://www.cyber.gov.au/{kind}/example"
    page = f"""
    <html><head><link rel="canonical" href="{url}"></head><body><main>
      <article class="node node--type-{node_type} node--view-mode-full">
        <section><h2>Overview</h2><p>The publisher introduces the notice here.</p></section>
        <section><h2>Recommendations</h2>
          <p>The recommendations are published in a separate section.</p>
          <ul><li>Review the relevant guidance.</li></ul>
          <table><tr><td>Supporting data</td></tr></table>
          <a href="/guidance/example">Read the guidance</a>
        </section>
        <aside>Related publications</aside>
      </article>
      <article class="node node--type-{node_type} node--view-mode-teaser">
        <p>Preview of a different notice.</p>
      </article>
    </main></body></html>
    """
    monkeypatch.setattr(h4f, "ReadabilityDocument", lambda *args, **kwargs: pytest.fail("used summary"))

    notice = html.fromstring(h4f.extract_article_html(page, url))

    assert notice.xpath(".//h2/text()") == ["Overview", "Recommendations"]
    assert notice.xpath(".//td/text()") == ["Supporting data"]
    assert notice.xpath(".//li/text()") == ["Review the relevant guidance."]
    assert notice.xpath(".//a/@href") == ["https://www.cyber.gov.au/guidance/example"]
    assert "Related publications" not in notice.text_content()
    assert "Preview of a different notice." not in notice.text_content()


def test_acsc_falls_back_when_the_canonical_points_to_another_notice(monkeypatch):
    page = """
    <html><head><link rel="canonical" href="https://www.cyber.gov.au/alert/different"></head>
    <body><main><article class="node--type-alert node--view-mode-full">
      <p>Content for a different notice.</p>
    </article></main></body></html>
    """

    class Summary:
        def __init__(self, *args, **kwargs):
            pass

        def summary(self):
            return "<p>Normal extraction fallback.</p>"

    monkeypatch.setattr(h4f, "ReadabilityDocument", Summary)

    assert h4f.extract_article_html(page, "https://www.cyber.gov.au/alert/example") == (
        "<p>Normal extraction fallback.</p>"
    )
