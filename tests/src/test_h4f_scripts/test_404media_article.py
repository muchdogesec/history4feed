import pytest

from history4feed.h4fscripts import h4f


ARTICLE_URL = "https://www.404media.co/example-public-article/"


@pytest.mark.parametrize(
    "canonical,access,expected",
    [
        (ARTICLE_URL, "public", True),
        (ARTICLE_URL, "members", False),
        ("https://www.404media.co/another-article/", "public", False),
    ],
)
def test_404media_prefers_canonical_public_article_body(monkeypatch, canonical, access, expected):
    page = f"""
    <html><head><link rel="canonical" href="{canonical}"></head><body>
      <div class="post-hero__excerpt">Hero excerpt</div>
      <article class="post post-access-{access}">
        <div class="post__content no-overflow">
          <p>Full publisher paragraph with a <a href="/related/">relative link</a>.</p>
          <div class="outpost-pub-container">Publisher subscription prompt</div>
        </div>
      </article>
    </body></html>
    """
    monkeypatch.setattr(
        h4f, "ReadabilityDocument", lambda *args, **kwargs: type(
            "ReadabilityFallback", (), {"summary": lambda self: "<p>Hero excerpt</p>"}
        )(),
    )

    result = h4f.extract_article_html(page, ARTICLE_URL)

    if expected:
        assert "Full publisher paragraph" in result
        assert 'href="https://www.404media.co/related/"' in result
        assert "Hero excerpt" not in result
        assert "Publisher subscription prompt" not in result
    else:
        assert result == "<p>Hero excerpt</p>"
