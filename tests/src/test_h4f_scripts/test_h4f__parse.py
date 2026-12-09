import pytest
from history4feed.h4fscripts.h4f import (
    get_author,
    get_categories,
    get_publish_date,
    parse_atom_description,
    parse_feed_from_content,
    parse_posts_from_atom_feed,
    parse_posts_from_rss_feed,
)
from history4feed.h4fscripts.exceptions import UnknownFeedtypeException
from .rss_data import rss_example, atom_example
from datetime import datetime, UTC
from xml.dom.minidom import parseString

@pytest.mark.parametrize(
    ["data", "url", "expected_feed_data"],
    [
        pytest.param(
            rss_example,
            "https://some_url.net/",
            dict(
                title="Your awesome title",
                description="RSS -- Contains encoded html -- PARTIAL CONTENT ONLY",
                feed_type="rss",
            ),
            id="parse_rss",
        ),
        pytest.param(
            atom_example,
            "https://some_url.net/",
            dict(
                title="Your awesome title",
                description="ATOM -- Contains decoded html inside CDATA tags -- PARTIAL CONTENT ONLY",
                url="",
                feed_type="atom",
            ),
            id="parse_atom",
        ),
    ],
)
def test_parse_feed_from_content(data, url, expected_feed_data):
    feed_data = parse_feed_from_content(data, url)
    for k, v in expected_feed_data.items():
        if v:
            assert feed_data[k] == v


def test_parse_feed_from_content_accepts_string_input():
    feed_data = parse_feed_from_content(rss_example, "https://some_url.net/")

    assert feed_data["title"] == "Your awesome title"
    assert feed_data["feed_type"] == "rss"


def test_parse_feed_from_content_invalid_xml_raises():
    with pytest.raises(UnknownFeedtypeException) as exc:
        parse_feed_from_content(
            b"<html><body>not a feed</body></html>", "https://some_url.net/"
        )

    assert "Failed to parse feed from `https://some_url.net/`" in str(exc.value)


def test_parse_posts_from_rss_feed():
    posts = parse_posts_from_rss_feed("https://example.blog/rss/", rss_example.encode())
    expected_links = [
        (
            "https://muchdogesec.github.io/fakeblog123///test1/2024/09/01/same-ioc-across-posts.html",
            datetime(2024, 9, 1, 8, 0, tzinfo=UTC),
        ),
        (
            "https://muchdogesec.github.io/fakeblog123///test1/2024/08/23/obstracts-ai-relationships.html",
            datetime(2024, 8, 23, 8, 0, tzinfo=UTC),
        ),
        (
            "https://muchdogesec.github.io/fakeblog123///test3/2024/08/20/update-to-post-1.html",
            datetime(2024, 8, 20, 10, 0, tzinfo=UTC),
        ),
        (
            "https://muchdogesec.github.io/fakeblog123///test2/2024/08/07/testing-extractions-1.html",
            datetime(2024, 8, 7, 8, 0, tzinfo=UTC),
        ),
        (
            "https://muchdogesec.github.io/fakeblog123///test2/2024/08/05/testing-markdown-elements-1.html",
            datetime(2024, 8, 5, 8, 0, tzinfo=UTC),
        ),
        (
            "https://muchdogesec.github.io/fakeblog123///test1/2024/08/01/real-post-example-1.html",
            datetime(2024, 8, 1, 8, 0, tzinfo=UTC),
        ),
    ]
    links_and_dates = [(k.link, k.pubdate) for k in posts.values()]
    assert links_and_dates == expected_links

def test_parse_posts_from_atom_feed():
    posts = parse_posts_from_atom_feed(
        "https://example.blog/rss/", atom_example.encode()
    )
    expected_links = [
        (
            "https://muchdogesec.github.io/fakeblog123///test1/2024/09/01/same-ioc-across-posts.html",
            datetime(2024, 9, 1, 8, 0, tzinfo=UTC),
        ),
        (
            "https://muchdogesec.github.io/fakeblog123///test1/2024/08/23/obstracts-ai-relationships.html",
            datetime(2024, 8, 23, 8, 0, tzinfo=UTC),
        ),
        (
            "https://muchdogesec.github.io/fakeblog123///test3/2024/08/20/update-to-post-1.html",
            datetime(2024, 8, 20, 10, 0, tzinfo=UTC),
        ),
        (
            "https://muchdogesec.github.io/fakeblog123///test2/2024/08/07/testing-extractions-1.html",
            datetime(2024, 8, 7, 8, 0, tzinfo=UTC),
        ),
        (
            "https://muchdogesec.github.io/fakeblog123///test2/2024/08/05/testing-markdown-elements-1.html",
            datetime(2024, 8, 5, 8, 0, tzinfo=UTC),
        ),
        (
            "https://muchdogesec.github.io/fakeblog123///test1/2024/08/01/real-post-example-1.html",
            datetime(2024, 8, 1, 8, 0, tzinfo=UTC),
        ),
        (
            "https://muchdogesec.github.io/fakeblog123///test1/2024/08/01/feed-with-no-published-date.html",
            datetime(2024, 8, 1, 12, 30, tzinfo=UTC)
        )
    ]
    links_and_dates = [(k.link, k.pubdate) for k in posts.values()]
    assert links_and_dates == expected_links


def test_get_publish_date_adds_utc_when_missing_timezone():
    item = parseString(
        """
        <item>
            <pubDate>2024-08-01T12:34:56</pubDate>
        </item>
        """
    ).documentElement

    publish_date = get_publish_date(item)

    assert publish_date == datetime(2024, 8, 1, 12, 34, 56, tzinfo=UTC)


@pytest.mark.parametrize(
    ("parse_posts", "xml"),
    [
        (
            parse_posts_from_rss_feed,
            b"""<rss><channel>
                <item><link>/empty</link><pubDate/></item>
                <item><link>/missing</link></item>
                <item><link>/dated</link><pubDate>2026-12-01T12:00:00Z</pubDate></item>
            </channel></rss>""",
        ),
        (
            parse_posts_from_atom_feed,
            b"""<feed xmlns="http://www.w3.org/2005/Atom">
                <entry><link href="/empty"/><published> </published></entry>
                <entry><link href="/missing"/></entry>
                <entry><link href="/dated"/><published/><updated>2026-12-01T12:00:00Z</updated></entry>
            </feed>""",
        ),
    ],
)
def test_skips_undated_entries_and_preserves_dated_entries(parse_posts, xml):
    url = "https://example.test/dated"
    posts = parse_posts("https://example.test/feed", xml)

    assert list(posts) == [url]
    assert posts[url].pubdate == datetime(2026, 12, 1, 12, tzinfo=UTC)


@pytest.mark.parametrize(
    ("xml", "expected_author"),
    [
        (
            '<item xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:creator>Author A</dc:creator></item>',
            "Author A",
        ),
        ("<item><author><name>Author B</name></author></item>", "Author B"),
        ("<item><author>Author C</author></item>", "Author C"),
    ],
)
def test_get_author_fallbacks(xml, expected_author):
    item = parseString(xml).documentElement

    assert get_author(item) == expected_author


def test_get_categories_reads_term_and_text_values():
    entry = parseString(
        """
        <entry>
            <category term="alpha" />
            <category>beta</category>
        </entry>
        """
    ).documentElement

    assert get_categories(entry) == ["alpha", "beta"]


def test_parse_atom_description_prefers_content_over_summary():
    entry = parseString(
        """
        <entry>
            <summary>Summary only</summary>
            <content>Full content</content>
        </entry>
        """
    ).documentElement

    description, content_type = parse_atom_description(entry)

    assert description == "Full content"
    assert content_type is None
