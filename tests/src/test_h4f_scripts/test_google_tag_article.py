from lxml import html

from history4feed.h4fscripts.h4f import extract_article_html


def test_google_tag_keeps_separate_bulletin_sections_and_list_items():
    url = "https://blog.google/threat-analysis-group/archive-bulletin/"
    page = """
    <html><body>
      <main><article>
        <section class="uni-article-hero"><h1>Archive bulletin</h1></section>
        <div class="uni-content uni-blog-article-container article-container__content">
          <section class="uni-article-paragraph">
            <div class="rich-text"><p>This bulletin covers two reporting periods.</p></div>
          </section>
          <section class="uni-article-paragraph">
            <div class="rich-text"><h2>First period</h2><ul><li>First finding</li></ul></div>
          </section>
          <section class="uni-article-paragraph">
            <div class="rich-text"><h2>Second period</h2><ul><li>Second finding</li></ul></div>
          </section>
        </div>
      </article></main>
      <footer><div class="article-container__content"><p>Site links</p></div></footer>
    </body></html>
    """

    capture = html.fromstring(extract_article_html(page, url))

    assert capture.xpath(".//p/text()") == ["This bulletin covers two reporting periods."]
    assert capture.xpath(".//h2/text()") == ["First period", "Second period"]
    assert capture.xpath(".//li/text()") == ["First finding", "Second finding"]
