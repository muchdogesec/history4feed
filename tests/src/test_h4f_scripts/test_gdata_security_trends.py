from unittest.mock import patch

from lxml import html
import pytest

from history4feed.h4fscripts import h4f
from history4feed.h4fscripts.exceptions import history4feedException


URL = "https://blog.gdatasoftware.com/2019/12/35671-early-detection-and-repulsion-of-dangerous-attacks"
IMAGE_ROOT = "/fileadmin/_processed_/policy/"


def article_page(*, canonical=URL, image_count=7):
    figures = "".join(
        f'<img src="{IMAGE_ROOT}{number}.jpg" alt="Figure {number}">' for number in range(image_count)
    )
    return f"""
      <html><head><link rel="canonical" href="{canonical}"></head><body>
        <nav>Publisher navigation</nav>
        <main>
          <h1 class="nm-article-title">Practices for safer IT</h1>
          <div class="nm-article-blog">
            <p class="nm-article-teaser">Highlights from the article.</p>
            <div class="nm-article-content">
              <h2>Backup guidance</h2><p>Check your backups regularly.</p>
              {figures}
              <p>Closing recommendations.</p>
            </div>
          </div>
          <p>More publisher stories</p>
        </main>
      </body></html>
    """


def test_gdata_trends_preserves_the_article_and_its_figures():
    result = html.fromstring(h4f.extract_article_html(article_page(), URL))

    assert result.xpath(".//p/text()") == [
        "Highlights from the article.",
        "Check your backups regularly.",
        "Closing recommendations.",
    ]
    assert result.xpath(".//img/@src") == [
        f"https://blog.gdatasoftware.com{IMAGE_ROOT}{index}.jpg" for index in range(7)
    ]


@pytest.mark.parametrize(
    ("page", "error"),
    [
        (article_page(canonical=URL + "-different"), "no unique matching canonical article body"),
        (article_page(image_count=6), "missing its hero or contributor portraits"),
    ],
)
def test_gdata_trends_rejects_incomplete_publisher_captures(page, error):
    with pytest.raises(history4feedException, match=error):
        h4f.extract_article_html(page, URL)


def test_gdata_trends_rejects_redirect_to_another_article():
    with patch.object(
        h4f, "_fetch_article_page", return_value=((article_page().encode(), "text/html", URL + "-other"), False)
    ):
        with pytest.raises(history4feedException, match="resolved to a different article"):
            h4f.get_full_text_with_preview(URL, False)


def test_other_gdata_articles_continue_to_use_standard_extraction():
    fallback = "<div><p>Standard article extraction.</p></div>"
    with patch.object(h4f, "ReadabilityDocument") as reader:
        reader.return_value.summary.return_value = fallback
        assert h4f.extract_article_html(article_page(), URL + "-other") == fallback
