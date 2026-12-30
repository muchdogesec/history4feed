import pytest
from lxml import html

from history4feed.h4fscripts import h4f


ARTICLE_URL = "https://flashpoint.io/blog/editorial-article/"


@pytest.mark.parametrize("canonical", [ARTICLE_URL, "https://flashpoint.io/blog/other-article/"])
def test_flashpoint_preserves_canonical_article_media(monkeypatch, canonical):
    class ExcerptFallback:
        def summary(self):
            return "<p>Generic excerpt.</p>"

    monkeypatch.setattr(h4f, "ReadabilityDocument", lambda *args, **kwargs: ExcerptFallback())
    page = f"""
        <html><head><link rel="canonical" href="{canonical}"></head>
        <body><main>
          <article class="blog-single__entry">
            <div class="blog-single__breadcrumb">Blog breadcrumbs</div>
            <div class="blog-single__hero-copy">
              <h1>Article title</h1><p>Publisher editorial lead.</p>
            </div>
            <div class="blog-single__hero-media">
              <img src="/images/cover.jpg" alt="Cover">
            </div>
            <div class="blog-single__share"><img src="/images/share.png"></div>
            <p>Complete article narrative.</p>
            <figure><img src="/images/figure.png"><figcaption>Article figure.</figcaption></figure>
            <div class="blog-single__cta-copy"><p>Subscribe to updates.</p></div>
          </article>
        </main></body></html>
    """
    result = h4f.extract_article_html(page, ARTICLE_URL)
    if canonical != ARTICLE_URL:
        assert result == "<p>Generic excerpt.</p>"
        return

    article = html.fromstring(result)
    assert article.xpath(".//h1/text()") == ["Article title"]
    assert article.xpath(".//p/text()") == ["Publisher editorial lead.", "Complete article narrative."]
    assert article.xpath(".//img/@src") == [
        "https://flashpoint.io/images/cover.jpg",
        "https://flashpoint.io/images/figure.png",
    ]
    assert article.xpath(".//figcaption/text()") == ["Article figure."]
