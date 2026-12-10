from lxml import html

from history4feed.h4fscripts.h4f import extract_article_html


def test_cybereason_archive_preserves_the_article_body():
    page = """
    <html><body>
      <div class="cr-mln__blog-post">
        <h1>Publisher headline</h1>
        <div class="columns cr-mln__blog-post--body page-center">
          <div><h2>Show notes</h2><p>Some context for the episode.</p></div>
          <div>
            <h2>Transcript</h2>
            <p>The episode transcript is part of the original publication.</p>
            <p><a href="/research">Read the related research</a></p>
          </div>
        </div>
      </div>
      <aside><p>Sign up for the newsletter.</p></aside>
    </body></html>
    """

    result = html.fromstring(
        extract_article_html(page, "https://www.cybereason.com/blog/archived-episode")
    )

    assert "cr-mln__blog-post--body" in result.classes
    assert result.xpath(".//h2/text()") == ["Show notes", "Transcript"]
    assert result.xpath(".//a/@href") == ["https://www.cybereason.com/research"]
    assert "Sign up for the newsletter." not in result.text_content()
