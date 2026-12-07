from unittest.mock import patch

from requests import Timeout

from history4feed.h4fscripts import yeswehack


LEGACY = "https://www.yeswehack.com/en/blog/unique-article"
CANONICAL = "https://www.yeswehack.com/news/unique-article"
SECOND = "https://www.yeswehack.com/community/unique-article"


def sitemap(*links):
    urls = "".join(f"<url><loc>{link}</loc></url>" for link in links)
    return f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>'.encode()


def page(canonical):
    return f'<html><head><link rel="canonical" href="{canonical}"></head><body>Article</body></html>'.encode()


def test_fetch_legacy_article_requires_a_publisher_confirmed_canonical():
    payload = page(CANONICAL)
    with patch.object(yeswehack, "article_catalog", return_value={"unique-article": CANONICAL}), patch.object(
        yeswehack, "fetch_publisher_response", return_value=payload,
    ) as fetch:
        assert yeswehack.fetch_legacy_article(LEGACY) == (payload, "text/html", CANONICAL)
        fetch.assert_called_once_with(CANONICAL, {"text/html"})
        fetch.return_value = page(SECOND)
        assert yeswehack.fetch_legacy_article(LEGACY) is None


def test_off_scope_links_do_not_fetch_the_catalog():
    with patch.object(yeswehack, "article_catalog") as catalog:
        for link in (
            LEGACY.replace("https:", "http:"),
            LEGACY.replace(".com/", ".com.example.org/"),
            LEGACY + "?redirect=1",
            LEGACY + "#fragment",
            CANONICAL,
            "https://[invalid",
        ):
            assert yeswehack.fetch_legacy_article(link) is None
        catalog.assert_not_called()


def test_duplicate_identical_sitemap_targets_are_allowed_but_ambiguous_slugs_are_not():
    catalog = yeswehack.article_catalog.__wrapped__
    with patch.object(yeswehack, "fetch_publisher_response", side_effect=(sitemap(CANONICAL), sitemap(CANONICAL))):
        assert catalog(0) == {"unique-article": CANONICAL}
    with patch.object(yeswehack, "fetch_publisher_response", side_effect=(sitemap(CANONICAL), sitemap(SECOND))):
        assert catalog(0) == {}


def test_partial_catalog_is_not_used_if_second_sitemap_fails():
    catalog = yeswehack.article_catalog.__wrapped__
    with patch.object(yeswehack, "fetch_publisher_response", side_effect=(sitemap(CANONICAL), Timeout())):
        assert catalog(0) == {}


def test_missing_and_unreachable_canonical_article_fall_back():
    with patch.object(yeswehack, "article_catalog", return_value={"unique-article": CANONICAL}), patch.object(
        yeswehack, "fetch_publisher_response", side_effect=(None, Timeout()),
    ):
        assert yeswehack.fetch_legacy_article(LEGACY) is None
        assert yeswehack.fetch_legacy_article(LEGACY) is None
