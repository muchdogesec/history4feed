import pytest

from history4feed.h4fscripts import h4f


ARTICLE_URL = "https://openai.com/index/example-article"


@pytest.mark.parametrize(
    "url,canonical,second_article,expected",
    [
        (ARTICLE_URL, ARTICLE_URL + "/", "", True),
        (ARTICLE_URL, "https://openai.com/index/another-article", "", False),
        (ARTICLE_URL, "", "", False),
        (ARTICLE_URL, ARTICLE_URL, "<article><p>Another article.</p></article>", False),
        ("https://example.org/index/example-article", ARTICLE_URL, "", False),
    ],
)
def test_openai_keeps_the_unique_canonical_editorial_article(monkeypatch, url, canonical, second_article, expected):
    class ExcerptFallback:
        def summary(self):
            return "<p>Only the first editorial paragraph.</p>"

    monkeypatch.setattr(h4f, "ReadabilityDocument", lambda *args, **kwargs: ExcerptFallback())
    link = f'<link rel="canonical" href="{canonical}">' if canonical else ""
    page = f"""
      <html><head>{link}</head><body>
        <main>
          <h1>Article title</h1>
          <article>
            <section><p>Only the first editorial paragraph.</p></section>
            <nav><p>In-page navigation.</p></nav>
            <section><h2>Results</h2><p>The second section explains the outcome.</p></section>
            <section data-testid="citations">
              <p>See <a href="/research/example/">the cited research</a>.</p>
            </section>
          </article>
          {second_article}
          <aside><p>Subscribe for updates.</p></aside>
        </main>
      </body></html>
    """
    result = h4f.extract_article_html(page, url)
    if expected:
        assert "The second section explains the outcome." in result
        assert "https://openai.com/research/example/" in result
        assert "In-page navigation." not in result
        assert "Subscribe for updates." not in result
    else:
        assert result == "<p>Only the first editorial paragraph.</p>"
