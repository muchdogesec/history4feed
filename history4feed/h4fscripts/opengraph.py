from __future__ import annotations

from html.parser import HTMLParser
from ipaddress import ip_address
from urllib.parse import urljoin, urlsplit, urlunsplit

HEAD_LIMIT = 256 * 1024
OG_IMAGE_URL_MAX_LENGTH = 2048


class OpenGraphImages(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_body = False
        self.images = []

    def handle_starttag(self, tag, attrs):
        if tag == "body":
            self.in_body = True
        if tag != "meta" or self.in_body:
            return
        attributes = dict(attrs)
        property_name = attributes.get("property") or attributes.get("name") or ""
        if property_name.strip().lower() in {"og:image", "og:image:url", "og:image:secure_url"}:
            value = attributes.get("content")
            if value:
                self.images.append(value.strip())

    def handle_endtag(self, tag):
        if tag == "head":
            self.in_body = True


def publisher_og_image(page: bytes, article_url: str) -> str | None:
    metadata = OpenGraphImages()
    try:
        metadata.feed(page[:HEAD_LIMIT].decode("utf-8", errors="replace"))
    except AssertionError:
        return None

    for value in metadata.images:
        if not value or any(character.isspace() or ord(character) < 32 for character in value):
            continue
        try:
            url = urlsplit(urljoin(article_url, value))
            if (
                url.scheme != "https"
                or not url.hostname
                or url.username is not None
                or url.password is not None
                or url.port not in (443, None)
                or "\\" in url.netloc
            ):
                continue
            hostname = url.hostname.rstrip(".")
            if "." not in hostname or hostname.endswith((".local", ".localhost", ".internal")):
                continue
            try:
                ip_address(hostname)
            except ValueError:
                pass
            else:
                continue
            image = urlunsplit(url._replace(fragment=""))
        except ValueError:
            continue
        if len(image) <= OG_IMAGE_URL_MAX_LENGTH:
            return image
    return None
