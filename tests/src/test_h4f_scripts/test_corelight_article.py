import pytest

from history4feed.h4fscripts import h4f


ARTICLE_URL = "https://corelight.com/blog/example-article"


@pytest.mark.parametrize(
    "canonical,expected_article",
    [(ARTICLE_URL, True), ("https://corelight.com/blog/another-article", False)],
)
def test_corelight_prefers_the_canonical_editorial_body(monkeypatch, canonical, expected_article):
    class NewsletterFallback:
        def summary(self):
            return "<p>Subscribe to the newsletter</p>"

    monkeypatch.setattr(h4f, "ReadabilityDocument", lambda *args, **kwargs: NewsletterFallback())
    page = f"""
    <html><head><link rel="canonical" href="{canonical}"></head><body>
      <main>
        <article>
          <div class="atlas-blog-post__body">
            <h2>Editorial heading</h2>
            <p>The full article starts here.</p>
            <img src="/hubfs/article-image.png">
          </div>
        </article>
        <aside><p>Subscribe to the newsletter</p></aside>
      </main>
    </body></html>
    """

    result = h4f.extract_article_html(page, ARTICLE_URL)

    if expected_article:
        assert "Editorial heading" in result
        assert "The full article starts here." in result
        assert 'src="https://corelight.com/hubfs/article-image.png"' in result
        assert "Subscribe to the newsletter" not in result
    else:
        assert result == "<p>Subscribe to the newsletter</p>"
