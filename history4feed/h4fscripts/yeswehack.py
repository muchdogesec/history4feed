"""Resolve legacy YesWeHack RSS article URLs through the publisher's sitemap."""

from functools import lru_cache
import re
import time
from urllib.parse import urlsplit
from xml.etree import ElementTree

import requests
from lxml import html
from lxml_html_clean import Cleaner
from urllib3.exceptions import HTTPError


HOST = "www.yeswehack.com"
ORIGIN = f"https://{HOST}"
SITEMAPS = ("/sitemap-0.xml", "/server-sitemap.xml")
MAX_RESPONSE_BYTES = 2_000_000
LEGACY_PATH = re.compile(r"/en/blog/([a-zA-Z0-9]+(?:-[a-zA-Z0-9]+)+)/?")
CANONICAL_PATH = re.compile(
    r"/(?:community|customer-stories|dojo|lab|learn-bug-bounty|news|security-best-practices)"
    r"/([a-zA-Z0-9]+(?:-[a-zA-Z0-9]+)+)/?"
)


def publisher_slug(link, pattern):
    try:
        parsed = urlsplit(link)
    except ValueError:
        return None
    if parsed.scheme != "https" or parsed.netloc != HOST or parsed.query or parsed.fragment:
        return None
    match = pattern.fullmatch(parsed.path)
    return match[1] if match else None


def fetch_publisher_response(url, media_types):
    with requests.get(url, allow_redirects=False, stream=True, timeout=(3, 6)) as response:
        content_type = response.headers.get("content-type", "").split(";", 1)[0]
        if response.status_code != 200 or content_type not in media_types:
            return None
        response.raw.decode_content = True
        body = response.raw.read(MAX_RESPONSE_BYTES + 1)
        if not body or len(body) > MAX_RESPONSE_BYTES:
            return None
    return body


@lru_cache(maxsize=1)
def article_catalog(period):
    candidates = {}
    for path in SITEMAPS:
        try:
            data = fetch_publisher_response(ORIGIN + path, {"text/xml", "application/xml"})
            if data is None:
                return {}
            root = ElementTree.fromstring(data)
        except (requests.RequestException, HTTPError, OSError, ElementTree.ParseError):
            return {}
        for item in root.findall("{*}url/{*}loc"):
            link = (item.text or "").strip()
            slug = publisher_slug(link, CANONICAL_PATH)
            if slug:
                candidates.setdefault(slug, set()).add(link)
    return {slug: next(iter(links)) for slug, links in candidates.items() if len(links) == 1}


def fetch_legacy_article(link):
    slug = publisher_slug(link, LEGACY_PATH)
    if not slug:
        return None
    target = article_catalog(int(time.monotonic() // 900)).get(slug)
    return fetch_canonical_article(target) if target else None


def fetch_canonical_article(target):
    if not publisher_slug(target, CANONICAL_PATH):
        return None
    try:
        body = fetch_publisher_response(target, {"text/html"})
        if body is None:
            return None
        document = html.document_fromstring(body)
    except (requests.RequestException, HTTPError, OSError, ValueError, html.etree.ParserError):
        return None
    if document.xpath("//head/link[@rel='canonical']/@href") != [target]:
        return None
    return body, "text/html", target


def preserve_canonical_article(page, url):
    document = html.document_fromstring(page, base_url=url)
    bodies = document.xpath("//main//article[not(ancestor::article)]")
    if len(bodies) != 1:
        return None
    article = Cleaner(style=True, safe_attrs_only=True).clean_html(bodies[0])
    if len(article.text_content().split()) < 60:
        return None
    article.make_links_absolute(url, resolve_base_href=False)
    return html.tostring(article, encoding="unicode")
