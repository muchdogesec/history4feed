from lxml import html

from history4feed.h4fscripts.h4f import extract_article_html


def test_bitsight_keeps_all_drupal_article_sections_and_ignores_teasers():
    page = """
    <html><body><main>
      <article class="node node--type-blog node--view-mode-full">
        <h1>Publisher article</h1>
        <div class="layout__region layout__region--content">
          <div class="block-inline-blocktext">
            <h2>First section</h2>
            <p>The first section describes the source research.</p>
          </div>
          <div class="block-inline-blockimage">
            <img src="/assets/figure.png" alt="Article figure">
          </div>
          <div class="block-inline-blocktext">
            <h2>Second section</h2>
            <p>The second section explains the conclusion.</p>
            <table><tr><th>Measurement</th><td>Example result</td></tr></table>
          </div>
        </div>
      </article>
      <article class="node node--type-blog node--view-mode-teaser">
        <p>A preview of a different article.</p>
      </article>
    </main></body></html>
    """
    result = html.fromstring(extract_article_html(page, "https://www.bitsight.com/blog/example"))
    assert result.xpath(".//h2/text()") == ["First section", "Second section"]
    assert result.xpath(".//img/@src") == ["https://www.bitsight.com/assets/figure.png"]
    assert result.xpath(".//table//td/text()") == ["Example result"]
    assert "A preview of a different article." not in result.text_content()
