from lxml import html

from history4feed.h4fscripts.h4f import extract_article_html


def test_anthropic_working_paper_keeps_the_complete_abstract_and_download():
    page = """
    <html><body>
      <main><article>
        <header>
          <h1>A working paper</h1>
          <a href="/research/working-papers/2026-02/paper.pdf">Download PDF</a>
        </header>
        <div><section>
          <h2>Abstract</h2>
          <p>The first paragraph introduces the study.</p>
          <p>The second paragraph summarizes the results.</p>
        </section></div>
      </article></main>
      <footer>Unrelated site links</footer>
    </body></html>
    """
    url = "https://www.anthropic.com/research/working-papers/2026-02"
    capture = html.fromstring(extract_article_html(page, url))

    assert capture.xpath(".//section/p/text()") == [
        "The first paragraph introduces the study.",
        "The second paragraph summarizes the results.",
    ]
    assert capture.xpath(".//a/@href") == [f"{url}/paper.pdf"]
    assert "Unrelated site links" not in capture.text_content()
