from lxml import html

from history4feed.h4fscripts.h4f import extract_article_html


def test_bishop_fox_retains_canonical_article_and_editorial_image():
    url = "https://bishopfox.com/blog/example-article"
    page = """
    <html>
      <head><link rel="canonical" href="/blog/example-article"></head>
      <body>
        <aside><p>Related article outside the publisher body.</p></aside>
        <article class="content-wrapper content-wrapper__narrow">
          <h1>Example article</h1>
          <p>The first editorial paragraph introduces the topic.</p>
          <figure>
            <img src="/assets/figures/example.png" alt="Editorial figure">
            <figcaption>Editorial caption</figcaption>
          </figure>
          <p>The second editorial paragraph preserves the conclusion.</p>
          <footer><p>Publisher newsletter signup.</p></footer>
        </article>
      </body>
    </html>
    """

    result = html.fromstring(extract_article_html(page, url))

    assert result.xpath(".//p/text()") == [
        "The first editorial paragraph introduces the topic.",
        "The second editorial paragraph preserves the conclusion.",
    ]
    assert result.xpath(".//img/@src") == ["https://bishopfox.com/assets/figures/example.png"]
    assert result.xpath(".//figcaption/text()") == ["Editorial caption"]
