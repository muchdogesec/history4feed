from base64 import b64encode
from collections import Counter
from dataclasses import dataclass
from datetime import UTC
from hashlib import sha256
import time
from io import BytesIO, StringIO
from xml.dom.minidom import Element, parse
import os
import re
from history4feed.app.settings import history4feed_server_settings as settings
import requests
from dateutil.parser import parse as parse_date
from lxml import html
from lxml_html_clean import Cleaner
from readability import Document as ReadabilityDocument
import brotli
from types import SimpleNamespace
from . import logger
from .opengraph import publisher_og_image
from .xml_utils import getAtomLink, getFirstChildByTag, getFirstElementByTag, getText
from .yeswehack import fetch_canonical_article, fetch_legacy_article, preserve_canonical_article
from .exceptions import (
    history4feedException,
    HTTPFetchError,
    UnknownFeedtypeException,
    FetchRedirect,
    ScrapflyError,
)
import fake_useragent
from urllib.parse import parse_qs, urljoin, urlsplit
from celery.exceptions import SoftTimeLimitExceeded


SINGAPORE_CSA_ARTICLE_PATH = r"/alerts-and-advisories/(?:alerts|advisories)/[a-z0-9]+(?:-[a-z0-9]+)*/?"


PUBDATE_TAGS =  [
    # --- Publication / Creation Variants (Highest Priority) ---
    "pubDate",          # Core RSS 2.0 item publication date
    "published",        # Core Atom item publication date
    "dcterms:issued",   # Dublin Core formal publication date
    "dcterms:created",  # Dublin Core explicit resource creation date
    "creation_date",    # Common custom CMS/database export tag
    "date",             # Common un-namespaced fallback tag

    # --- Modification / Update Variants (Lowest Priority) ---
    "updated",          # Core Atom item modification date
    "dc:date",          # Dublin Core general/modification date
    "lastBuildDate",    # Core RSS feed/item refresh date
    "dcterms:modified", # Dublin Core explicit resource modification date
    "modified_date",    # Common custom database-to-XML export tag
    "update_date",      # Custom e-commerce and API feed modification tag
    "a10:updated"       # Microsoft .NET SyndicationFeed framework variant
]


def fetch_page_with_retries(
    url, retry_count=3, sleep_seconds=settings.WAYBACK_SLEEP_SECONDS, **kwargs
):
    ua = fake_useragent.UserAgent()
    session = requests.Session()
    session.max_redirects = 3
    headers = kwargs.get("headers", {})
    headers.update(
        {
            "User-Agent": ua.random,
        }
    )
    kwargs.update(headers=headers)
    error = None
    for i in range(retry_count + 1):
        try:
            if i > 0:
                backoff_time = sleep_seconds * 1.5 ** (i - 1)
                logger.warning(
                    f"failed to fetch {url}, retrying in {backoff_time}...",
                    exc_info=error,
                )
                time.sleep(backoff_time)
            return fetch_page(session, url, **kwargs)
        except (FatalError, SoftTimeLimitExceeded):
            raise
        except BaseException as e:
            error = e
    raise ConnectionError(
        f"could not fetch `{url}` after {retry_count} retries: {error}"
    ) from error


class FatalError(Exception):
    pass


def as_bytes(data):
    if isinstance(data, bytes):
        return data
    elif isinstance(data, str):
        return data.encode("utf-8")
    else:
        raise TypeError(f"data must be bytes or str, got {type(data)}")

def fetch_page(
    session, url, headers=None, use_scrapfly_asp=False, timeout=None, **kwargs
) -> tuple[bytes, str, str]:
    proxy_apikey = settings.SCRAPFLY_APIKEY
    headers = headers or {}
    request_options = {} if timeout is None else {"timeout": timeout}

    if proxy_apikey:
        headers, result = fetch_with_scapfly(
            session, url, headers, proxy_apikey, use_scrapfly_asp, **request_options
        )
        return as_bytes(result.content), result.content_type, result.url

    logger.info(f"Fetching `{url}`")
    resp: requests.Response = session.get(url, headers=headers, **request_options)
    content = resp.content
    if not resp.ok:
        raise HTTPFetchError(url, resp.status_code, resp.reason)

    # some times, wayback returns br encoding, try decompressing
    try:
        content = brotli.decompress(content)
    except Exception as err:
        logger.print(f"brotli decompress fail: {err}")
    return content, resp.headers.get("content-type"), resp.url


def fetch_with_scapfly(session, url, headers, proxy_apikey, use_scrapfly_asp=False, *, timeout=None):
    logger.info(f"Fetching `{url}` via scrapfly.io")
    headers = dict((f"headers[{k}]", v) for k, v in headers.items())
    params = dict(
        **headers,
        key=proxy_apikey,
        url=url,
        country="us,ca,mx,gb,fr,de,au,at,be,hr,cz,dk,ee,fi,ie,se,es,pt,nl",
    )
    if use_scrapfly_asp:
        params["asp"] = "true"
    request_options = {} if timeout is None else {"timeout": timeout}
    resp = session.get("https://api.scrapfly.io/scrape", params=params, **request_options)
    json_data = resp.json()
    if resp.status_code != 200:
        raise ScrapflyError(json_data)
    result = SimpleNamespace(**json_data["result"])
    if result.status_code > 499:
        raise FatalError(
            f"Got server error {result.status_code} from `{url}`, stopping"
        )
    if result.status_code > 399:
        raise history4feedException(
            f"PROXY_GET Request failed for `{url}`, status: {result.status_code}, reason: {result.status}"
        )
    elif result.status_code > 299:
        raise FetchRedirect(
            f"PROXY_GET for `{url}` redirected, status: {result.status_code}, reason: {result.status}"
        )
    if getattr(result, 'format', None) in ["blob", "clob"]:
        blob_resp = session.get(result.content, params=dict(key=proxy_apikey), **request_options)
        result.content = blob_resp.content
    return headers, result


FEED_HTTP_TIMEOUT = (10, 90)


def parse_feed_from_url(url):
    data, content_type, url = fetch_page_with_retries(url, retry_count=0, timeout=FEED_HTTP_TIMEOUT)
    return parse_feed_from_content(data, url)


def list_item_text_counts(node):
    return Counter(
        text for item in node.xpath(".//li")
        if (text := " ".join(item.text_content().split()))
    )


def remove_repeated_cisa_advisory_sections(document):
    bodies = document.xpath(
        '//main//*[contains(concat(" ", normalize-space(@class), " "), " icsa-etb ")]'
        '/*[contains(concat(" ", normalize-space(@class), " "), " c-expandable-textbox__body2 ")]'
    )
    seen = set()
    removed = False
    for body in bodies:
        sections = []
        for child in body:
            if not sections or child.tag == "hr":
                sections.append([])
            sections[-1].append(child)
        for section in sections:
            if len(section) < 3 or [child.tag for child in section[:2]] != ["hr", "h5"]:
                continue
            # Match the complete block so identical prose with different links or
            # other markup remains associated with its original heading.
            key = tuple(html.tostring(child, with_tail=False) for child in section)
            if key in seen:
                for child in section:
                    child.drop_tree()
                removed = True
            else:
                seen.add(key)
    return removed


def hibp_notice_path(location):
    if (
        location.scheme == "https"
        and location.netloc == "haveibeenpwned.com"
        and re.fullmatch(r"/Breach/[A-Za-z0-9]+/?", location.path)
    ):
        return location.path.rstrip("/")
    return None


def netresec_article_query(location):
    query = location.query.replace("'", "%27")
    slug_part = r"[A-Za-z0-9]+(?:%27[A-Za-z0-9]+)*"
    if (
        location.scheme == "https"
        and location.netloc == "www.netresec.com"
        and location.path == "/"
        and not location.fragment
        and len(query) <= 280
        and re.fullmatch(
            rf"page=Blog&month=[0-9]{{4}}-(?:0[1-9]|1[0-2])&post={slug_part}(?:-+{slug_part})*",
            query,
        )
    ):
        return query
    return None

def extract_netresec_article(page: str, url: str, article_query: str) -> str:
    document = html.document_fromstring(
        page.encode("utf-8"), base_url=url, parser=html.HTMLParser(encoding="utf-8")
    )
    bodies = document.xpath(
        '//div[contains(concat(" ", normalize-space(@class), " "), " blogPost ")]/article'
    )
    if len(bodies) != 1:
        raise history4feedException("Netresec capture has no unique article body")
    body = bodies[0]
    titles = body.xpath(
        './h2/a[contains(concat(" ", normalize-space(@class), " "), " blogPostTitle ")'
        ' and normalize-space()]/@href'
    )
    if len(titles) != 1 or netresec_article_query(urlsplit(urljoin(url, titles[0]))) != article_query:
        raise history4feedException("Netresec capture has a different article identity")
    for element in body.xpath(
        './/nav|.//footer|.//form'
        '|./div[contains(concat(" ", normalize-space(@class), " "), " byline-name ")]'
        '|./div[contains(concat(" ", normalize-space(@class), " "), " dateline ")]'
        '|./p[contains(concat(" ", normalize-space(@class), " "), " shadyText ")]'
        '|./p[starts-with(normalize-space(), "Tags:")]'
    ):
        element.drop_tree()
    cleaned = Cleaner(style=True, safe_attrs_only=True).clean_html(body)
    if not cleaned.xpath(".//p[normalize-space()]"):
        raise history4feedException("Netresec capture is missing its article narrative")
    cleaned.make_links_absolute(url, resolve_base_href=False)
    return html.tostring(cleaned, encoding="unicode")


def datadog_event_path(location):
    path = location.path.removesuffix("/")
    if (
        location.scheme == "https"
        and location.netloc == "securitylabs.datadoghq.com"
        and not location.query
        and not location.fragment
        and path in {
            "/articles/bsides-zurich-recap-2022",
            "/articles/cloud-native-security-con-2023",
        }
    ):
        return path
    return None


def extract_datadog_event(page, url, path):
    document = html.document_fromstring(page, base_url=url)
    canonicals = document.xpath('//head/link[@rel="canonical"]/@href')
    if len(canonicals) > 1:
        raise history4feedException("Datadog event capture has multiple canonical permalinks")
    if canonicals:
        identity_links = canonicals
    else:
        # The publisher omits rel=canonical on these archived articles. Its
        # rendered Reddit share controls carry the exact article permalink.
        share_links = document.xpath('//a[@title="reddit"]/@href')
        identity_links = []
        for link in share_links:
            share = urlsplit(link)
            if (share.scheme, share.netloc, share.path) == ("https", "www.reddit.com", "/submit"):
                identity_links.extend(parse_qs(share.query).get("url", []))
    if not identity_links or any(
        not identity or datadog_event_path(urlsplit(urljoin(url, identity))) != path
        for identity in identity_links
    ):
        raise history4feedException("Datadog event capture has no matching publisher permalink")

    bodies = document.xpath(
        '//main//article/div/div[contains(concat(" ", normalize-space(@class), " "), " article-content ")]'
    )
    if len(bodies) != 1 or not bodies[0].xpath(".//p[normalize-space()]"):
        raise history4feedException("Datadog event capture has no unique article body")
    body = Cleaner(style=True, safe_attrs_only=True).clean_html(bodies[0])
    body.make_links_absolute(url, resolve_base_href=False)
    return html.tostring(body, encoding="unicode")


def openssf_openjs_announcement(location):
    return (
        location.scheme == "https"
        and location.netloc == "openssf.org"
        and location.path.removesuffix("/") == (
            "/press-release/2023/11/01/"
            "openjs-foundation-warns-consumer-privacy-and-security-at-risk-in-three-quarters-of-a-billion-websites"
        )
        and not location.query
        and not location.fragment
    )


def is_gdata_security_trends_2020(location):
    return (
        location.scheme == "https"
        and location.netloc == "blog.gdatasoftware.com"
        and location.path == "/2019/12/35671-early-detection-and-repulsion-of-dangerous-attacks"
        and not location.query
        and not location.fragment
    )


def extract_article_html(page: str, url: str) -> str:
    location = urlsplit(url)
    datadog_event = datadog_event_path(location)
    if datadog_event:
        return extract_datadog_event(page, url, datadog_event)
    netresec_article = netresec_article_query(location)
    if netresec_article:
        return extract_netresec_article(page, url, netresec_article)
    hibp_notice = hibp_notice_path(location)
    openjs_announcement = openssf_openjs_announcement(location)
    gdata_security_trends_2020 = is_gdata_security_trends_2020(location)
    orange_tsai_article = (
        location.scheme == "https"
        and location.netloc == "blog.orange.tw"
        and re.fullmatch(r"/posts/[0-9]{4}-[0-9]{2}-[a-z0-9-]+(?:/index\.html|/)?", location.path)
    )
    bushidotoken_article = (
        location.scheme == "https"
        and location.netloc == "blog.bushidotoken.net"
        and re.fullmatch(r"/[0-9]{4}/(?:0[1-9]|1[0-2])/[a-z0-9]+(?:-[a-z0-9]+)*\.html", location.path)
    )
    truesec_article = (
        location.scheme == "https"
        and location.netloc == "www.truesec.com"
        and re.fullmatch(r"/hub/blog/[a-z0-9]+(?:-[a-z0-9]+)*/?", location.path)
    )
    ibm_editorial_interview = (
        location.scheme == "https"
        and location.netloc == "www.ibm.com"
        and location.path.rstrip("/") in {
            "/think/x-force/cyber-frontlines-norman-dorsch",
            "/think/x-force/cyber-frontlines-greg-tkaczyk",
            "/think/x-force/cyber-frontlines-brenden-glynn",
            "/think/x-force/cyber-frontlines-sandra-bernardo",
        }
    )
    body_xpath = None
    canonical_optional = False
    excluded_body_xpath = ".//nav|.//footer|.//form"
    if hibp_notice:
        body_xpath = (
            '//main//section[contains(concat(" ", normalize-space(@class), " "), " breach-details ")]'
            '/div[contains(concat(" ", normalize-space(@class), " "), " container ")]'
            '/div[contains(concat(" ", normalize-space(@class), " "), " row ")]'
        )
    elif openjs_announcement:
        # Readability drops the published resource list from this WordPress press release.
        body_xpath = (
            '//article[@id="post-3807"'
            ' and contains(concat(" ", normalize-space(@class), " "), " category-blog ")'
            ' and contains(concat(" ", normalize-space(@class), " "), " category-press-release ")]'
            '/div[contains(concat(" ", normalize-space(@class), " "), " inner-wrap ")]'
            '/div[contains(concat(" ", normalize-space(@class), " "), " post-content ")]'
            '/div[contains(concat(" ", normalize-space(@class), " "), " content-inner ")]'
        )
    elif gdata_security_trends_2020:
        # Readability drops this article's published hero and contributor portraits.
        body_xpath = (
            '//main[.//h1[contains(concat(" ", normalize-space(@class), " "), " nm-article-title ")'
            ' and normalize-space()]]'
            '//div[contains(concat(" ", normalize-space(@class), " "), " nm-article-blog ")'
            ' and ./p[contains(concat(" ", normalize-space(@class), " "), " nm-article-teaser ")]'
            ' and ./div[contains(concat(" ", normalize-space(@class), " "), " nm-article-content ")]]'
        )
    elif ibm_editorial_interview:
        # Readability retains many answers but drops the separate interview questions.
        body_xpath = (
            '//div[contains(concat(" ", normalize-space(@class), " "), " body-article-8 ")]'
            '/div[contains(concat(" ", normalize-space(@class), " "), " cmp-container ")]'
        )
        editorial_component = " or ".join(
            'contains(concat(" ", normalize-space(@class), " "), " ' + component + ' ")'
            for component in ("rich-text", "standalone-title", "link", "image-dm")
        )
        excluded_body_xpath += f"|./*[not({editorial_component})]"
    elif orange_tsai_article:
        body_xpath = (
            '//article[contains(concat(" ", normalize-space(@class), " "), " h-entry ")'
            ' and ./header/h1[contains(concat(" ", normalize-space(@class), " "), " posttitle ")'
            ' and normalize-space()]]'
            '/div[contains(concat(" ", normalize-space(@class), " "), " e-content ")]'
        )
    elif truesec_article:
        # Readability can select the hidden consent fallback instead of the article.
        body_xpath = (
            '//main/section[contains(concat(" ", normalize-space(@class), " "), " site-header--spacing ")'
            ' and ./header/h1[normalize-space()]]'
            '/div/*[contains(concat(" ", normalize-space(@class), " "), " wysiwyg ")'
            ' and not(@data-hs-form-fallback or @hidden)]'
        )
        excluded_body_xpath += '|.//*[@data-hs-form-fallback or @hidden]'
    elif (
        location.scheme == "https"
        and location.netloc == "www.nist.gov"
        and re.fullmatch(r"/blogs/cybersecurity-insights/[a-z0-9]+(?:-[a-z0-9]+)+/?", location.path)
    ):
        # Readability can drop headings, links and figures from the Drupal article field.
        body_xpath = (
            '//*[contains(concat(" ", normalize-space(@class), " "), " nist-page__region--content ")]'
            '/*[1][contains(concat(" ", normalize-space(@class), " "), " nist-block ")]'
            '/*[contains(concat(" ", normalize-space(@class), " "), " text-with-summary ")]'
        )
    elif (
        location.scheme == "https"
        and location.netloc == "blog.nviso.eu"
        and re.fullmatch(r"/[0-9]{4}/[0-9]{2}/[0-9]{2}/[a-z0-9-]+/?", location.path)
    ):
        # Readability drops WordPress's footnotes even when the narrative survives.
        body_xpath = (
            '//article[not(ancestor::article)]'
            '/div[contains(concat(" ", normalize-space(@class), " "), " entry-content ")]'
        )
        excluded_body_xpath += (
            '|./*[contains(concat(" ", normalize-space(@class), " "), " ppseries-nav-landmark ")]'
            '|./*[contains(concat(" ", normalize-space(@class), " "), " eeat-multiple-authors ")]'
            '|./*[contains(concat(" ", normalize-space(@class), " "), " eeat-author-box ")]'
            '|./*[contains(concat(" ", normalize-space(@class), " "), " sharedaddy ")]'
        )
    elif (
        location.scheme == "https"
        and location.netloc == "www.404media.co"
        and re.fullmatch(r"/[a-z0-9]+(?:-[a-z0-9]+)+/?", location.path)
    ):
        # Readability can prefer the hero excerpt over the public article body.
        body_xpath = (
            '//article[contains(concat(" ", normalize-space(@class), " "), " post-access-public ")]'
            '/div[contains(concat(" ", normalize-space(@class), " "), " post__content ")]'
        )
        excluded_body_xpath += (
            '|.//*[contains(concat(" ", normalize-space(@class), " "), " outpost-pub-container ")]'
            '|.//blockquote[contains(concat(" ", normalize-space(@class), " "), " instagram-media ")]'
        )
    elif (
        location.scheme == "https"
        and location.netloc == "snyk.io"
        and re.fullmatch(r"/blog/[a-z0-9]+(?:-[a-z0-9]+)+/?", location.path)
    ):
        body_xpath = (
            '//main[@id="main-content"]'
            '//article[contains(concat(" ", normalize-space(@class), " "), " snyk:max-w-article ")'
            ' or contains(concat(" ", normalize-space(@class), " "), " max-w-article ")]'
            '/div[contains(concat(" ", normalize-space(@class), " "), " snyk:gap-stack-spacious ")'
            ' or contains(concat(" ", normalize-space(@class), " "), " gap-stack-spacious ")]'
        )
        excluded_body_xpath += (
            '|./article[contains(concat(" ", normalize-space(@class), " "), " snyk:group/card ")'
            ' or contains(concat(" ", normalize-space(@class), " "), " group/card ")]'
        )
    elif (
        location.scheme == "https"
        and location.netloc == "openai.com"
        and re.fullmatch(r"/index/[a-z0-9]+(?:-[a-z0-9]+)*/?", location.path)
    ):
        # Editorial sections and citations share one article. Generic extraction
        # can select a single rich-text block and omit the surrounding sections.
        body_xpath = "//main//article[not(ancestor::article) and .//p[normalize-space()]]"

    elif (
        location.scheme == "https"
        and location.netloc == "corelight.com"
        and re.fullmatch(r"/blog/[a-z0-9]+(?:-[a-z0-9]+)+/?", location.path)
    ):
        # The generic summary can pick Corelight's newsletter instead of the article.
        body_xpath = (
            '//main//article//div[contains(concat(" ", normalize-space(@class), " "),'
            ' " atlas-blog-post__body ")]'
        )

    elif (
        location.scheme == "https"
        and location.netloc == "horizon3.ai"
        and re.fullmatch(r"/attack-research/[a-z0-9-]+/[a-z0-9-]+/?", location.path)
    ):
        # The advisory body is separate from demo panels and related posts.
        body_xpath = (
            '//main//div[contains(concat(" ", normalize-space(@class), " "),'
            ' " brxe-post-content ")]'
        )

    elif (
        location.scheme == "https"
        and location.netloc == "bishopfox.com"
        and re.fullmatch(r"/blog/[a-z0-9]+(?:-[a-z0-9]+)+/?", location.path)
    ):
        body_xpath = '//article[contains(concat(" ", normalize-space(@class), " "), " content-wrapper ")]'

    elif bushidotoken_article:
        # Older posts use line breaks between paragraphs instead of paragraph tags.
        body_xpath = (
            '//article[.//h3[contains(concat(" ", normalize-space(@class), " "), " post-title ")'
            ' and contains(concat(" ", normalize-space(@class), " "), " entry-title ") and normalize-space()]]'
            '//div[contains(concat(" ", normalize-space(@class), " "), " post-body ")'
            ' and contains(concat(" ", normalize-space(@class), " "), " entry-content ")]'
        )

    elif (
        location.scheme == "https"
        and location.netloc == "www.vmray.com"
        and re.fullmatch(r"/[a-z0-9]+(?:-[a-z0-9]+)+/?", location.path)
    ):
        body_xpath = (
            '//div[contains(concat(" ", normalize-space(@class), " "),'
            ' " elementor-widget-theme-post-content ")]'
        )

    elif (
        location.scheme == "https"
        and location.netloc == "www.imperva.com"
        and re.fullmatch(r"/blog/[a-z0-9]+(?:-[a-z0-9]+)+/?", location.path)
    ):
        body_xpath = '//div[contains(concat(" ", normalize-space(@class), " "), " article-content ")]'

    elif (
        location.scheme == "https"
        and location.netloc == "www.esentire.com"
        and re.fullmatch(r"/blog/[a-z0-9]+(?:-[a-z0-9]+)+/?", location.path)
    ):
        body_xpath = '//div[contains(concat(" ", normalize-space(@class), " "), " BlogBodyV2__ContentLeft ")]'
        excluded_body_xpath += (
            '|.//*[contains(concat(" ", normalize-space(@class), " "), " BlogBodyV2__GetStarted ")]'
            '|.//*[contains(concat(" ", normalize-space(@class), " "), " BlogAuthorV2 ")]'
        )

    elif (
        location.scheme == "https"
        and location.netloc in {"cyber.gc.ca", "www.cyber.gc.ca"}
        and re.fullmatch(r"/en/alerts-advisories/[a-z0-9]+(?:-[a-z0-9]+)+/?", location.path)
    ):
        # These government notices can omit a canonical element. Their dedicated
        # Drupal body preserves nested affected-version lists and guidance links.
        canonical_optional = True
        body_xpath = (
            '//main[.//h1[@id="wb-cont" and normalize-space()]]'
            '//div[contains(concat(" ", normalize-space(@class), " "), " block-field-blocknodecccs-threatsbody ")]'
            '/div[contains(concat(" ", normalize-space(@class), " "), " field--name-body ")]'
        )

    elif (
        location.scheme == "https"
        and location.netloc == "flashpoint.io"
        and re.fullmatch(r"/blog/[a-z0-9]+(?:-[a-z0-9]+)+/?", location.path)
    ):
        # Keep the publisher lead and hero within the canonical article body.
        body_xpath = (
            '//main//article[contains(concat(" ", normalize-space(@class), " "), " blog-single__entry ")'
            ' and .//h1[normalize-space()] and .//p[normalize-space()]]'
        )
        for chrome in ("breadcrumb", "author", "share", "toc", "cta-copy", "related"):
            excluded_body_xpath += (
                '|.//*[contains(concat(" ", normalize-space(@class), " "), '
                f'" blog-single__{chrome} ")]'
            )

    if body_xpath:
        document = html.document_fromstring(page, base_url=url)
        canonicals = document.xpath('//head/link[@rel="canonical"]/@href')
        if orange_tsai_article and not canonicals:
            canonicals = document.xpath('//head/meta[@property="og:url"]/@content')
        bodies = document.xpath(body_xpath)
        expected_path = location.path.removesuffix("/index.html") if orange_tsai_article else location.path
        expected = location._replace(path=expected_path.rstrip("/"), query="", fragment="")
        canonical_matches = canonical_optional and not canonicals
        if len(canonicals) == 1:
            canonical = urlsplit(urljoin(url, canonicals[0]))
            canonical_path = canonical.path.removesuffix("/index.html") if orange_tsai_article else canonical.path
            canonical_matches = canonical._replace(path=canonical_path.rstrip("/")) == expected
        if len(bodies) == 1 and canonical_matches:
            body = bodies[0]
            for element in body.xpath(excluded_body_xpath):
                element.drop_tree()
            cleaned = Cleaner(style=True, safe_attrs_only=True).clean_html(body)
            if gdata_security_trends_2020:
                illustrations = [urlsplit(urljoin(url, src)) for src in cleaned.xpath(".//img/@src")]
                if len(illustrations) != 7 or len({asset.path for asset in illustrations}) != 7 or any(
                    asset.scheme != "https"
                    or asset.netloc != location.netloc
                    or not asset.path.startswith("/fileadmin/_processed_/")
                    for asset in illustrations
                ):
                    raise history4feedException("G DATA trends capture is missing its hero or contributor portraits")
            if ibm_editorial_interview and not cleaned.xpath(".//h2[normalize-space()]|.//h3[normalize-space()]"):
                raise history4feedException("IBM interview capture has no questions")
            if hibp_notice:
                narratives = cleaned.xpath(
                    './/h2[normalize-space()="What Happened"]'
                    '/following-sibling::*[1][self::p and normalize-space()]'
                )
                if len(narratives) != 1:
                    raise history4feedException("HIBP capture is missing its breach narrative")
            if (
                cleaned.xpath(".//p[normalize-space()]")
                or (orange_tsai_article and (cleaned.text_content().strip() or cleaned.xpath(".//img[@src]")))
                or (bushidotoken_article and len(cleaned.text_content().split()) >= 40)
            ):
                cleaned.make_links_absolute(url, resolve_base_href=False)
                return html.tostring(cleaned, encoding="unicode")
        if hibp_notice:
            raise history4feedException("HIBP capture has no unique matching canonical breach body")
        if orange_tsai_article:
            raise history4feedException("Orange Tsai capture has no unique matching article body")
        if truesec_article:
            raise history4feedException("Truesec capture has no unique matching canonical article body")
        if openjs_announcement:
            raise history4feedException("OpenSSF announcement has no unique matching canonical article body")

        if gdata_security_trends_2020:
            raise history4feedException("G DATA trends capture has no unique matching canonical article body")

        if ibm_editorial_interview:
            raise history4feedException("IBM interview capture has no unique matching canonical article body")

    acsc_notice = re.fullmatch(r"/(alert|advisory)/[a-z0-9-]+/?", location.path, re.IGNORECASE)
    if location.scheme == "https" and location.netloc == "www.cyber.gov.au" and acsc_notice:
        document = html.document_fromstring(page, base_url=url)
        canonicals = document.xpath('//head/link[@rel="canonical"]/@href')
        notice_type = "alert" if acsc_notice.group(1).lower() == "alert" else "advisories"
        notices = document.xpath(
            '//main//article[contains(concat(" ", normalize-space(@class), " "), $notice_class)'
            ' and contains(concat(" ", normalize-space(@class), " "), " node--view-mode-full ")]',
            notice_class=f" node--type-{notice_type} ",
        )
        if len(notices) == 1 and len(canonicals) == 1:
            canonical = urlsplit(urljoin(url, canonicals[0]))
            if canonical._replace(path=canonical.path.rstrip("/")) == location._replace(
                path=location.path.rstrip("/"), query="", fragment=""
            ):
                notice = notices[0]
                for element in notice.xpath(".//nav|.//aside|.//footer|.//form"):
                    element.drop_tree()
                cleaned = Cleaner(style=True, safe_attrs_only=True).clean_html(notice)
                if cleaned.xpath(".//p[normalize-space()]"):
                    cleaned.make_links_absolute(url, resolve_base_href=False)
                    return html.tostring(cleaned, encoding="unicode")

    if (
        location.scheme == "https"
        and location.netloc == "www.csa.gov.sg"
        and re.fullmatch(SINGAPORE_CSA_ARTICLE_PATH, location.path)
    ):
        document = html.document_fromstring(page, base_url=url)
        main = document.xpath('//main[@id="main-content"]')
        if len(main) == 1:
            headings = main[0].xpath(".//h1[normalize-space()]")
            bodies = main[0].xpath(
                './/div[contains(concat(" ", normalize-space(@class), " "), " overflow-x-auto ")'
                ' and contains(concat(" ", normalize-space(@class), " "), " break-words ")'
                ' and .//p[normalize-space()]]'
            )
            if len(headings) == 1 and len(bodies) == 1:
                body = bodies[0]
                heading = headings[0]
                if body not in heading.iterancestors():
                    article = html.Element("article")
                    header = heading.getparent().getparent()
                    article.append(heading)
                    for field in header.xpath(
                        './p[contains(concat(" ", normalize-space(@class), " "), " prose-label-sm-medium ")'
                        ' or contains(concat(" ", normalize-space(@class), " "), " prose-title-lg ")]'
                    ):
                        article.append(field)
                    article.append(body)
                    cleaned = Cleaner(style=True, safe_attrs_only=True).clean_html(article)
                    cleaned.make_links_absolute(url, resolve_base_href=False)
                    return html.tostring(cleaned, encoding="unicode")
        banners = document.xpath(
            '//div[p[normalize-space()="Secure websites use HTTPS"]'
            ' and article[contains(normalize-space(), "only on official, secure websites.")]]'
        )
        for banner in banners:
            banner.drop_tree()
        if banners:
            page = html.tostring(document, encoding="unicode")

    if (
        location.scheme == "https"
        and location.netloc == "www.anthropic.com"
        and re.fullmatch(r"/research/working-papers/\d{4}-\d{2}/?", location.path)
    ):
        document = html.document_fromstring(page, base_url=url)
        papers = document.xpath(
            '//main//article[.//section[h2[normalize-space()="Abstract"]]'
            '//p[normalize-space()]]'
        )
        if len(papers) == 1:
            paper = papers[0]
            publication_path = location.path.rstrip("/") + "/"
            pdfs = [
                urlsplit(urljoin(url, link))
                for link in paper.xpath(".//a[@href]/@href")
            ]
            if any(
                link.scheme == "https"
                and link.netloc == location.netloc
                and link.path.startswith(publication_path)
                and link.path.endswith(".pdf")
                for link in pdfs
            ):
                # Readability can select the sidebar and drop the abstract and PDF.
                cleaner = Cleaner(style=True, safe_attrs_only=True)
                cleaned = cleaner.clean_html(paper)
                cleaned.make_links_absolute(url, resolve_base_href=False)
                return html.tostring(cleaned, encoding="unicode")

    article_container, route = {
        "www.group-ib.com": ("blog-post-content", "blog"),
        "sysdig.com": ("wp-block-post-content", "blog"),
        "www.security.com": ("blog-post-page__content", "threat-intelligence"),
        "www.bitsight.com": ("node--type-blog", "blog"),
        "www.bluevoyant.com": ("contentWithSidebar__main", "blog"),
        "www.cybereason.com": ("cr-mln__blog-post--body", "blog"),
        "www.sophos.com": ("blog-content__body", "en-us/blog"),
        "blog.google": ("article-container__content", "threat-analysis-group"),
    }.get(location.netloc, (None, None))
    if (
        location.scheme == "https"
        and article_container
        and re.fullmatch(rf"/{route}/[a-z0-9]+(?:-[a-z0-9]+)*/?", location.path)
    ):
        document = html.document_fromstring(page, base_url=url)
        bodies = document.xpath(
            '//*[local-name()=$article_tag]'
            '[contains(concat(" ", normalize-space(@class), " "), $article_class)]',
            article_tag="article" if location.netloc == "www.bitsight.com" else "div",
            article_class=f" {article_container} ",
        )
        if location.netloc == "www.bitsight.com":
            # The Drupal teaser cards share the content type but only the full node owns the article.
            bodies = [body for body in bodies if "node--view-mode-full" in body.classes]
        if location.netloc == "www.sophos.com":
            bodies = [body for body in bodies if body.xpath("ancestor::main")]
        if location.netloc == "blog.google":
            bodies = [body for body in bodies if body.xpath("ancestor::article[ancestor::main]")]
        if location.netloc == "www.bluevoyant.com":
            bodies = [
                body for body in bodies
                if body.xpath("ancestor::main") and body.xpath(
                    './/div[contains(concat(" ", normalize-space(@class), " "), " rte ")]//p[normalize-space()]'
                )
            ]
        if len(bodies) == 1:
            body = bodies[0]
            if location.netloc == "www.bluevoyant.com":
                # The publisher stores its syntax-highlighted examples in editor textareas.
                for editor in body.xpath(
                    './/div[contains(concat(" ", normalize-space(@class), " "), " -codeSyntaxHighlighted ")]'
                    '/div/textarea[starts-with(@id, "myCodeEditor-")]'
                ):
                    code_block = html.Element("pre")
                    code = html.Element("code")
                    code.text = editor.text_content()
                    code_block.append(code)
                    code_block.tail = editor.tail
                    editor.getparent().replace(editor, code_block)
            if location.netloc == "www.security.com":
                for chrome in body.xpath(
                    './header[contains(concat(" ", normalize-space(@class), " "), " blog-post-page__header ")]'
                    ' | ./aside[contains(concat(" ", normalize-space(@class), " "), " about-author ")]'
                    ' | ./div[contains(concat(" ", normalize-space(@class), " "), " blog-post-page__recommended ")]'
                ):
                    chrome.drop_tree()
            if body.xpath(".//p[normalize-space()]"):
                # Preserve the publisher's article when generic extraction selects another page block.
                cleaned = Cleaner(style=True, safe_attrs_only=True).clean_html(body)
                cleaned.make_links_absolute(url, resolve_base_href=False)
                return html.tostring(cleaned, encoding="unicode")

    if (
        location.scheme == "https"
        and location.netloc == "www.bleepingcomputer.com"
        and re.fullmatch(r"/news/(?:security|microsoft)/[a-z0-9]+(?:-[a-z0-9]+)+/?", location.path)
    ):
        document = html.document_fromstring(page, base_url=url)
        bodies = document.xpath(
            '//article//div[contains(concat(" ", normalize-space(@class), " "), " articleBody ")]'
        )
        if len(bodies) == 1:
            ads = bodies[0].xpath(
                './/div[contains(concat(" ", normalize-space(@class), " "), " fl_ad ")]'
            )
            for callout in bodies[0].xpath(
                './/div[contains(concat(" ", normalize-space(@class), " "), " article-callout ")]'
            ):
                links = callout.xpath(
                    './div[contains(concat(" ", normalize-space(@class), " "), " article-body ")]'
                    '/a[contains(concat(" ", normalize-space(@class), " "), " article-link ")]/@href'
                )
                if len(links) != 1:
                    continue
                try:
                    campaign = parse_qs(urlsplit(links[0]).query)
                except ValueError:
                    continue
                if (
                    campaign.get("utm_source") == ["BleepingComputer"]
                    and campaign.get("utm_medium") == ["paid_media"]
                ):
                    ads.append(callout)
            for ad in ads:
                ad.drop_tree()
            body = bodies[0]
            if (
                location.path.startswith("/news/microsoft/")
                and body.xpath(".//table[.//td]")
                and body.xpath(".//p[normalize-space() and not(ancestor::table)]")
            ):
                # Microsoft patch roundups use data tables that Readability can flatten.
                cleaned = Cleaner(style=True, safe_attrs_only=True).clean_html(body)
                cleaned.make_links_absolute(url, resolve_base_href=False)
                return html.tostring(cleaned, encoding="unicode")
            if ads and location.path.startswith("/news/security/"):
                page = html.tostring(document, encoding="unicode")

    if (
        location.scheme == "https"
        and location.netloc == "www.esentire.com"
        and re.fullmatch(r"/blog/[a-z0-9]+(?:-[a-z0-9]+)+/?", location.path)
    ):
        document = html.document_fromstring(page, base_url=url)
        sections = document.xpath(
            '//div[contains(concat(" ", normalize-space(@class), " "), " BlogBodyV2__ContentLeft ")]'
        )
        if len(sections) == 1:
            boilerplate = sections[0].xpath(
                './/div[contains(concat(" ", normalize-space(@class), " "), " BlogBodyV2__GetStarted ")'
                ' or contains(concat(" ", normalize-space(@class), " "), " BlogAuthorV2 ")]'
            )
            for section in boilerplate:
                section.drop_tree()
            if boilerplate:
                page = html.tostring(document, encoding="unicode")

    cisa_advisory = (
        location.scheme == "https"
        and location.netloc == "www.cisa.gov"
        and re.fullmatch(
            r"/news-events/(?:ics-advisories/icsa|ics-medical-advisories/icsma)"
            r"-[0-9]{2}-[0-9]{3}-[0-9]{2}/?",
            location.path,
        )
    )
    if cisa_advisory and "c-expandable-textbox__body2" in page:
        document = html.document_fromstring(page, base_url=url)
        if remove_repeated_cisa_advisory_sections(document):
            page = html.tostring(document, encoding="unicode")

    summary = ReadabilityDocument(page, url=url).summary()
    trinity_signup_id = "punch-lazy-form-post-subscribe-form-msg"
    if (
        location.scheme == "https"
        and location.netloc == "www.trinitycyber.com"
        and re.fullmatch(r"/blog/[a-z0-9]+(?:-[a-z0-9]+)+/?", location.path)
        and trinity_signup_id in summary
    ):
        # Readability drops the inline style but keeps the hidden confirmation.
        document = html.document_fromstring(page, base_url=url)
        source_confirmations = document.xpath(
            '//*[@id="hs_cos_wrapper_post_body"]//div[@id=$signup_id]',
            signup_id=trinity_signup_id,
        )
        if len(source_confirmations) == 1:
            source = source_confirmations[0]
            style = re.sub(r"\s+", "", source.get("style", "")).lower().rstrip(";")
            captured_body = html.fragment_fromstring(summary)
            captured = captured_body.xpath(".//div[@id=$signup_id]", signup_id=trinity_signup_id)
            if (
                style == "display:none"
                and len(captured) == 1
                and captured[0].text_content().split() == source.text_content().split()
            ):
                markup = html.tostring(captured[0], encoding="unicode", with_tail=False)
                if summary.count(markup) == 1:
                    summary = summary.replace(markup, "", 1)
    summary_node = html.fragment_fromstring(summary, create_parent=True)
    summary_text = summary_node.text_content()
    summary_words = len(summary_text.split())
    if (
        location.scheme == "https"
        and location.netloc == "abnormal.ai"
        and re.fullmatch(r"/blog/[a-z0-9]+(?:-[a-z0-9]+)+/?", location.path)
    ):
        document = html.document_fromstring(page, base_url=url)
        articles = document.xpath('//main[@id="main-content"]//article')
        if len(articles) == 1:
            article = articles[0]
            paragraphs = {" ".join(p.text_content().split()) for p in article.xpath(".//p")}
            summary_paragraphs = {
                " ".join(p.text_content().split()) for p in summary_node.xpath(".//p")
            }
            card_paragraphs = {
                " ".join(p.text_content().split())
                for p in article.xpath('./section//div[@data-key-insight="true" and @role="button"]//p')
            }
            matched_body = {
                text for text in paragraphs & summary_paragraphs - card_paragraphs
                if len(text.split()) >= 8
            }
            missing_cards = card_paragraphs - summary_paragraphs
            if len(matched_body) >= 3 and any(len(text.split()) >= 8 for text in missing_cards):
                cleaned = Cleaner(style=True, safe_attrs_only=True).clean_html(article)
                cleaned.make_links_absolute(url, resolve_base_href=False)
                return html.tostring(cleaned, encoding="unicode")

    if (
        location.scheme == "https"
        and location.netloc == "www.netcraft.com"
        and re.fullmatch(r"/blog/[a-z0-9]+(?:-[a-z0-9]+)+/?", location.path)
    ):
        document = html.document_fromstring(page, base_url=url)
        bodies = document.xpath(
            '//main//section[@data-framer-name="Content"]'
            '/div[@data-framer-name="Container"]/div[@data-framer-name="Content"]'
            '/div[@data-framer-component-type="RichTextContainer"]'
        )
        faq = None
        if len(bodies) == 2 and bodies[0].getparent() is bodies[1].getparent():
            headings = bodies[1].xpath("./h2 | ./h3")
            if headings and " ".join(headings[0].text_content().split()).casefold() == "faqs":
                faq = bodies[1]
        if len(bodies) == 1 or faq is not None:
            article = bodies[0]
            use_article = summary_words == 0
            if not use_article:
                linked_headings = {
                    " ".join(heading.text_content().split())
                    for heading in article.xpath('.//*[self::h2 or self::h3 or self::h4][@id]')
                    if any(link.get("href") == "#" + heading.get("id") for link in heading.xpath("./a"))
                }
                normalized_summary = " ".join(summary_text.split())
                if any(heading and heading not in normalized_summary for heading in linked_headings):
                    article_paragraphs = {
                        " ".join(p.text_content().split()) for p in article.xpath(".//p")
                        if len(p.text_content().split()) >= 8
                    }
                    summary_paragraphs = {
                        " ".join(p.text_content().split()) for p in summary_node.xpath(".//p")
                    }
                    matched = len(article_paragraphs & summary_paragraphs)
                    use_article = matched >= 3 and matched * 4 >= len(article_paragraphs) * 3
            if use_article:
                if faq is not None:
                    article.append(faq)
                cleaned = Cleaner(style=True, safe_attrs_only=True).clean_html(article)
                if len(cleaned.text_content().split()) >= 60 and len(cleaned.xpath(".//p")) >= 2:
                    cleaned.make_links_absolute(url, resolve_base_href=False)
                    return html.tostring(cleaned, encoding="unicode")

    if (
        location.scheme == "https"
        and location.netloc == "www.ciodive.com"
        and re.fullmatch(r"/news/[a-z0-9-]+/[0-9]+/?", location.path)
        and summary_words >= 60
    ):
        document = html.document_fromstring(page, base_url=url)
        decks = document.xpath(
            '//article[contains(concat(" ", normalize-space(@class), " "), " brief ")]'
            '//div[contains(concat(" ", normalize-space(@class), " "), " article-title-wrapper ")]/p'
        )
        if len(decks) == 1:
            deck = " ".join(decks[0].text_content().split())
            capture_text = " ".join(summary_text.split())
            if deck and deck not in capture_text:
                paragraph = html.Element("p")
                paragraph.text = deck
                return html.tostring(paragraph, encoding="unicode") + summary
    if (
        location.scheme == "https"
        and location.netloc == "www.f5.com"
        and re.fullmatch(
            r"/labs/articles/(?:(?:threat-intelligence|cisotociso)/)?[a-z0-9]+(?:-+[a-z0-9]+)+/?",
            location.path,
        )
    ):
        document = html.document_fromstring(page, base_url=url)
        bodies = document.xpath(
            '//main//article//div[@id="custom-portable-text-rich-text" and '
            'contains(concat(" ", normalize-space(@class), " "), " article-portable-text ")]'
        )
        if len(bodies) == 1:
            article = bodies[0]
            actions = article.xpath("../aside[@id='article-actions-section'][.//li]")
            if len(actions) != 1:
                actions = []
            missing_table = article.xpath(".//table//td") and not summary_node.xpath(".//table//td")
            missing_items = list_item_text_counts(article) - list_item_text_counts(summary_node)
            if actions:
                missing_items |= list_item_text_counts(actions[0]) - list_item_text_counts(summary_node)
            missing_list_content = any(len(item.split()) >= 12 for item in missing_items)
            if missing_table or missing_list_content:
                article_paragraphs = set()
                for paragraph in article.xpath(".//p"):
                    fragments = paragraph.xpath(
                        './/text()[not(ancestor::a[starts-with(@href, "#article-footnote_")])]'
                    )
                    text = " ".join("".join(fragments).split())
                    if len(text.split()) >= 12:
                        article_paragraphs.add(text)
                summary_paragraphs = {
                    " ".join(p.text_content().split()) for p in summary_node.xpath(".//p")
                }
                matched = len(article_paragraphs & summary_paragraphs)
                if matched >= 3 and matched * 4 >= len(article_paragraphs) * 3:
                    if actions:
                        merged = html.Element("article")
                        merged.append(article)
                        merged.append(actions[0])
                        article = merged
                    cleaned = Cleaner(style=True, safe_attrs_only=True).clean_html(article)
                    cleaned.make_links_absolute(url, resolve_base_href=False)
                    return html.tostring(cleaned, encoding="unicode")

    if (
        summary_words <= 60
        and location.scheme == "https"
        and location.netloc == "threatpost.com"
        and re.fullmatch(r"/[a-z0-9]+(?:-[a-z0-9]+)+/[0-9]{6}/?", location.path)
    ):
        document = html.document_fromstring(page, base_url=url)
        bodies = document.xpath(
            '//article[contains(concat(" ", normalize-space(@class), " "), " c-article ")]'
            '//div[contains(concat(" ", normalize-space(@class), " "), " c-article__content ")'
            ' and contains(concat(" ", normalize-space(@class), " "), " js-reading-content ")]'
        )
        if len(bodies) == 1:
            cleaned = Cleaner(style=True, safe_attrs_only=True).clean_html(bodies[0])
            if len(cleaned.text_content().split()) >= 150 and sum(
                len(paragraph.text_content().split()) >= 12 for paragraph in cleaned.xpath(".//p")
            ) >= 3:
                cleaned.make_links_absolute(url, resolve_base_href=False)
                return html.tostring(cleaned, encoding="unicode")

    if (
        location.scheme == "https"
        and location.netloc == "labs.cosmicbytez.ca"
        and location.path.startswith(("/news/", "/security/"))
    ):
        document = html.document_fromstring(page, base_url=url)
        articles = document.xpath(
            '//article[contains(concat(" ", normalize-space(@class), " "), " prose ")]'
        )
        if len(articles) == 1:
            article = articles[0]
            missing_table = article.xpath(".//table[.//td]") and not summary_node.xpath(".//table[.//td]")
            missing_items = list_item_text_counts(article) - list_item_text_counts(summary_node)
            if missing_table or missing_items:
                cleaned = Cleaner(style=True, safe_attrs_only=True).clean_html(article)
                cleaned.make_links_absolute(url, resolve_base_href=False)
                return html.tostring(cleaned, encoding="unicode")

    if cisa_advisory:
        document = html.document_fromstring(page, base_url=url)
        bodies = document.xpath(
            '//main//*[contains(concat(" ", normalize-space(@class), " "), " l-full__main ")]'
        )
        if len(bodies) == 1:
            cleaned = Cleaner(style=True, safe_attrs_only=True).clean_html(bodies[0])
            if len(cleaned.xpath(".//table//td")) > len(summary_node.xpath(".//table//td")):
                cleaned.make_links_absolute(url, resolve_base_href=False)
                return html.tostring(cleaned, encoding="unicode")

    if (
        location.scheme == "https"
        and location.netloc == "brandefense.io"
        and re.fullmatch(r"/security-news/[a-z0-9]+(?:-[a-z0-9]+)+/?", location.path)
    ):
        document = html.document_fromstring(page, base_url=url)
        bodies = document.xpath(
            '//main[contains(concat(" ", normalize-space(@class), " "), " bd-blogkit ")]'
            '//article/*[contains(concat(" ", normalize-space(@class), " "), " kb-native-body ")]'
        )
        if len(bodies) == 1:
            cleaned = Cleaner(style=True, safe_attrs_only=True).clean_html(bodies[0])
            body_words = len(" ".join(cleaned.xpath(".//text()")).split())
            summary_body_words = len(" ".join(summary_node.xpath(".//text()")).split())
            if body_words >= max(summary_body_words + 100, summary_body_words * 1.15):
                def substantial_paragraphs(element):
                    paragraphs = (
                        re.findall(r"\w+", paragraph.text_content().casefold())
                        for paragraph in element.xpath(".//p")
                    )
                    return {" ".join(words) for words in paragraphs if len(words) >= 12}

                summary_paragraphs = substantial_paragraphs(summary_node)
                if len(summary_paragraphs) >= 3 and summary_paragraphs < substantial_paragraphs(cleaned):
                    cleaned.make_links_absolute(url, resolve_base_href=False)
                    return html.tostring(cleaned, encoding="unicode")

    article_structure_layouts = {
        "cyberpress.org": (
            r"/[a-z0-9]+(?:-[a-z0-9]+)+/?",
            '//*[contains(concat(" ", normalize-space(@class), " "), " td-post-content ")]',
        ),
        "www.chainguard.dev": (
            r"/unchained/[a-z0-9]+(?:-[a-z0-9]+)+/?",
            '//div[contains(concat(" ", normalize-space(@class), " "), " richtext ")]',
        ),
    }
    structure_layout = article_structure_layouts.get(location.netloc)
    if location.scheme == "https" and structure_layout and re.fullmatch(structure_layout[0], location.path):
        document = html.document_fromstring(page, base_url=url)
        bodies = document.xpath(structure_layout[1])
        if len(bodies) == 1:
            cleaned = Cleaner(style=True, safe_attrs_only=True).clean_html(bodies[0])
            paragraphs = {
                " ".join(paragraph.text_content().split())
                for paragraph in summary_node.xpath(".//p")
                if len(paragraph.text_content().split()) >= 12
            }
            article_paragraphs = {
                " ".join(paragraph.text_content().split()) for paragraph in cleaned.xpath(".//p")
            }
            structure = ".//h2|.//h3|.//h4|.//h5|.//h6|.//figcaption"
            if location.netloc == "www.chainguard.dev":
                structure += "|.//li[a or p/a]"
            article_blocks = Counter(" ".join(node.text_content().split()) for node in cleaned.xpath(structure))
            summary_blocks = Counter(" ".join(node.text_content().split()) for node in summary_node.xpath(structure))
            if len(paragraphs) >= 3 and paragraphs <= article_paragraphs:
                missing_blocks = article_blocks - summary_blocks
                missing_images = False
                if location.netloc == "www.chainguard.dev":
                    article_images = Counter(urljoin(url, src) for src in cleaned.xpath(".//img/@src") if src.strip())
                    summary_images = Counter(urljoin(url, src) for src in summary_node.xpath(".//img/@src") if src.strip())
                    missing_images = bool(article_images - summary_images) and not (summary_images - article_images)
                if missing_blocks or missing_images:
                    cleaned.make_links_absolute(url, resolve_base_href=False)
                    return html.tostring(cleaned, encoding="unicode")

    if (
        location.scheme == "https"
        and location.netloc == "www.cisa.gov"
        and re.fullmatch(
            r"/news-events/alerts/[0-9]{4}/[0-9]{2}/[0-9]{2}/[a-z0-9]+(?:-[a-z0-9]+)+/?",
            location.path,
        )
    ):
        document = html.document_fromstring(page, base_url=url)
        sections = document.xpath(
            '//main//*[contains(concat(" ", normalize-space(@class), " "), " l-full__main ")]'
        )
        if len(sections) == 1:
            cleaned = Cleaner(style=True, safe_attrs_only=True).clean_html(sections[0])
            bodies = cleaned.xpath(
                './/*[contains(concat(" ", normalize-space(@class), " "), " c-field--name-body ")]'
            )

            def significant_paragraphs(node):
                return {
                    text for paragraph in node.xpath(".//p")
                    if len((text := " ".join(paragraph.text_content().split())).split()) >= 12
                }

            if len(bodies) == 1:
                summary_paragraphs = significant_paragraphs(summary_node)
                selected_dhs_logo = summary_words <= 15 and bool(summary_node.xpath(
                    './/*[contains(concat(" ", normalize-space(@class), " "), " c-dhs-logo__content ")]'
                ))
                summary_belongs_to_section = (
                    len(summary_paragraphs) >= 3
                    and summary_paragraphs <= significant_paragraphs(cleaned)
                )
                omitted_body = significant_paragraphs(bodies[0]) - summary_paragraphs
                if omitted_body and (not summary_words or selected_dhs_logo or summary_belongs_to_section):
                    cleaned.make_links_absolute(url, resolve_base_href=False)
                    return html.tostring(cleaned, encoding="unicode")

    article_list_layouts = {
        "www.zdnet.com": (
            r"/article/[a-z0-9]+(?:-[a-z0-9]+)+/?",
            '//article//*[contains(concat(" ", normalize-space(@class), " "), " entry-content ")]',
        ),
        "snyk.io": (
            r"/blog/[a-z0-9]+(?:-[a-z0-9]+)+/?",
            '//*[contains(concat(" ", normalize-space(@class), " "), " txt-rich-long ")]'
            '[starts-with(@id, "rich-text-article-")]',
        ),
        "www.cisa.gov": (
            r"/resources-tools/resources/[a-z0-9]+(?:-[a-z0-9]+)+/?",
            '//main//*[contains(concat(" ", normalize-space(@class), " "), " l-full__main ")]',
        ),
        "cyble.com": (
            r"/blog/[a-z0-9]+(?:-[a-z0-9]+)+/?",
            '//article[contains(concat(" ", normalize-space(@class), " "), " cbp-article ")]',
        ),
        "securityboulevard.com": (
            r"/[0-9]{4}/[0-9]{2}/[a-z0-9]+(?:-[a-z0-9]+)+/?",
            '//article//*[contains(concat(" ", normalize-space(@class), " "), " article-body ")]',
        ),
        "threatlabs.netskope.com": (
            r"/blog/[0-9]{4}/(?:0[1-9]|1[0-2])/[a-z0-9]+(?:-[a-z0-9]+)+/?",
            '//main//article[contains(concat(" ", normalize-space(@class), " "), " max-w-4xl ")]',
        ),
    }
    layout = article_list_layouts.get(location.netloc)
    if location.scheme == "https" and layout and re.fullmatch(layout[0], location.path):
        document = html.document_fromstring(page, base_url=url)
        bodies = document.xpath(layout[1])
        if len(bodies) == 1:
            cleaned = Cleaner(style=True, safe_attrs_only=True).clean_html(bodies[0])
            if location.netloc in {"cyble.com", "securityboulevard.com", "threatlabs.netskope.com"}:
                article_cells = cleaned.xpath(".//table//td")
                summary_cells = summary_node.xpath(".//table//td")
                outside_tables = ".//text()[not(ancestor::table)]"
                if (
                    len(article_cells) > len(summary_cells)
                    and " ".join(" ".join(cleaned.xpath(outside_tables)).split())
                    == " ".join(" ".join(summary_node.xpath(outside_tables)).split())
                ):
                    cleaned.make_links_absolute(url, resolve_base_href=False)
                    return html.tostring(cleaned, encoding="unicode")

            # Cyble also uses short, unlinked lists inside its article body.
            list_item = "li" if location.netloc == "cyble.com" else "li[.//a[@href]]"
            item_xpath = f".//{list_item}"
            article_items = {" ".join(item.text_content().split()) for item in cleaned.xpath(item_xpath)}
            summary_items = {" ".join(item.text_content().split()) for item in summary_node.xpath(item_xpath)}
            missing_list_content = summary_items < article_items
            body_text_xpath = f".//text()[not(ancestor::{list_item})]"
            summary_text_nodes = summary_node.xpath(body_text_xpath)
            if location.netloc == "cyble.com":
                # Readability can retain an embedded consent prompt outside the article.
                summary_text_nodes = summary_node.xpath(
                    body_text_xpath + "[not(ancestor::p[normalize-space(.) = $prompt])]",
                    prompt="Click here to accept Advertising cookies and load this content",
                )
                if not missing_list_content:
                    # Readability can merge adjacent list items while retaining their words.
                    list_text = ".//text()[ancestor::li]"
                    body_words = " ".join(cleaned.xpath(list_text)).split()
                    captured_words = " ".join(summary_node.xpath(list_text)).split()
                    body_stream = iter(body_words)
                    refs = ".//a/@href | .//img/@src"
                    missing_list_content = (
                        0 < len(captured_words) < len(body_words)
                        and all(word in body_stream for word in captured_words)
                        and {urljoin(url, ref) for ref in summary_node.xpath(refs)}
                        <= {urljoin(url, ref) for ref in cleaned.xpath(refs)}
                    )
            if (
                location.netloc not in {"www.zdnet.com", "threatlabs.netskope.com"}
                and missing_list_content
                and " ".join(" ".join(cleaned.xpath(body_text_xpath)).split())
                == " ".join(" ".join(summary_text_nodes).split())
            ):
                cleaned.make_links_absolute(url, resolve_base_href=False)
                return html.tostring(cleaned, encoding="unicode")

            if location.netloc == "www.zdnet.com":
                # Readability can leave a toggle label after removing its button.
                controls = {
                    "zd-best-list-precap__expand-toggle",
                    "zd-best-list-precap__expand-toggle-text",
                    "zd-best-list-precap__show-more",
                }
                for node in summary_node.xpath(".//button[@class] | .//span[@class]"):
                    if controls.intersection(node.classes):
                        node.drop_tree()
                for document in (summary_node, cleaned):
                    for node in document.xpath(".//noscript | .//nav | .//footer"):
                        node.drop_tree()

            if location.netloc in {"snyk.io", "www.zdnet.com"} or (
                location.netloc == "securityboulevard.com"
                and list_item_text_counts(cleaned) > list_item_text_counts(summary_node)
            ):
                article_words = " ".join(cleaned.xpath(".//text()")).split()
                captured_words = " ".join(summary_node.xpath(".//text()")).split()
                article_stream = iter(article_words)
                # Require the fuller publisher body to preserve captured words in order.
                if (
                    0 < len(captured_words) < len(article_words)
                    and all(word in article_stream for word in captured_words)
                    and {
                        urljoin(url, value) for value in summary_node.xpath(".//a/@href | .//img/@src")
                    } <= {
                        urljoin(url, value) for value in cleaned.xpath(".//a/@href | .//img/@src")
                    }
                ):
                    cleaned.make_links_absolute(url, resolve_base_href=False)
                    return html.tostring(cleaned, encoding="unicode")

    if (
        location.scheme == "https"
        and location.netloc == "securityaffairs.com"
        and location.path.endswith(".html")
        and not summary_node.xpath(".//a[@href]")
    ):
        document = html.document_fromstring(page, base_url=url)
        articles = document.xpath(
            '//*[contains(concat(" ", normalize-space(@class), " "), " article-details-block ")]'
        )
        if len(articles) == 1 and len(articles[0].xpath(".//p[.//a[@href]]")) >= 4:
            cleaned = Cleaner(style=True, safe_attrs_only=True).clean_html(articles[0])
            if len(cleaned.text_content().split()) >= max(120, summary_words * 2):
                cleaned.make_links_absolute(url, resolve_base_href=False)
                return html.tostring(cleaned, encoding="unicode")

    if summary_words < 60:
        if (
            location.scheme == "https"
            and location.netloc == "www.humansecurity.com"
            and re.fullmatch(r"/learn/blog/[a-z0-9]+(?:-[a-z0-9]+)+/?", location.path)
        ):
            document = html.document_fromstring(page, base_url=url)
            articles = document.xpath(
                '//main//article[contains(concat(" ", normalize-space(@class), " "),'
                ' " content ")]'
            )
            if len(articles) == 1:
                cleaned = Cleaner(style=True, safe_attrs_only=True).clean_html(articles[0])
                if len(cleaned.text_content().split()) >= max(150, summary_words * 3):
                    cleaned.make_links_absolute(url, resolve_base_href=False)
                    return html.tostring(cleaned, encoding="unicode")

        if (
            location.scheme == "https"
            and location.netloc == "www.netscout.com"
            and re.fullmatch(r"/blog/asert/[a-z0-9]+(?:-[a-z0-9]+)+/?", location.path)
        ):
            document = html.document_fromstring(page, base_url=url)
            articles = document.xpath(
                '//main//article[contains(concat(" ", normalize-space(@class), " "),'
                ' " node--type-blog ")]'
            )
            if len(articles) == 1:
                cleaned = Cleaner(style=True, safe_attrs_only=True).clean_html(articles[0])
                if len(cleaned.text_content().split()) >= max(60, summary_words * 3):
                    cleaned.make_links_absolute(url, resolve_base_href=False)
                    return html.tostring(cleaned, encoding="unicode")

        if (
            location.scheme == "https"
            and location.netloc == "www.csa.gov.sg"
            and re.fullmatch(
                r"/alerts-and-advisories/(?:alerts/al|advisories/ad)-\d{4}-\d+/?",
                location.path,
            )
        ):
            document = html.document_fromstring(page, base_url=url)
            mains = document.xpath('//main[@id="main-content"]')
            if len(mains) == 1:
                cleaned = Cleaner(style=True, safe_attrs_only=True).clean_html(mains[0])
                if len(cleaned.text_content().split()) >= max(60, summary_words * 3):
                    cleaned.make_links_absolute(url, resolve_base_href=False)
                    return html.tostring(cleaned, encoding="unicode")

        if (
            location.scheme == "https"
            and location.netloc == "www.ncsc.gov.uk"
            and location.path.startswith(("/news/", "/blog-post/"))
        ):
            document = html.document_fromstring(page, base_url=url)
            columns = document.xpath(
                '//*[@id="block-ennerdale-mainpagecontent"]'
                '//*[contains(concat(" ", normalize-space(@class), " "), " c-layout-main ")]'
            )
            if len(columns) == 1:
                column = columns[0]
                # The headings of inline article accordions live inside buttons.
                for heading_button in column.xpath(".//button[.//h3]"):
                    heading_button.drop_tag()
                cleaned = Cleaner(style=True, safe_attrs_only=True).clean_html(column)
                if len(cleaned.text_content().split()) >= max(60, summary_words * 3):
                    cleaned.make_links_absolute(url, resolve_base_href=False)
                    return html.tostring(cleaned, encoding="unicode")

    if (
        location.scheme == "https"
        and location.netloc == "cyberpress.org"
        and re.fullmatch(r"/[a-z0-9]+(?:-[a-z0-9]+)+/?", location.path)
    ):
        document = html.document_fromstring(page, base_url=url)
        bodies = document.xpath(
            '//*[contains(concat(" ", normalize-space(@class), " "), " td-post-content ")]'
        )
        if len(bodies) == 1:
            cleaned = Cleaner(style=True, safe_attrs_only=True).clean_html(bodies[0])
            summary_headings = {
                " ".join(heading.text_content().split()) for heading in summary_node.xpath(".//h2")
            }
            article_headings = {
                " ".join(heading.text_content().split()) for heading in cleaned.xpath(".//h2")
            }
            # Recover missing subheadings only when both captures contain the same body text.
            body_text_xpath = ".//text()[not(ancestor::h2)]"
            if (
                summary_headings < article_headings
                and " ".join(" ".join(cleaned.xpath(body_text_xpath)).split())
                == " ".join(" ".join(summary_node.xpath(body_text_xpath)).split())
            ):
                cleaned.make_links_absolute(url, resolve_base_href=False)
                return html.tostring(cleaned, encoding="unicode")

    if (
        not summary_words
        and location.scheme == "https"
        and location.netloc == "risky.biz"
        and re.fullmatch(r"/[A-Z]+[0-9]+/?", location.path)
    ):
        document = html.document_fromstring(page, base_url=url)
        episodes = document.xpath(
            '//main//div[contains(concat(" ", normalize-space(@class), " "), " post-content ")]'
            '[./h2[contains(concat(" ", normalize-space(@class), " "), " post-title ")]]'
            '[./div[contains(concat(" ", normalize-space(@class), " "), " custom-audio-player ")]'
            '//audio[@src or source[@src]]]'
        )
        if len(episodes) == 1:
            episode = episodes[0]
            introduction = episode.xpath(
                './p[not(@class)] | ./ul[not(@class)] | ./ol[not(@class)]'
            )
            if any(len(node.text_content().split()) >= 10 for node in introduction):
                notes = html.Element("section")
                blocks = episode.xpath(
                    './h2[contains(concat(" ", normalize-space(@class), " "), " post-title ")]'
                    ' | ./p[not(@class)] | ./ul[not(@class)] | ./ol[not(@class)]'
                    ' | ./article/*[self::h3 or self::p or self::ul or self::ol]'
                )
                notes.extend(blocks)
                cleaned = Cleaner(style=True, safe_attrs_only=True).clean_html(notes)
                cleaned.make_links_absolute(url, resolve_base_href=False)
                return html.tostring(cleaned, encoding="unicode")

    if not summary_words and location.scheme == "https" and location.netloc == "cert.pl":
        advisory = re.fullmatch(r"/(?:en/)?posts/[0-9]{4}/[0-9]{2}/(CVE-[0-9]{4}-[0-9]{4,})/?", location.path)
        if advisory:
            document = html.document_fromstring(page, base_url=url)
            bodies = document.xpath(
                '//*[contains(concat(" ", normalize-space(@class), " "), " entry ")]'
                '[./div[contains(concat(" ", normalize-space(@class), " "), " cve-metadata ")]/table]'
            )
            if len(bodies) == 1:
                cleaned = Cleaner(style=True, safe_attrs_only=True).clean_html(bodies[0])
                metadata = " ".join(cleaned.xpath(
                    './div[contains(concat(" ", normalize-space(@class), " "), " cve-metadata ")]/table//text()'
                ))
                identifiers = re.findall(r"\bCVE-[0-9]{4}-[0-9]{4,}\b", metadata, re.IGNORECASE)
                if advisory[1] in {value.upper() for value in identifiers} and cleaned.xpath(".//p[normalize-space()]"):
                    cleaned.make_links_absolute(url, resolve_base_href=False)
                    return html.tostring(cleaned, encoding="unicode")

    if (
        not summary_words
        and location.scheme == "https"
        and location.netloc == "norforge.com"
        and re.fullmatch(r"/blog/[a-z0-9]+(?:-[a-z0-9]+)*/?", location.path)
    ):
        document = html.document_fromstring(page, base_url=url)
        canonical = document.xpath('/html/head/link[@rel="canonical"]/@href')
        titles = document.xpath('//main//h1[normalize-space()]')
        posts = document.xpath(
            '//main//article[contains(concat(" ", normalize-space(@class), " "), " nf-post ")]'
        )
        if canonical == [url.rstrip("/")] and len(titles) == len(posts) == 1:
            sections = posts[0].xpath(
                './section[contains(concat(" ", normalize-space(@class), " "), " nf-post-section ")]'
            )
            capture = html.Element("article")
            capture.append(titles[0])
            capture.extend(sections)
            cleaned = Cleaner(style=True, safe_attrs_only=True).clean_html(capture)
            if len(cleaned.text_content().split()) >= 100 and cleaned.xpath(".//p[normalize-space()]"):
                cleaned.make_links_absolute(url, resolve_base_href=False)
                return html.tostring(cleaned, encoding="unicode")

    if (
        not summary_words
        and location.scheme == "https"
        and location.netloc == "blog.railway.com"
        and not location.query
        and re.fullmatch(r"/p/[a-z0-9]+(?:-[a-z0-9]+)*/?", location.path)
    ):
        document = html.document_fromstring(page, base_url=url)
        canonical = document.xpath('/html/head/link[@rel="canonical"]/@href')
        articles = document.xpath("//article[not(ancestor::article)]")
        if canonical == [url.rstrip("/")] and len(articles) == 1:
            titles = articles[0].xpath("./header/h1[normalize-space()]")
            sections = articles[0].xpath("./section[.//p[normalize-space()]]")
            if len(titles) == len(sections) == 1 and len(sections[0].text_content().split()) >= 100:
                capture = html.Element("article")
                capture.append(titles[0])
                capture.append(sections[0])
                cleaned = Cleaner(style=True, safe_attrs_only=True).clean_html(capture)
                cleaned.make_links_absolute(url, resolve_base_href=False)
                return html.tostring(cleaned, encoding="unicode")

    if (
        not summary_words
        and location.scheme == "https"
        and location.netloc == "taosecurity.blogspot.com"
        and re.fullmatch(r"/[0-9]{4}/[0-9]{2}/[a-z0-9-]+\.html", location.path)
    ):
        document = html.document_fromstring(page, base_url=url)
        canonical = document.xpath('/html/head/link[@rel="canonical"]/@href')
        bodies = document.xpath(
            '//div[contains(concat(" ", normalize-space(@class), " "), " post-body ")]'
            '[contains(concat(" ", normalize-space(@class), " "), " entry-content ")]'
        )
        if canonical == [url] and len(bodies) == 1:
            cleaned = Cleaner(style=True, safe_attrs_only=True).clean_html(bodies[0])
            if cleaned.text_content().strip():
                cleaned.make_links_absolute(url, resolve_base_href=False)
                return html.tostring(cleaned, encoding="unicode")

    amberwolf_footer_only = (
        location.scheme == "https"
        and location.netloc == "blog.amberwolf.com"
        and re.fullmatch(r"/blog/[0-9]{4}/[a-z]+/[a-z0-9-]+/?", location.path)
        and re.fullmatch(
            r"Copyright AmberWolf [0-9]{4}(?:-[0-9]{4})?",
            " ".join(summary_text.split()),
        )
    )
    if (not summary_words or amberwolf_footer_only) and not summary_node.xpath(
        ".//img[@src or @srcset] | .//video[@src] | .//audio[@src]"
        " | .//source[@src or @srcset] | .//iframe[@src] | .//object[@data] | .//svg[*]"
    ):
        raise history4feedException("Article extraction produced an empty body")

    signup_cues = ("subscribe", "sign up", "stay in the loop", "newsletter", "delivered to your inbox")
    if summary_words >= 60 or not any(cue in summary_text.casefold() for cue in signup_cues):
        return summary

    # A short result can be a signup or other site furniture. Look for an
    # unambiguous article with substantial body text before replacing it.
    # Lists and tables can contain most of the text in a roundup.
    document = html.document_fromstring(page, base_url=url)
    articles = []
    for article in document.xpath("//article[not(ancestor::article)]"):
        blocks = article.xpath(".//*[self::p or self::li or self::td or self::th]")
        body = set(blocks)
        words = sum(
            len(block.text_content().split())
            for block in blocks
            if body.isdisjoint(block.iterancestors())
        )
        articles.append((words, article))

    articles.sort(key=lambda item: item[0], reverse=True)
    if not articles:
        return summary
    article_words, article = articles[0]
    runner_up_words = articles[1][0] if len(articles) > 1 else 0
    if article_words < max(60, summary_words * 3, runner_up_words * 2):
        return summary

    article_html = html.tostring(article, encoding="unicode")
    candidate = ReadabilityDocument(article_html, url=url).summary()
    candidate_node = html.fragment_fromstring(candidate, create_parent=True)
    candidate_words = len(candidate_node.text_content().split())
    if article.xpath(".//table[.//td]") and not candidate_node.xpath(".//table[.//td]"):
        # Readability can drop data tables even inside the selected article.
        cleaned = Cleaner(style=True, safe_attrs_only=True).clean_html(article)
        cleaned.make_links_absolute(url, resolve_base_href=False)
        return html.tostring(cleaned, encoding="unicode")
    if candidate_words >= max(60, summary_words * 3):
        return candidate
    return summary


def get_full_text(link, use_scrapfly_asp):
    article, content_type, _ = _get_full_text(link, use_scrapfly_asp, include_image=False)
    return article, content_type


def get_full_text_with_preview(link, use_scrapfly_asp):
    return _get_full_text(link, use_scrapfly_asp, include_image=True)


def _fetch_article_page(link, use_scrapfly_asp):
    resolved = fetch_legacy_article(link) or fetch_canonical_article(link)
    if resolved is not None:
        return resolved, True
    location = urlsplit(link)
    if (
        location.scheme == "https"
        and location.netloc == "www.f5.com"
        and re.fullmatch(r"/labs/labs/articles/[a-z0-9]+(?:-+[a-z0-9]+)+/?", location.path)
    ):
        # Some F5 feed entries repeat the Labs path segment. Correct the
        # request here so historical posts keep their original link and ID.
        link = location._replace(path=location.path.removeprefix("/labs")).geturl()
    return fetch_page_with_retries(link, use_scrapfly_asp=use_scrapfly_asp), False


_REVIEWED_SYNDICATED_SOURCES = {
    "https://arcticwolf.com/resources/news/many-it-leaders-click-phishing-links-and-some-dont-report-them/":
        "https://www.ciodive.com/news/phishing-it-leaders-ai-arctic-wolf/803150/",
}

_REVIEWED_SYNDICATED_PDFS = {
    "https://www.aisi.gov.uk/blog/interviewing-researchers-on-automation": (
        "https://epoch.ai/files/Interviewing_AI_researchers_on_automation_of_AI_R_D.pdf",
        1_969_770,
        "5b759f0c3ce7aa8e418acc0f5a536268279e06456635e5d508a66046027d30ef",
    ),
}

def get_reviewed_syndicated_text(original_url):
    """Fetch the reviewed author source for an existing syndicated post."""
    pdf_source = _REVIEWED_SYNDICATED_PDFS.get(original_url)
    publisher_url = _REVIEWED_SYNDICATED_SOURCES.get(original_url)
    expected_type = "text/html"
    byte_limit = 1_000_000
    if pdf_source:
        publisher_url, byte_limit, expected_digest = pdf_source
        expected_type = "application/pdf"
    if publisher_url is None:
        return None

    page = bytearray()
    with requests.get(publisher_url, timeout=(3, 10), allow_redirects=False, stream=True) as response:
        if response.status_code != 200:
            raise HTTPFetchError(publisher_url, response.status_code, response.reason)
        content_type = response.headers.get("Content-Type", "").partition(";")[0].strip().lower()
        if content_type != expected_type:
            raise history4feedException(f"Reviewed publisher response must be {expected_type}")
        for chunk in response.iter_content(chunk_size=64_000):
            page.extend(chunk)
            if len(page) > byte_limit:
                raise history4feedException("Reviewed publisher response exceeds the size limit")

    body = bytes(page)
    if pdf_source:
        if len(body) != byte_limit or sha256(body).hexdigest() != expected_digest:
            raise history4feedException("Reviewed publisher PDF differs from the approved file")
        return _reviewed_pdf_capture(body)
    article = extract_article_html(body.decode(errors="replace"), publisher_url)
    return article, "text/html", publisher_og_image(body, publisher_url)


def _reviewed_pdf_capture(body):
    if not body.startswith(b"%PDF-") or b"%%EOF" not in body[-4096:]:
        raise ValueError("Reviewed PDF lacks a PDF header or end marker")
    payload = b64encode(body).decode("ascii")
    return f'<html><body id="readabilityBody">{payload}</body></html>', "application/pdf", None


def get_reviewed_archive_text(link, timestamp):
    """Capture a specific, reviewed Internet Archive snapshot of the publisher URL."""
    location = urlsplit(link)
    if (
        not re.fullmatch(r"[0-9]{14}", timestamp)
        or location.scheme != "https"
        or not location.hostname
        or location.username is not None
        or location.password is not None
        or location.fragment
    ):
        raise ValueError("Expected a reviewed HTTPS publisher URL and archive timestamp")
    archive_url = f"https://web.archive.org/web/{timestamp}id_/{link}"
    size_limit = 2_000_000
    page = bytearray()
    can_add_slash = (
        location.netloc == "www.csa.gov.sg"
        and re.fullmatch(SINGAPORE_CSA_ARTICLE_PATH, location.path)
        and not location.path.endswith("/")
        and not location.query
    )
    while True:
        with requests.get(archive_url, timeout=(3, 10), allow_redirects=False, stream=True) as response:
            if (
                can_add_slash
                and response.status_code in {301, 302, 307, 308}
                and response.headers.get("Location") == archive_url + "/"
            ):
                # This is the same reviewed publisher path and snapshot timestamp.
                archive_url += "/"
                can_add_slash = False
                continue
            if response.status_code != 200:
                raise HTTPFetchError(archive_url, response.status_code, response.reason)
            media_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            for chunk in response.iter_content(chunk_size=64_000):
                page.extend(chunk)
                if len(page) > size_limit:
                    raise ValueError("Reviewed archive response exceeds the size limit")
            break
    if media_type == "application/pdf":
        return _reviewed_pdf_capture(page)
    article = extract_article_html(page.decode(errors="replace"), link)
    return article, "text/html", publisher_og_image(bytes(page), link)


def get_publisher_preview(link, use_scrapfly_asp):
    (page, _, resolved_url), _ = _fetch_article_page(link, use_scrapfly_asp)
    return publisher_og_image(page, resolved_url)


def _get_full_text(link, use_scrapfly_asp, *, include_image):
    try:
        (page, content_type, url), canonical = _fetch_article_page(link, use_scrapfly_asp)
        if is_gdata_security_trends_2020(urlsplit(link)) and not is_gdata_security_trends_2020(urlsplit(url)):
            raise history4feedException("G DATA trends capture resolved to a different article")
        if openssf_openjs_announcement(urlsplit(link)) and not openssf_openjs_announcement(urlsplit(url)):
            raise history4feedException("OpenSSF announcement resolved to a different article")
        requested_datadog_event = datadog_event_path(urlsplit(link))
        if requested_datadog_event and datadog_event_path(urlsplit(url)) != requested_datadog_event:
            raise history4feedException("Datadog event capture resolved to a different article")
        requested_notice = hibp_notice_path(urlsplit(link))
        if requested_notice and hibp_notice_path(urlsplit(url)) != requested_notice:
            raise history4feedException("HIBP capture resolved to a different notice")
        requested_netresec_article = netresec_article_query(urlsplit(link))
        if (
            requested_netresec_article
            and netresec_article_query(urlsplit(url)) != requested_netresec_article
        ):
            raise history4feedException("Netresec capture resolved to a different article")
        article = preserve_canonical_article(page, url) if canonical else None
        image_url = publisher_og_image(page, url) if include_image else None
        if article is None:
            article = extract_article_html(page.decode(), url)
        return article, content_type, image_url
    except SoftTimeLimitExceeded:
        raise
    except BaseException as e:
        raise history4feedException(f"Error processing fulltext: {e}") from e


@dataclass
class PostDict:
    link: str
    title: str
    pubdate: str
    author: str = None
    categories: list[str] = None
    description: str = "EMPTY BODY"
    content_type: str = "text/html"


def parse_feed_from_content(data: bytes, url: str):
    feed_data = {}
    try:
        if isinstance(data, str):
            document = parse(StringIO(data))
        else:
            document = parse(BytesIO(data))
        # check if it's atom or rss
        if rss := getFirstElementByTag(document, "rss"):
            channel = getFirstElementByTag(rss, "channel")
            feed_data["description"] = getText(
                getFirstElementByTag(channel, "description")
            )
            feed_data["title"] = getText(getFirstElementByTag(channel, "title"))
            # feed_data['rel'] = getText(getFirstElementByTag(channel, "link"))

            feed_data["feed_type"] = "rss"
        elif feed := getFirstElementByTag(document, "feed"):
            feed_data["description"] = getText(getFirstElementByTag(feed, "subtitle"))
            feed_data["title"] = getText(getFirstElementByTag(feed, "title"))
            # feed_data['rel'] = getAtomLink(feed)

            feed_data["feed_type"] = "atom"
        else:
            raise UnknownFeedtypeException("feed is neither RSS or ATOM")
        feed_data["url"] = url
        return feed_data
    except Exception as e:
        logger.error(f"Failed to parse feed from `{url}`: {e}", exc_info=True)
        raise UnknownFeedtypeException(f"Failed to parse feed from `{url}`: {e}") from e


def get_publish_date(item):
    for tag in PUBDATE_TAGS:
        date_text = getText(getFirstElementByTag(item, tag)).strip()
        if date_text:
            break
    else:
        return None

    date = parse_date(date_text)
    if not date.tzinfo:
        date = date.replace(tzinfo=UTC)
    return date.astimezone(UTC)


def get_categories(entry: Element) -> list[str]:
    categories = []
    for category in entry.getElementsByTagName("category"):
        cat = category.getAttribute("term") or getText(category)
        if not cat:
            cat = category
        categories.append(cat)
    return categories


def get_author(item):
    author = getFirstElementByTag(item, "dc:creator")
    if not author:
        author = getFirstElementByTag(item, "author")
        author = getFirstElementByTag(author, "name") or author
    return getText(author)


def parse_items(elem, link):
    pubdate = get_publish_date(elem)
    if pubdate is None:
        logger.debug("Skipping undated feed entry: %s", link)
        return None

    return PostDict(
        # element = elem,
        link=link,
        title=getText(getFirstElementByTag(elem, "title")),
        pubdate=pubdate,
        author=get_author(elem),
        categories=get_categories(elem),
        description="",
        content_type="plain/text",
    )


def parse_posts_from_rss_feed(base_url, data) -> dict[str, PostDict]:
    entries = {}
    document = parse(BytesIO(data))
    channel = getFirstElementByTag(document, "channel")

    for item in channel.getElementsByTagName("item"):
        link = urljoin(base_url, getText(getFirstElementByTag(item, "link")).strip())
        post = parse_items(item, link)
        if post is None:
            continue
        post.description = parse_rss_description(item)
        entries[link] = post
    return entries


def parse_posts_from_atom_feed(base_url, data):
    entries = {}
    document = parse(BytesIO(data))

    for item in document.getElementsByTagName("entry"):
        link = urljoin(base_url, getAtomLink(item, rel="alternate"))
        post = parse_items(item, link)
        if post is None:
            continue
        post.description, content_type = parse_atom_description(item)
        if content_type:
            post.content_type = content_type
        entries[link] = post
    return entries


def parse_atom_description(item: Element):
    description = ""
    if summary := getFirstChildByTag(item, "summary"):
        description = getText(summary)
    if content := getFirstChildByTag(item, "content"):
        description = getText(content)
    return description, None


def parse_rss_description(item: Element):
    return getText(getFirstChildByTag(item, "description"))
