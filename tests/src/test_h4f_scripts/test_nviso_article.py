from lxml import html

from history4feed.h4fscripts.h4f import extract_article_html


def test_nviso_preserves_article_footnotes_and_excludes_publisher_widgets():
    url = "https://blog.nviso.eu/2026/11/17/defensive-analysis/"
    page = f"""
    <html><head><link rel="canonical" href="{url}"></head><body>
      <article><div class="entry-content">
        <p>Article evidence and <a href="#reference-1">its source</a>.</p>
        <figure><img src="/figure.png"><figcaption>Figure 1</figcaption></figure>
        <ol class="wp-block-footnotes"><li id="reference-1">
          <a href="https://example.org/reference">Reference 1</a>
        </li></ol>
        <div class="ppseries-nav-landmark">Series navigation</div>
        <div class="eeat-multiple-authors">Author widget</div>
        <div class="eeat-author-box" id="eeat-author-box-session">Dynamic author widget</div>
        <div class="sharedaddy">Sharing widget</div>
      </div></article>
    </body></html>
    """
    capture = html.fromstring(extract_article_html(page, url))
    assert capture.xpath(".//ol/li/a/@href") == ["https://example.org/reference"]
    assert capture.xpath(".//p/a/@href") == [url + "#reference-1"]
    assert capture.xpath(".//img/@src") == ["https://blog.nviso.eu/figure.png"]
    assert not any(widget in capture.text_content() for widget in (
        "Series navigation", "Author widget", "Dynamic author widget", "Sharing widget",
    ))
