from lxml import html

from history4feed.h4fscripts.h4f import extract_article_html


def test_sophos_keeps_all_sections_from_the_publisher_blog_body():
    page = """
    <html><body>
      <main>
        <h1>Access controls for workplaces</h1>
        <div class="blog-content__body min-w-0 flex-1">
          <h2>Contractor access</h2>
          <p>Start with a defined role for each contractor.</p>
          <h2>Guest access</h2>
          <p>Review any outstanding guest access after the project ends.</p>
          <a href="/en-us/blog/access-review">Read about access reviews</a>
        </div>
        <aside><p>An unrelated product sidebar.</p></aside>
      </main>
      <footer><div class="blog-content__body"><p>Site links</p></div></footer>
    </body></html>
    """
    url = "https://www.sophos.com/en-us/blog/workplace-access"
    capture = html.fromstring(extract_article_html(page, url))

    assert capture.xpath(".//h2/text()") == ["Contractor access", "Guest access"]
    assert capture.xpath(".//p/text()") == [
        "Start with a defined role for each contractor.",
        "Review any outstanding guest access after the project ends.",
    ]
    assert capture.xpath(".//a/@href") == ["https://www.sophos.com/en-us/blog/access-review"]
