from lxml import html

from history4feed.h4fscripts import h4f


def test_hibp_preserves_the_breach_description_and_deduplicates_responsive_details():
    url = "https://haveibeenpwned.com/Breach/ExampleSite"
    page = f"""
    <html><head><link rel="canonical" href="{url}"></head><body><main>
      <section class="breach-details py-5"><div class="container">
        <div class="row">
          <div class="card-body"><h2>Breach overview</h2>
            <p>The publisher describes what was exposed and when.</p>
            <a href="/FAQs">Read the documentation</a>
          </div>
          <div class="d-none d-lg-block"><h2>Breach details</h2>
            <dl><dt>Affected records</dt><dd>Example record count</dd></dl>
          </div>
        </div>
        <div class="d-lg-none"><h2>Breach details</h2><p>Mobile copy.</p></div>
      </div></section>
      <section><p>Separate subscription and marketing material.</p></section>
    </main></body></html>
    """

    captured = html.fromstring(h4f.extract_article_html(page, url))

    assert captured.xpath(".//h2/text()") == ["Breach overview", "Breach details"]
    assert captured.xpath(".//p/text()") == ["The publisher describes what was exposed and when."]
    assert captured.xpath(".//dd/text()") == ["Example record count"]
    assert captured.xpath(".//a/@href") == ["https://haveibeenpwned.com/FAQs"]
