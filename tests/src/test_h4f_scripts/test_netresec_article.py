import pytest
from lxml import html

from history4feed.h4fscripts import h4f


ARTICLE_PATH = "/?page=Blog&month=2024-10&post=Example-Article"
ARTICLE_URL = "https://www.netresec.com" + ARTICLE_PATH


def publisher_page(link=ARTICLE_PATH, narrative="<p>A short publisher note explains what the video shows.</p>"):
    return f"""<?xml version="1.0" encoding="utf-8"?>
    <html><body>
      <div class="blogPost"><article>
        <h2><a class="blogPostTitle" href="{link}">Example article</a></h2>
        <video controls="true"><source src="/media/tutorial.mp4"></video>
        {narrative}
        <p class="shadyText">Posted by the author</p><p>Tags: Tutorial</p>
      </article></div>
      <aside><p>Other articles and subscription details.</p></aside>
    </body></html>
    """


def test_netresec_retains_short_article_and_media_with_xml_declaration():
    result = html.fromstring(h4f.extract_article_html(publisher_page(), ARTICLE_URL))
    assert result.xpath(".//p/text()") == ["A short publisher note explains what the video shows."]
    assert result.xpath(".//h2/a/@href") == [ARTICLE_URL]
    assert result.xpath(".//video/source/@src") == ["https://www.netresec.com/media/tutorial.mp4"]


@pytest.mark.parametrize("page", [
    publisher_page(ARTICLE_PATH.replace("Example-Article", "Another-Article")),
    publisher_page(narrative=""),
    "<html><body><p>Listing with no article body.</p></body></html>",
])
def test_netresec_rejects_wrong_or_empty_body(page):
    with pytest.raises(h4f.history4feedException, match="Netresec capture"):
        h4f.extract_article_html(page, ARTICLE_URL)


def test_netresec_rejects_redirect_to_generic_listing(monkeypatch):
    monkeypatch.setattr(h4f, "fetch_page_with_retries", lambda *args, **kwargs: (
        b"<p>Generic page</p>", "text/html", "https://www.netresec.com/?page=Blog",
    ))
    with pytest.raises(h4f.history4feedException, match="different article"):
        h4f.get_full_text(ARTICLE_URL, use_scrapfly_asp=False)


@pytest.mark.parametrize("slug", ["PCAP-or-it-didn%27t-happen", "PCAP-or-it-didn't-happen"])
def test_netresec_matches_publisher_apostrophe_slug(slug):
    encoded = ARTICLE_PATH.replace("Example-Article", "PCAP-or-it-didn%27t-happen")
    requested = ARTICLE_URL.replace("Example-Article", slug)
    result = html.fromstring(h4f.extract_article_html(publisher_page(encoded), requested))
    assert result.xpath(".//p/text()") == ["A short publisher note explains what the video shows."]


@pytest.mark.parametrize("escape", ["%26", "%2F", "%2527"])
def test_netresec_does_not_accept_other_slug_escapes(escape):
    from urllib.parse import urlsplit

    assert h4f.netresec_article_query(urlsplit(ARTICLE_URL.replace("Example", f"a{escape}b"))) is None


def test_netresec_matches_canonical_consecutive_hyphens():
    canonical = ARTICLE_PATH.replace("Example-Article", "No-more-Wine---NetworkMiner")
    url = "https://www.netresec.com" + canonical
    result = html.fromstring(h4f.extract_article_html(publisher_page(canonical), url))
    assert result.xpath(".//h2/a/@href") == [url]

    with pytest.raises(h4f.history4feedException, match="different article identity"):
        h4f.extract_article_html(publisher_page(canonical.replace("---", "-")), url)
