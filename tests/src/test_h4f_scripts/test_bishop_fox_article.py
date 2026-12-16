from lxml import html
import pytest

from history4feed.h4fscripts import h4f


@pytest.mark.parametrize(
    "path,canonical,expected",
    [
        ("/blog/introduction-to-aws-cloud-security", "/blog/introduction-to-aws-cloud-security", True),
        ("/blog/guide-to-aws-s3-buckets-security", "/blog/introduction-to-aws-cloud-security", True),
        ("/blog/unrelated-article", "/blog/introduction-to-aws-cloud-security", False),
    ],
)
def test_bishop_fox_capture_keeps_split_editorial_sections(monkeypatch, path, canonical, expected):
    page = f"""
    <html><head><link rel="canonical" href="{canonical}"></head><body>
      <article class="content-wrapper content-wrapper__narrow">
        <p>Article boilerplate outside the editorial sections.</p>
        <div class="text-bfx-dark-gray prose mx-auto"><p>Opening paragraph.</p></div>
        <div class="text-bfx-dark-gray prose mx-auto"><p>Closing paragraph.</p></div>
      </article>
    </body></html>
    """
    monkeypatch.setattr(
        h4f,
        "ReadabilityDocument",
        lambda *args, **kwargs: type("Fallback", (), {"summary": lambda self: "<p>Fallback</p>"})(),
    )

    capture = html.fromstring(h4f.extract_article_html(page, f"https://bishopfox.com{path}"))

    if expected:
        assert capture.xpath(".//p/text()") == ["Opening paragraph.", "Closing paragraph."]
    else:
        assert capture.text_content() == "Fallback"
