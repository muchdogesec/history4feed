from unittest.mock import patch

import pytest
from lxml import html

from history4feed.h4fscripts import h4f
from history4feed.h4fscripts.exceptions import history4feedException


URL = (
    "https://openssf.org/press-release/2023/11/01/"
    "openjs-foundation-warns-consumer-privacy-and-security-at-risk-in-three-quarters-of-a-billion-websites/"
)
COVER = "https://openssf.org/uploads/research-cover.png"
BODY = """
<div class="content-inner">
  <p>Study results and community recommendations.</p>
  <ul>
    <li><a href="https://openjsf.org/certification/">Certification programme</a></li>
    <li><a href="https://openjsf.org/blog/">News and blog</a></li>
    <li><a href="https://slack-invite.openjsf.org/">Community workspace</a></li>
  </ul>
  <p>End of the announcement.</p>
  <script src="/untrusted.js"></script>
</div>
"""


def post_page(*, canonical=URL, article_body=BODY, post_id="post-3807", categories="category-blog category-press-release"):
    return f"""
      <html>
        <head>
          <link rel="canonical" href="{canonical}">
          <meta property="og:image" content="{COVER}">
        </head>
        <body>
          <article id="{post_id}" class="post {categories}">
            <div class="inner-wrap">
              <div class="post-content">
                <span class="post-featured-img"><img src="{COVER}"></span>
                {article_body}
              </div>
              <p>Other publisher stories.</p>
            </div>
          </article>
        </body>
      </html>
    """


def test_openjs_announcement_preserves_resource_list_and_separate_cover():
    with patch.object(h4f, "_fetch_article_page", return_value=((post_page().encode(), "text/html", URL), False)):
        article, content_type, cover = h4f.get_full_text_with_preview(URL, False)
    parsed = html.fromstring(article)

    assert content_type == "text/html"
    assert cover == COVER
    assert parsed.xpath(".//ul/li/a/@href") == [
        "https://openjsf.org/certification/",
        "https://openjsf.org/blog/",
        "https://slack-invite.openjsf.org/",
    ]
    assert parsed.xpath(".//p/text()") == [
        "Study results and community recommendations.",
        "End of the announcement.",
    ]
    assert not parsed.xpath(".//script | .//img")


@pytest.mark.parametrize("page_override", [
    {"canonical": "https://openssf.org/press-release/2023/11/01/another-announcement/"},
    {"article_body": BODY + BODY},
    {"article_body": '<div class="content-inner"><p> </p></div>'},
    {"post_id": "post-3808"},
    {"categories": "category-press-release"},
])
def test_openjs_announcement_requires_the_exact_canonical_public_body(page_override):
    with pytest.raises(history4feedException, match="OpenSSF announcement has no unique matching canonical article body"):
        h4f.extract_article_html(post_page(**page_override), URL)


@pytest.mark.parametrize("url", [
    URL.replace("openssf.org", "example.com"),
    URL + "?hsLang=en",
    "https://openssf.org/press-release/2023/11/02/another-press-release/",
    "https://openssf.org/blog/2023/11/01/another-article/",
])
def test_other_urls_keep_normal_extraction(url):
    fallback = "<div><p>Existing usual extraction</p></div>"
    with patch.object(h4f, "ReadabilityDocument") as reader:
        reader.return_value.summary.return_value = fallback
        assert h4f.extract_article_html(post_page(), url) == fallback


def test_openjs_announcement_rejects_redirect_to_other_article():
    other = "https://openssf.org/press-release/2023/11/02/another-press-release/"
    with patch.object(h4f, "_fetch_article_page", return_value=((post_page().encode(), "text/html", other), False)):
        with pytest.raises(history4feedException, match="OpenSSF announcement resolved to a different article"):
            h4f.get_full_text_with_preview(URL, False)
