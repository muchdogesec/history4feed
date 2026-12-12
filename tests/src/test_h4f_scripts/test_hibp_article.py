import pytest
from lxml import html

from history4feed.h4fscripts import h4f


def test_hibp_preserves_the_breach_description_and_deduplicates_responsive_details():
    url = "https://haveibeenpwned.com/Breach/ExampleSite"
    page = f"""
    <html><head><link rel="canonical" href="{url}"></head><body><main>
      <section class="breach-details py-5"><div class="container">
        <div class="row">
          <div class="card-body"><h2>What Happened</h2>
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

    assert captured.xpath(".//h2/text()") == ["What Happened", "Breach details"]
    assert captured.xpath(".//p/text()") == ["The publisher describes what was exposed and when."]
    assert captured.xpath(".//dd/text()") == ["Example record count"]
    assert captured.xpath(".//a/@href") == ["https://haveibeenpwned.com/FAQs"]

@pytest.mark.parametrize("canonical,heading", [
    ("https://haveibeenpwned.com/Breach/AnotherSite", "What Happened"),
    ("https://haveibeenpwned.com/Breach/ExampleSite", "Breach details"),
])
def test_hibp_rejects_wrong_notice_or_missing_narrative(canonical, heading):
    url = "https://haveibeenpwned.com/Breach/ExampleSite"
    page = f"""
    <html><head><link rel="canonical" href="{canonical}"></head><body><main>
      <section class="breach-details"><div class="container"><div class="row">
        <h2>{heading}</h2><p>Account protection advice.</p>
      </div></div></section>
    </main></body></html>
    """
    with pytest.raises(h4f.history4feedException, match="HIBP capture"):
        h4f.extract_article_html(page, url)


def test_hibp_rejects_redirect_to_generic_page(monkeypatch):
    url = "https://haveibeenpwned.com/Breach/ExampleSite"
    monkeypatch.setattr(h4f, "_fetch_article_page", lambda *_: (
        (b"<p>Generic page</p>", "text/html", "https://haveibeenpwned.com/"), False,
    ))
    with pytest.raises(h4f.history4feedException, match="different notice"):
        h4f.get_full_text_with_preview(url, use_scrapfly_asp=False)
