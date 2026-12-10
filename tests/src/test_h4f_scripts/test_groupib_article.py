from lxml import html

from history4feed.h4fscripts.h4f import extract_article_html


def test_groupib_keeps_the_narrative_and_the_indicator_appendix():
    rows = "".join(f"<tr><th>File {index}</th><td>Example digest {index}</td></tr>" for index in range(100))
    page = f"""
    <html><body>
      <nav>Publisher navigation</nav>
      <div class="blog-post-content">
        <div class="blog-post-content__section--text">
          <h2>Introduction</h2>
          <p>The article describes the observed behavior and links to
              <a href="/blog/background/">its background</a>.</p>
        </div>
        <div class="blog-post-content__section">
          <figure><img src="/images/analysis.png"><figcaption>Analysis figure</figcaption></figure>
        </div>
        <div class="blog-post-content__section">
          <h2>Indicators of compromise</h2>
          <table>{rows}</table>
        </div>
      </div>
      <footer>Publisher footer</footer>
    </body></html>
    """
    capture = html.fromstring(extract_article_html(page, "https://www.group-ib.com/blog/example/"))
    assert capture.xpath(".//h2/text()") == ["Introduction", "Indicators of compromise"]
    assert capture.xpath(".//a/@href") == ["https://www.group-ib.com/blog/background/"]
    assert capture.xpath(".//img/@src") == ["https://www.group-ib.com/images/analysis.png"]
    assert len(capture.xpath(".//table//tr")) == 100
    assert "Publisher navigation" not in capture.text_content()
    assert "Publisher footer" not in capture.text_content()
