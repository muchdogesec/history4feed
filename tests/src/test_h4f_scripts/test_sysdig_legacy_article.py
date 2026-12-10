from lxml import html

from history4feed.h4fscripts.h4f import extract_article_html


def test_sysdig_archive_uses_the_short_wordpress_article_body():
    page = """
    <html><body>
      <main>
        <h1>Release announcement</h1>
        <div class="entry-content wp-block-post-content is-layout-constrained">
          <p>We are releasing another version today.</p>
          <p>Here are the highlights:</p>
          <ul><li>Documentation updates</li></ul>
          <p><a href="/blog/background/">Release background</a></p>
        </div>
        <div class="site-navigation">Sign up to read our latest articles.</div>
      </main>
    </body></html>
    """
    article = html.fromstring(extract_article_html(page, "https://sysdig.com/blog/release-announcement/"))
    assert article.xpath(".//p/text()") == [
        "We are releasing another version today.",
        "Here are the highlights:",
    ]
    assert article.xpath(".//li/text()") == ["Documentation updates"]
    assert article.xpath(".//a/@href") == ["https://sysdig.com/blog/background/"]
    assert "Sign up" not in article.text_content()
