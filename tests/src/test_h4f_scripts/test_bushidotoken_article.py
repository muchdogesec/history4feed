import pytest

from history4feed.h4fscripts import h4f


ARTICLE_URL = "https://blog.bushidotoken.net/2021/06/example-article.html"


@pytest.mark.parametrize(
    "canonical,extra_body,expected",
    [
        (ARTICLE_URL, "", True),
        ("https://blog.bushidotoken.net/2021/06/different.html", "", False),
        ("", "", False),
        (ARTICLE_URL, '<div class="post-body entry-content"><p>Another body.</p></div>', False),
    ],
)
def test_bushidotoken_prefers_the_unique_canonical_article_body(monkeypatch, canonical, extra_body, expected):
    class Excerpt:
        def summary(self):
            return "<p>Short teaser.</p>"

    monkeypatch.setattr(h4f, "ReadabilityDocument", lambda *args, **kwargs: Excerpt())
    link = f'<link rel="canonical" href="{canonical}">' if canonical else ""
    page = f"""
      <html><head>{link}</head><body>
        <div>Site navigation outside the article.</div>
        <article>
          <h3 class="post-title entry-title">Article headline</h3>
          <div class="post-body entry-content">
            <p>First paragraph of the full article.</p>
            <p>Last paragraph of the full article.</p>
            <figure><img src="/media/figure.jpeg" alt="Article figure"></figure>
            <footer>Footer navigation.</footer>
          </div>
          {extra_body}
        </article>
      </body></html>
    """
    result = h4f.extract_article_html(page, ARTICLE_URL)
    if expected:
        assert "First paragraph of the full article." in result
        assert "Last paragraph of the full article." in result
        assert 'src="https://blog.bushidotoken.net/media/figure.jpeg"' in result
        assert "Site navigation" not in result
        assert "Footer navigation" not in result
    else:
        assert result == "<p>Short teaser.</p>"


def test_bushidotoken_keeps_old_posts_with_line_breaks_instead_of_paragraphs():
    first = "An opening section of the full article. " * 12
    second = "A concluding section with background and references. " * 12
    page = f"""
      <html><head><link rel="canonical" href="{ARTICLE_URL}"></head><body>
        <article>
          <h3 class="post-title entry-title">Article headline</h3>
          <div class="post-body entry-content">
            <div>{first}<br><br>{second}</div>
            <div class="separator"><img src="/media/old-figure.jpeg"></div>
          </div>
        </article>
      </body></html>
    """
    result = h4f.extract_article_html(page, ARTICLE_URL)
    assert first.strip() in result
    assert second.strip() in result
    assert 'src="https://blog.bushidotoken.net/media/old-figure.jpeg"' in result
