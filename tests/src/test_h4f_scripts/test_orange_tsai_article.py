import pytest
from lxml import html

from history4feed.h4fscripts import h4f
from history4feed.h4fscripts.exceptions import history4feedException


ARTICLE_URL = "https://blog.orange.tw/posts/2011-04-yesterday/"


def page(body, source=ARTICLE_URL + "index.html"):
    return f"""
    <html><head><meta property="og:url" content="{source}"></head>
    <body>
      <h1>Publisher navigation</h1>
      <article class="post h-entry">
        <header><h1 class="posttitle p-name">日記</h1></header>
        <div class="content e-content">{body}</div>
      </article>
      <footer><p>Unrelated footer</p></footer>
    </body></html>
    """


@pytest.mark.parametrize("url", [ARTICLE_URL, ARTICLE_URL + "index.html"])
def test_extracts_the_exact_microformat_article(url):
    article = html.fragment_fromstring(h4f.extract_article_html(
        page('<p>這是公開的文章。這是另一句。</p><img src="/images/illustration.png">'), url
    ))
    assert article.xpath(".//p/text()") == ["這是公開的文章。這是另一句。"]
    assert article.xpath(".//img/@src") == ["https://blog.orange.tw/images/illustration.png"]
    assert "Publisher navigation" not in article.text_content()
    assert "Unrelated footer" not in article.text_content()


def test_keeps_short_image_only_posts():
    result = h4f.extract_article_html(page('<img src="/images/photo.jpg">'), ARTICLE_URL)
    assert 'src="https://blog.orange.tw/images/photo.jpg"' in result


@pytest.mark.parametrize("source", [
    "https://blog.orange.tw/posts/2011-04-another-post/index.html",
    "https://example.com/posts/2011-04-yesterday/index.html",
])
def test_rejects_a_different_publisher_route(source):
    with pytest.raises(history4feedException, match="no unique matching article body"):
        h4f.extract_article_html(page("<p>Other content</p>", source), ARTICLE_URL)
