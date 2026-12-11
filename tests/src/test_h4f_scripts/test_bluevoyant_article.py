from lxml import html

from history4feed.h4fscripts.h4f import extract_article_html


def test_bluevoyant_keeps_rich_text_from_the_main_blog_column():
    page = """
    <html><body>
      <main>
        <div class="contentWithSidebar__grid">
          <div class="contentWithSidebar__main">
            <div class="basicSection__content">
              <div class="rte">
                <h2>Investigation findings</h2>
                <p>The report describes how responders verified the affected systems.</p>
                <a href="/blog/background">Read the background</a>
                <table><tr><td>Endpoint inventory</td></tr></table>
              </div>
            </div>
            <div class="basicSection__item -codeSyntaxHighlighted">
              <div><textarea id="myCodeEditor-100">&lt;example&gt;
  print("safe")</textarea></div>
            </div>
            <form><textarea id="feedback">Reader feedback form</textarea></form>
            <div class="rte"><p>The remaining endpoints were verified the next day.</p></div>
          </div>
          <aside><p>Download an unrelated report</p></aside>
        </div>
      </main>
      <div class="contentWithSidebar__main">
        <div class="rte"><p>Footer recommendation</p></div>
      </div>
    </body></html>
    """
    capture = html.fromstring(extract_article_html(page, "https://www.bluevoyant.com/blog/example"))

    assert capture.xpath(".//h2/text()") == ["Investigation findings"]
    assert capture.xpath(".//a/@href") == ["https://www.bluevoyant.com/blog/background"]
    assert capture.xpath(".//td/text()") == ["Endpoint inventory"]
    assert capture.xpath(".//pre/code/text()") == ['<example>\n  print("safe")']
    assert not capture.xpath(".//form | .//textarea | .//example")
    assert "Reader feedback form" not in capture.text_content()
    assert "The remaining endpoints were verified the next day." in capture.text_content()
    assert "Download an unrelated report" not in capture.text_content()
    assert "Footer recommendation" not in capture.text_content()
