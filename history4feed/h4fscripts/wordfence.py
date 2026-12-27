"""Read historical Wordfence articles from the publisher's public post API."""

import json
import re
from html import unescape
from urllib.parse import urlsplit

import requests
from lxml import etree, html
from lxml_html_clean import Cleaner


POSTS_URL = "https://www.wordfence.com/wp-json/wp/v2/posts"
ARTICLE_PATH = re.compile(r"/blog/[0-9]{4}/[0-9]{2}/([a-z0-9]+(?:-+[a-z0-9]+)*)/?")
MAX_RESPONSE_BYTES = 2_000_000
REVIEWED_POST_RESPONSE_LIMITS = {
    "/blog/2026/12/quarterly-wordpress-threat-intelligence-report-q3-2026": 2_200_000,
}


def article_path(url):
    try:
        location = urlsplit(url)
    except ValueError:
        return None
    if (
        location.scheme != "https"
        or location.netloc not in {"wordfence.com", "www.wordfence.com"}
        or location.query
        or location.fragment
    ):
        return None
    match = ARTICLE_PATH.fullmatch(location.path)
    return (location.path.rstrip("/"), match[1]) if match else None


def fetch_historical_article(url):
    """Use only public, canonical content for the exact requested article."""
    identity = article_path(url)
    if identity is None:
        return None
    response_limit = REVIEWED_POST_RESPONSE_LIMITS.get(identity[0], MAX_RESPONSE_BYTES)
    params = {
        "slug": identity[1],
        "per_page": 2,
        "_fields": "link,status,title,content",
    }
    try:
        with requests.get(
            POSTS_URL, params=params, allow_redirects=False, stream=True, timeout=(3, 6),
        ) as response:
            media_type = response.headers.get("Content-Type", "").partition(";")[0].strip().lower()
            if response.status_code != 200 or media_type != "application/json":
                return None
            payload = bytearray()
            for chunk in response.iter_content(chunk_size=64_000):
                payload.extend(chunk)
                if len(payload) > response_limit:
                    return None
        posts = json.loads(payload)
        if not isinstance(posts, list) or len(posts) != 1 or not isinstance(posts[0], dict):
            return None
        post = posts[0]
        source = post.get("link")
        if not isinstance(source, str) or article_path(source) != identity or post.get("status") != "publish":
            return None
        content = post.get("content")
        title = post.get("title")
        if not isinstance(content, dict) or content.get("protected") is not False or not isinstance(title, dict):
            return None
        markup = content.get("rendered")
        heading = title.get("rendered")
        if not isinstance(markup, str) or not markup.strip() or not isinstance(heading, str) or not heading.strip():
            return None
        article = html.fragment_fromstring(markup, create_parent="article")
        article = Cleaner(style=True, safe_attrs_only=True, remove_unknown_tags=False).clean_html(article)
        if not article.text_content().strip():
            return None
        title_element = html.Element("h1")
        title_element.text = unescape(heading)
        article.insert(0, title_element)
        article.make_links_absolute(source, resolve_base_href=False)
        return html.tostring(article, encoding="unicode"), "text/html", None
    except (requests.RequestException, etree.ParserError, ValueError):
        return None
