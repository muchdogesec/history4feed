from lxml import html

from history4feed.h4fscripts.h4f import extract_article_html


def test_symantec_preserves_both_rich_text_sections_and_media():
    page = """
      <div class="blog-post-page__content">
        <header class="blog-post-page__header"><p>Publisher header</p></header>
        <div class="paragraph paragraph-rich-text prose">
          <h2>Key findings</h2><p>The first section contains the incident findings.</p>
        </div>
        <div class="paragraph paragraph-image-inline prose">
          <figure><img src="/images/timeline.png" alt="Timeline"><figcaption>Incident timeline</figcaption></figure>
        </div>
        <div class="paragraph paragraph-rich-text prose">
          <h2>Analysis</h2><p>The second section links to <a href="/source">supporting material</a>.</p>
        </div>
        <aside class="about-author"><p>Author biography</p></aside>
        <div class="blog-post-page__recommended"><h3>Recommended reading</h3></div>
      </div>
    """
    captured = html.fromstring(extract_article_html(page, "https://www.security.com/threat-intelligence/incident-report"))
    assert captured.xpath(".//h2/text()") == ["Key findings", "Analysis"]
    assert captured.xpath(".//img/@src") == ["https://www.security.com/images/timeline.png"]
    assert captured.xpath(".//figcaption/text()") == ["Incident timeline"]
    assert captured.xpath(".//a/@href") == ["https://www.security.com/source"]
    assert "Publisher header" not in captured.text_content()
    assert "Author biography" not in captured.text_content()
    assert "Recommended reading" not in captured.text_content()
