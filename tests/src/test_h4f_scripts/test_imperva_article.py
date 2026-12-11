from lxml import html

from history4feed.h4fscripts import h4f


def test_imperva_uses_the_complete_canonical_blog_body():
    url = "https://www.imperva.com/blog/example-post/"
    page = f"""
    <html><head><link rel="canonical" href="{url}"></head><body>
      <div class="article-content">
        <p>The original blog introduction starts here.</p>
        <h2>Findings</h2><p>The publisher provides additional detail.</p>
        <table><tr><td>Observed result</td></tr></table>
        <a href="/resources/description">Read the supporting research</a>
        <form><p>Sign up for additional updates.</p></form>
      </div>
      <div class="related-post"><p>A preview of a different post.</p></div>
    </body></html>
    """

    body = html.fromstring(h4f.extract_article_html(page, url))

    assert body.xpath(".//h2/text()") == ["Findings"]
    assert body.xpath(".//p/text()") == [
        "The original blog introduction starts here.",
        "The publisher provides additional detail.",
    ]
    assert body.xpath(".//td/text()") == ["Observed result"]
    assert body.xpath(".//a/@href") == ["https://www.imperva.com/resources/description"]
    assert "A preview of a different post." not in body.text_content()


def test_imperva_leaves_a_page_with_a_different_canonical_to_the_normal_extractor(monkeypatch):
    page = """
    <html><head><link rel="canonical" href="https://www.imperva.com/blog/different-post/"></head>
    <body><div class="article-content"><p>A different publication.</p></div></body></html>
    """

    class Summary:
        def __init__(self, *args, **kwargs):
            pass

        def summary(self):
            return "<p>Normal extraction fallback.</p>"

    monkeypatch.setattr(h4f, "ReadabilityDocument", Summary)

    assert h4f.extract_article_html(page, "https://www.imperva.com/blog/example-post/") == (
        "<p>Normal extraction fallback.</p>"
    )
