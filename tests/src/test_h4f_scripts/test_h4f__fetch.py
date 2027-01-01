import pytest
from unittest.mock import patch, MagicMock
from requests import Response
from history4feed.app.settings import History4FeedServerSettings
from history4feed.h4fscripts import h4f
from history4feed.h4fscripts.h4f import (
    fetch_page_with_retries,
    fetch_page,
    fetch_with_scapfly,
    FatalError,
    parse_feed_from_url,
)
from history4feed.h4fscripts.exceptions import (
    history4feedException,
    ScrapflyError,
    FetchRedirect,
)
from types import SimpleNamespace
from history4feed.h4fscripts.h4f import get_full_text, get_full_text_with_preview
from history4feed.h4fscripts.exceptions import history4feedException
from readability import Document as ReadabilityDocument


@pytest.fixture
def dummy_url():
    return "https://example.com/test"


@patch("history4feed.h4fscripts.h4f.time.sleep", return_value=None)
@patch("history4feed.h4fscripts.h4f.fetch_page")
@patch("history4feed.h4fscripts.h4f.fake_useragent.UserAgent")
def test_fetch_page_with_retries_success(
    mock_ua, mock_fetch_page, mock_sleep, dummy_url
):
    mock_ua().random = "test-agent"
    mock_fetch_page.return_value = (b"html", "text/html", dummy_url)

    result = fetch_page_with_retries(dummy_url)
    assert result == (b"html", "text/html", dummy_url)
    assert mock_fetch_page.call_count == 1
    mock_sleep.assert_not_called()


@patch("history4feed.h4fscripts.h4f.requests.Session")
@patch("history4feed.h4fscripts.h4f.fetch_page")
@patch("history4feed.h4fscripts.h4f.fake_useragent.UserAgent")
def test_fetch_page_with_retries_sets_headers_and_max_redirects(
    mock_ua, mock_fetch_page, mock_session_cls, dummy_url
):
    mock_ua().random = "test-agent"
    session = MagicMock()
    mock_session_cls.return_value = session
    mock_fetch_page.return_value = (b"ok", "text/html", dummy_url)

    result = fetch_page_with_retries(dummy_url, headers={"Accept": "application/xml"})

    assert result == (b"ok", "text/html", dummy_url)
    assert session.max_redirects == 3
    mock_fetch_page.assert_called_once_with(
        session,
        dummy_url,
        headers={"Accept": "application/xml", "User-Agent": "test-agent"},
    )


@patch("history4feed.h4fscripts.h4f.time.sleep", return_value=None)
@patch("history4feed.h4fscripts.h4f.fetch_page")
@patch("history4feed.h4fscripts.h4f.fake_useragent.UserAgent")
def test_fetch_page_with_retries_with_retry(
    mock_ua, mock_fetch_page, mock_sleep, dummy_url
):
    mock_ua().random = "test-agent"
    mock_fetch_page.side_effect = [Exception("fail"), (b"ok", "text/html", dummy_url)]

    result = fetch_page_with_retries(dummy_url, retry_count=1)
    assert result == (b"ok", "text/html", dummy_url)
    assert mock_fetch_page.call_count == 2
    mock_sleep.assert_called_once()


@patch("history4feed.h4fscripts.h4f.time.sleep", return_value=None)
@patch("history4feed.h4fscripts.h4f.fetch_page")
@patch("history4feed.h4fscripts.h4f.fake_useragent.UserAgent")
def test_fetch_page_with_retries_fatal_error(
    mock_ua, mock_fetch_page, mock_sleep, dummy_url
):
    mock_ua().random = "test-agent"
    mock_fetch_page.side_effect = FatalError("fatal")

    with pytest.raises(FatalError):
        fetch_page_with_retries(dummy_url)
    mock_sleep.assert_not_called()


@patch("history4feed.h4fscripts.h4f.time.sleep", return_value=None)
@patch("history4feed.h4fscripts.h4f.fetch_page")
@patch("history4feed.h4fscripts.h4f.fake_useragent.UserAgent")
def test_fetch_page_with_retries_exhausts(
    mock_ua, mock_fetch_page, mock_sleep, dummy_url
):
    mock_ua().random = "test-agent"
    mock_fetch_page.side_effect = Exception("failed due to arbitrary test reason")

    with pytest.raises(ConnectionError) as e:
        fetch_page_with_retries(dummy_url, retry_count=2)
    assert (
        "could not fetch `https://example.com/test` after 2 retries: failed due to arbitrary test reason"
        in str(e.value)
    )
    assert mock_fetch_page.call_count == 3
    assert mock_sleep.call_count == 2  # Should sleep after each failed attempt


# -------------------
# fetch_page (direct)
# -------------------


@patch("history4feed.h4fscripts.h4f.logger")
def test_fetch_page_success(mock_logger, dummy_url):
    session = MagicMock()
    response = MagicMock(spec=Response)
    response.ok = True
    response.content = b"html-content"
    response.headers = {"content-type": "text/html"}
    response.url = dummy_url
    session.get.return_value = response

    content, content_type, final_url = fetch_page(session, dummy_url)

    session.get.assert_called_once_with(dummy_url, headers={})
    assert content == b"html-content"
    assert content_type == "text/html"
    assert final_url == dummy_url


@patch("history4feed.h4fscripts.h4f.logger")
@patch("history4feed.h4fscripts.h4f.brotli.decompress", return_value=b"decompressed")
def test_fetch_page_brotli_success(mock_brotli, mock_logger, dummy_url):
    session = MagicMock()
    response = MagicMock(spec=Response)
    response.ok = True
    response.content = b"compressed"
    response.headers = {"content-type": "text/html"}
    response.url = dummy_url
    session.get.return_value = response

    content, content_type, final_url = fetch_page(session, dummy_url)

    mock_brotli.assert_called_once_with(b"compressed")
    assert content == b"decompressed"
    assert content_type == "text/html"
    assert final_url == dummy_url


@pytest.mark.parametrize("content", [b"<html>content</html>", "<html>content</html>"])
@patch("history4feed.h4fscripts.h4f.fetch_with_scapfly")
def test_fetch_page_uses_scrapfly(mock_fetch, settings, dummy_url, content):
    api_key = "some value"
    session = MagicMock()
    settings.HISTORY4FEED_SETTINGS = {"SCRAPFLY_APIKEY": api_key}
    use_asp = MagicMock()
    mocked_resp = MagicMock()
    mocked_resp.content = content
    mock_fetch.return_value = [None, mocked_resp]
    result = fetch_page(session, dummy_url, use_scrapfly_asp=use_asp)
    mock_fetch.assert_called_once_with(session, dummy_url, {}, api_key, use_asp)
    assert result == (
        b"<html>content</html>",
        mocked_resp.content_type,
        mocked_resp.url,
    )


@patch("history4feed.h4fscripts.h4f.logger")
def test_fetch_page_not_ok_raises(mock_logger, dummy_url):
    session = MagicMock()
    response = MagicMock()
    response.ok = False
    response.status_code = 429
    response.reason = "Malicious IP blocked"
    session.get.return_value = response

    with pytest.raises(history4feedException) as exp:
        fetch_page(session, dummy_url)

    session.get.assert_called_once_with(dummy_url, headers={})
    assert (
        "GET Request failed for `https://example.com/test`, status: 429, reason: Malicious IP blocked"
        in str(exp.value)
    )


@patch("history4feed.h4fscripts.h4f.logger")
@patch(
    "history4feed.h4fscripts.h4f.brotli.decompress",
    side_effect=Exception("decompress failed"),
)
def test_fetch_page_brotli_fails(mock_brotli, mock_logger, dummy_url):
    session = MagicMock()
    response = MagicMock()
    response.ok = True
    response.content = b"compressed"
    response.headers = {"content-type": "text/html"}
    response.url = dummy_url
    session.get.return_value = response

    content, ctype, url = fetch_page(session, dummy_url)
    mock_brotli.assert_called_once_with(b"compressed")
    assert content == b"compressed"  # returned as-is due to decompress failure


# ------------------------
# fetch_with_scapfly
# ------------------------
@pytest.mark.parametrize("use_scrapfly_asp", [True, False])
def test_fetch_with_scapfly_success(dummy_url, use_scrapfly_asp):
    session = MagicMock()
    result_data = {
        "result": {
            "content": "<html></html>",
            "content_type": "text/html",
            "url": dummy_url,
            "status_code": 200,
            "status": "OK",
        }
    }
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = result_data
    session.get.return_value = response

    headers = {"User-Agent": "curl"}
    proxy_apikey = "abc123"

    returned_headers, result = fetch_with_scapfly(
        session, dummy_url, headers, proxy_apikey, use_scrapfly_asp=use_scrapfly_asp
    )

    assert result.content == "<html></html>"
    assert result.content_type == "text/html"
    assert result.url == dummy_url

    expected_params = {
        "headers[User-Agent]": "curl",
        "key": proxy_apikey,
        "url": dummy_url,
        "country": "us,ca,mx,gb,fr,de,au,at,be,hr,cz,dk,ee,fi,ie,se,es,pt,nl",
    }
    if use_scrapfly_asp:
        expected_params["asp"] = "true"
    session.get.assert_called_once_with(
        "https://api.scrapfly.io/scrape", params=expected_params
    )


def test_fetch_with_scapfly_fail_error(dummy_url):
    session = MagicMock()
    response = MagicMock()
    response.status_code = 500
    response.json.return_value = {"result": {}, "message": "Server error"}
    session.get.return_value = response

    with pytest.raises(ScrapflyError) as exp:
        fetch_with_scapfly(session, dummy_url, {"User-Agent": "UA"}, "apikey")

    assert "ScrapflyError({'result': {}, 'message': 'Server error'})" == str(exp.value)


def test_fetch_with_scapfly_500_error(dummy_url):
    session = MagicMock()
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = {
        "result": {
            "status_code": 500,
        },
        "message": "Server error",
    }
    session.get.return_value = response

    with pytest.raises(FatalError) as exp:
        fetch_with_scapfly(
            session, dummy_url, {"User-Agent": "UA"}, "apikey", use_scrapfly_asp=False
        )

    assert (
        str(exp.value)
        == "Got server error 500 from `https://example.com/test`, stopping"
    )


def test_fetch_with_scapfly_404_error(dummy_url):
    session = MagicMock()
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = {
        "result": {
            "status_code": 404,
            "status": "DONE",
            "content": "",
            "url": dummy_url,
            "content_type": "text/html",
        }
    }
    session.get.return_value = response

    with pytest.raises(history4feedException) as exc:
        fetch_with_scapfly(session, dummy_url, {"User-Agent": "UA"}, "apikey")

    assert "status: 404" in str(exc.value)


def test_fetch_with_scapfly_redirect(dummy_url):
    session = MagicMock()
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = {
        "result": {
            "status_code": 302,
            "status": "Redirected",
            "content": "",
            "url": dummy_url,
            "content_type": "text/html",
        }
    }
    session.get.return_value = response

    with pytest.raises(FetchRedirect):
        fetch_with_scapfly(session, dummy_url, {"User-Agent": "UA"}, "apikey")


# ---------------------
# get_full_text
# ---------------------


@patch(
    "history4feed.h4fscripts.h4f.ReadabilityDocument", side_effect=ReadabilityDocument
)
@patch("history4feed.h4fscripts.h4f.fetch_page_with_retries")
@patch.object(
    ReadabilityDocument,
    "summary",
    side_effect=ReadabilityDocument.summary,
    autospec=True,
)
def test_get_full_text_success(mock_summary, mock_fetch, mock_readability, dummy_url):
    mock_fetch.return_value = (b"<html>Article</html>", "text/html", dummy_url)
    use_scrapfly = MagicMock()

    summary, ctype = get_full_text(dummy_url, use_scrapfly_asp=use_scrapfly)

    assert isinstance(summary, str)
    assert ctype == "text/html"
    mock_fetch.assert_called_once_with(dummy_url, use_scrapfly_asp=use_scrapfly)
    mock_readability.assert_called_once_with("<html>Article</html>", url=dummy_url)
    mock_summary.assert_called_once()


@pytest.mark.parametrize(
    "summary",
    ["<html><body></body></html>", "<html><body><p> &nbsp; </p></body></html>"],
)
def test_get_full_text_rejects_empty_article(summary):
    url = "https://example.com/article"
    with (
        patch.object(h4f, "_fetch_article_page", return_value=((b"<html></html>", "text/html", url), False)),
        patch.object(h4f, "ReadabilityDocument") as readability,
    ):
        readability.return_value.summary.return_value = summary
        with pytest.raises(history4feedException, match="Article extraction produced an empty body"):
            get_full_text(url, use_scrapfly_asp=False)


@pytest.mark.parametrize("canonical_matches", [True, False])
def test_railway_empty_summary_requires_a_matching_canonical_article(canonical_matches):
    url = "https://blog.railway.com/p/hackathon-winners"
    canonical = url if canonical_matches else "https://blog.railway.com/p/unrelated"
    paragraph = "The publisher described the finalists and their independent projects. " * 12
    page = f"""
        <html><head><link rel="canonical" href="{canonical}"></head><body>
        <article><header><h1>Hackathon winners</h1></header>
        <section><p>{paragraph}</p><a href="/projects">Projects</a></section></article>
        </body></html>
    """
    with patch.object(h4f, "ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = "<html><body></body></html>"
        if not canonical_matches:
            with pytest.raises(history4feedException, match="empty body"):
                h4f.extract_article_html(page, url)
            return
        result = h4f.extract_article_html(page, url)
    assert "<h1>Hackathon winners</h1>" in result
    assert paragraph.strip() in result
    assert 'href="https://blog.railway.com/projects"' in result


def test_get_full_text_keeps_image_only_article():
    url = "https://example.com/article"
    summary = '<html><body><img src="https://example.com/article.png"></body></html>'
    with (
        patch.object(h4f, "_fetch_article_page", return_value=((b"<html></html>", "text/html", url), False)),
        patch.object(h4f, "ReadabilityDocument") as readability,
    ):
        readability.return_value.summary.return_value = summary
        assert get_full_text(url, use_scrapfly_asp=False) == (summary, "text/html")


def test_get_full_text_with_preview_captures_original_head_using_final_article_url():
    original = "https://example.org/redirect"
    resolved = "https://publisher.example/posts/article"
    page = b'<head><meta property="og:image" content="../cover.jpg"></head><body>Article</body>'
    with (
        patch("history4feed.h4fscripts.h4f.fetch_legacy_article", return_value=None),
        patch("history4feed.h4fscripts.h4f.fetch_canonical_article", return_value=None),
        patch("history4feed.h4fscripts.h4f.fetch_page_with_retries", return_value=(page, "text/html", resolved)) as fetch,
        patch("history4feed.h4fscripts.h4f.extract_article_html", return_value="<p>Article</p>"),
    ):
        assert get_full_text_with_preview(original, use_scrapfly_asp=False) == (
            "<p>Article</p>", "text/html", "https://publisher.example/cover.jpg"
        )
    fetch.assert_called_once()


def test_get_full_text_uses_resolved_article_url_for_parsing():
    link = "https://www.yeswehack.com/en/blog/unique-article"
    canonical = "https://www.yeswehack.com/news/unique-article"
    with patch(
        "history4feed.h4fscripts.h4f.fetch_legacy_article",
        return_value=(b"<article>Article</article>", "text/html", canonical),
    ) as resolve, patch("history4feed.h4fscripts.h4f.fetch_page_with_retries") as fetch, patch(
        "history4feed.h4fscripts.h4f.extract_article_html", return_value="parsed"
    ) as extract:
        assert get_full_text(link, use_scrapfly_asp=False) == ("parsed", "text/html")
        resolve.assert_called_once_with(link)
        fetch.assert_not_called()
        extract.assert_called_once_with("<article>Article</article>", canonical)


def test_get_full_text_keeps_complete_resolved_yeswehack_article():
    link = "https://www.yeswehack.com/en/blog/unique-article"
    canonical = "https://www.yeswehack.com/news/unique-article"
    paragraph = " ".join(["Publisher article body."] * 25)
    page = f"""
        <main><article>
          <h2>Article title</h2><p>{paragraph}</p>
          <ol><li>First list entry</li></ol>
          <table><tr><td>Article table value</td></tr></table>
          <p><a href="/news/related">Related source</a></p>
          <script>window.untrusted = true;</script>
        </article><aside>Unrelated page furniture</aside></main>
    """
    with patch(
        "history4feed.h4fscripts.h4f.fetch_legacy_article",
        return_value=(page.encode(), "text/html", canonical),
    ), patch("history4feed.h4fscripts.h4f.extract_article_html") as generic_extract:
        markup, content_type = get_full_text(link, use_scrapfly_asp=False)

    assert content_type == "text/html"
    assert paragraph in markup
    assert "<li>First list entry</li>" in markup
    assert "<td>Article table value</td>" in markup
    assert 'href="https://www.yeswehack.com/news/related"' in markup
    assert "window.untrusted" not in markup
    assert "Unrelated page furniture" not in markup
    generic_extract.assert_not_called()


def test_get_full_text_keeps_a_direct_canonical_yeswehack_article():
    url = "https://www.yeswehack.com/news/unique-article"
    paragraph = " ".join(["Publisher article body."] * 25)
    page = f"""
      <html><head><link rel="canonical" href="{url}"></head>
      <body><main><article><p>{paragraph}</p><ul><li>List entry</li></ul>
      </article></main></body></html>
    """
    with patch(
        "history4feed.h4fscripts.yeswehack.fetch_publisher_response", return_value=page.encode(),
    ) as fetch, patch("history4feed.h4fscripts.yeswehack.article_catalog") as catalog, patch(
        "history4feed.h4fscripts.h4f.fetch_page_with_retries",
    ) as fallback:
        markup, content_type = get_full_text(url, use_scrapfly_asp=False)

    assert content_type == "text/html"
    assert paragraph in markup
    assert "<li>List entry</li>" in markup
    fetch.assert_called_once_with(url, {"text/html"})
    catalog.assert_not_called()
    fallback.assert_not_called()


def test_get_full_text_uses_the_existing_fetch_when_publisher_canonical_differs():
    url = "https://www.yeswehack.com/news/unique-article"
    page = b'<html><head><link rel="canonical" href="https://other.example/"></head></html>'
    with patch(
        "history4feed.h4fscripts.yeswehack.fetch_publisher_response", return_value=page,
    ), patch(
        "history4feed.h4fscripts.h4f.fetch_page_with_retries",
        return_value=(b"<article>Fallback</article>", "text/html", url),
    ) as fallback, patch(
        "history4feed.h4fscripts.h4f.extract_article_html", return_value="parsed",
    ):
        assert get_full_text(url, use_scrapfly_asp=False) == ("parsed", "text/html")
    fallback.assert_called_once_with(url, use_scrapfly_asp=False)


@patch(
    "history4feed.h4fscripts.h4f.fetch_page_with_retries",
    side_effect=Exception("failure"),
)
def test_get_full_text_raises(mock_fetch, dummy_url):
    with pytest.raises(history4feedException) as e:
        get_full_text(dummy_url, use_scrapfly_asp=False)
    assert "Error processing fulltext: failure" in str(e.value)


@patch("history4feed.h4fscripts.h4f.fetch_page_with_retries")
@patch("history4feed.h4fscripts.h4f.parse_feed_from_content")
def test_parse_feed_from_url(mock_parse: MagicMock, mock_fetch: MagicMock):
    mock_fetch.return_value = [1, 2, 3]
    url = "https://soem.url/"
    parse_feed_from_url(url)
    mock_fetch.assert_called_once_with(url, retry_count=0, timeout=(10, 90))
    mock_parse.assert_called_once_with(1, 3)


# ---------------------
# SoftTimeLimitExceeded propagation tests
# ---------------------


@patch("history4feed.h4fscripts.h4f.time.sleep", return_value=None)
@patch("history4feed.h4fscripts.h4f.fetch_page")
@patch("history4feed.h4fscripts.h4f.fake_useragent.UserAgent")
def test_fetch_page_with_retries_propagates_soft_timeout(
    mock_ua, mock_fetch_page, mock_sleep, dummy_url
):
    """Test that SoftTimeLimitExceeded is propagated immediately without retries"""
    from celery.exceptions import SoftTimeLimitExceeded

    mock_ua().random = "test-agent"
    mock_fetch_page.side_effect = SoftTimeLimitExceeded()

    # Should raise immediately, not retry
    with pytest.raises(SoftTimeLimitExceeded):
        fetch_page_with_retries(dummy_url, retry_count=3)

    # Should be called only once - no retries
    assert mock_fetch_page.call_count == 1
    # Sleep should not be called since we don't retry
    mock_sleep.assert_not_called()


@patch("history4feed.h4fscripts.h4f.time.sleep", return_value=None)
@patch("history4feed.h4fscripts.h4f.fetch_page")
@patch("history4feed.h4fscripts.h4f.fake_useragent.UserAgent")
def test_fetch_page_with_retries_propagates_soft_timeout_after_first_retry(
    mock_ua, mock_fetch_page, mock_sleep, dummy_url
):
    """Test that SoftTimeLimitExceeded is propagated even if it occurs after a failed retry"""
    from celery.exceptions import SoftTimeLimitExceeded

    mock_ua().random = "test-agent"
    # First call fails with normal exception, second call gets timeout
    mock_fetch_page.side_effect = [
        Exception("temporary error"),
        SoftTimeLimitExceeded(),
    ]

    with pytest.raises(SoftTimeLimitExceeded):
        fetch_page_with_retries(dummy_url, retry_count=3)

    # Should be called twice (initial attempt + one retry that times out)
    assert mock_fetch_page.call_count == 2
    # Sleep should be called once (after first failure, before timeout)
    assert mock_sleep.call_count == 1


@patch("history4feed.h4fscripts.h4f.time.sleep", return_value=None)
@patch("history4feed.h4fscripts.h4f.fetch_page")
@patch("history4feed.h4fscripts.h4f.fake_useragent.UserAgent")
def test_fetch_page_with_retries_propagates_fatal_error(
    mock_ua, mock_fetch_page, mock_sleep, dummy_url
):
    """Test that FatalError is also propagated immediately without retries"""
    mock_ua().random = "test-agent"
    mock_fetch_page.side_effect = FatalError("Server error 500+")

    with pytest.raises(FatalError):
        fetch_page_with_retries(dummy_url, retry_count=3)

    assert mock_fetch_page.call_count == 1
    mock_sleep.assert_not_called()


@patch("history4feed.h4fscripts.h4f.fetch_page_with_retries")
def test_get_full_text_propagates_soft_timeout(mock_fetch, dummy_url):
    """Test that get_full_text propagates SoftTimeLimitExceeded without catching it"""
    from celery.exceptions import SoftTimeLimitExceeded

    mock_fetch.side_effect = SoftTimeLimitExceeded()

    # Should propagate, not be caught and wrapped
    with pytest.raises(SoftTimeLimitExceeded):
        get_full_text(dummy_url, use_scrapfly_asp=False)

    mock_fetch.assert_called_once()


def test_get_full_text_recovers_article_when_readability_selects_signup(dummy_url):
    from history4feed.h4fscripts.h4f import extract_article_html

    body = (
        "The incident response team published evidence from the investigation and shared "
        "the findings with affected organisations to help them assess their exposure. "
    ) * 8
    signup = "Get the latest security alerts and tutorials delivered to your inbox."
    page = f"""
    <main>
      <article><p>{body}</p></article>
      <article><p>More news</p></article>
      <div><h2>Stay in the Loop</h2><p>{signup}</p></div>
    </main>
    """
    with patch(
        "history4feed.h4fscripts.h4f.ReadabilityDocument",
        side_effect=ReadabilityDocument,
    ) as readability:
        readability.side_effect = [
            MagicMock(summary=lambda: f"<div><p>{signup}</p></div>"),
            ReadabilityDocument(f"<article><p>{body}</p></article>", url=dummy_url),
        ]
        result = extract_article_html(page, dummy_url)
    assert "incident response team" in result
    assert signup not in result


def test_extract_article_html_keeps_short_content_with_ambiguous_articles(dummy_url):
    from history4feed.h4fscripts.h4f import extract_article_html

    body = "This related story appears alongside the article. " * 20
    page = f"<article><p>{body}</p></article><article><p>{body}</p></article>"
    summary = "<p>Subscribe to our newsletter.</p>"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = summary
        assert extract_article_html(page, dummy_url) == summary
        readability.assert_called_once_with(page, url=dummy_url)


def test_extract_article_html_recovers_list_and_table_roundup(dummy_url):
    from history4feed.h4fscripts.h4f import extract_article_html

    entry = "The response team confirmed the incident and notified affected users."
    signup = "Subscribe to our newsletter."
    items = f"<li><p>{entry}</p></li>" * 5
    rows = f"<tr><td>{entry}</td></tr>" * 5
    article = f"<article><ul>{items}</ul><table>{rows}</table><script>bad()</script></article>"
    page = f"<main>{article}<article><p>More news</p></article><p>{signup}</p></main>"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.side_effect = [
            MagicMock(summary=lambda: f"<p>{signup}</p>"),
            MagicMock(summary=lambda: f"<ul>{items}</ul>"),
        ]
        captured = extract_article_html(page, dummy_url)
        assert captured.count(entry) == 10
        assert "<table>" in captured
        assert "bad()" not in captured
        readability.assert_called_with(article, url=dummy_url)


def test_extract_article_html_preserves_abnormal_inline_insight_cards():
    paragraphs = [
        "The published article describes a first change in the operating environment.",
        "The second paragraph explains how researchers observed the reported behavior.",
        "The last paragraph provides context for interpreting the measurement results.",
    ]
    body = "".join(f"<p>{paragraph}</p>" for paragraph in paragraphs)
    insight = "The inline card reports a separate measurement absent from the summary."
    page = f"""
        <main id="main-content">
          <article>
            <section><div role="button" data-key-insight="true"><p>{insight}</p></div></section>
            <div>{body}<script>untrusted()</script></div>
          </article>
          <aside>Subscribe to our newsletter.</aside>
        </main>
    """
    url = "https://abnormal.ai/blog/reviewed-example"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = body
        capture = h4f.extract_article_html(page, url)
        other = h4f.extract_article_html(page, "https://not-abnormal.ai/blog/reviewed-example")
        ambiguous = h4f.extract_article_html(page.replace("</main>", "<article></article></main>"), url)
        readability.return_value.summary.return_value = capture
        complete = h4f.extract_article_html(page, url)

    assert capture.count(insight) == 1
    assert all(paragraph in capture for paragraph in paragraphs)
    assert "Subscribe to our newsletter" not in capture
    assert "untrusted()" not in capture
    assert other == ambiguous == body
    assert complete == capture


@pytest.fixture
def truesec_article_capture():
    url = "https://www.truesec.com/hub/blog/continuity-planning"
    article = """
        <section class="section site-header--spacing">
          <header><h1>Continuity planning</h1></header>
          <div><div class="wysiwyg">
            <p>Start with the services people rely on every day.</p>
            <figure><img src="/images/planning.png" alt="Planning worksheet">
              <figcaption>A planning worksheet.</figcaption>
            </figure>
            <p>Read the <a href="/hub/blog/review-schedule">review schedule</a>.</p>
          </div></div>
        </section>
    """
    consent = """
        <section class="section bg--dark">
          <div class="form"><div class="wysiwyg card2" data-hs-form-fallback hidden>
            <p>Accept marketing cookies to load the subscription form.</p>
          </div></div>
        </section>
    """
    return url, f'<html><head><link rel="canonical" href="{url}"></head><body><main>', article, consent


@pytest.mark.parametrize(
    ("host", "style", "remove_confirmation"),
    [
        ("www.trinitycyber.com", "display: none;", True),
        ("www.trinitycyber.com", "display: block;", False),
        ("example.com", "display: none;", False),
    ],
)
def test_extract_article_html_removes_only_hidden_trinity_signup(host, style, remove_confirmation):
    confirmation = '<div id="punch-lazy-form-post-subscribe-form-msg"><p>Signup confirmed.</p></div>'
    article = (
        '<div id="hs_cos_wrapper_post_body"><h2>Publisher article</h2>'
        '<p>Keep this <a href="https://example.com/article">publisher link</a>.</p>'
        '<h3>Newsletter signup</h3>'
        f'{confirmation}</div>'
    )
    original = article.replace(
        'id="punch-lazy-form-post-subscribe-form-msg"',
        f'id="punch-lazy-form-post-subscribe-form-msg" style="{style}"',
    )
    with patch.object(h4f, "ReadabilityDocument") as reader:
        reader.return_value.summary.return_value = article
        result = h4f.extract_article_html(original, f"https://{host}/blog/example-story")
    assert result == (article.replace(confirmation, "") if remove_confirmation else article)


@pytest.mark.parametrize("canonical_matches", [True, False])
def test_nist_capture_prefers_the_matching_drupal_article(canonical_matches):
    url = "https://www.nist.gov/blogs/cybersecurity-insights/workforce-resources"
    canonical = url if canonical_matches else url.replace("workforce-resources", "different-article")
    source = f"""
        <html><head><link rel="canonical" href="{canonical}"></head>
        <body><main class="nist-page__region--content">
          <div class="nist-block">
            <div class="text-with-summary">
              <h2>Workforce resources</h2><p>Explore <a href="/nice">the programme</a>.</p>
              <figure><img src="/images/workforce.jpg"><figcaption>Training session</figcaption></figure>
            </div>
          </div>
          <div class="nist-block"><p>Explore other posts</p></div>
        </main></body></html>
    """
    fallback = "<div><p>Usual extraction</p></div>"
    with patch.object(h4f, "ReadabilityDocument") as reader:
        reader.return_value.summary.return_value = fallback
        capture = h4f.extract_article_html(source, url)
    if not canonical_matches:
        assert capture == fallback
        return
    assert "Workforce resources" in capture
    assert 'href="https://www.nist.gov/nice"' in capture
    assert 'src="https://www.nist.gov/images/workforce.jpg"' in capture
    assert "Training session" in capture
    assert "Explore other posts" not in capture


@pytest.mark.parametrize("path", ["cloud-native-security-con-2023", "bsides-zurich-recap-2022"])
@pytest.mark.parametrize("canonical_type", ["canonical", "share"])
def test_datadog_event_capture_preserves_canonical_article(path, canonical_type):
    url = f"https://securitylabs.datadoghq.com/articles/{path}/"
    canonical = f'<link rel="canonical" href="{url}">' if canonical_type == "canonical" else ""
    share = f'<a title="reddit" href="https://www.reddit.com/submit?url={url}">Share</a>'
    page = f"""
        <html><head>{canonical}</head><body><main>
        <article><aside><p>Table of contents</p></aside><div>
            <div class="article-content relative">
                <h2 id="notes"><a href="#notes">Session notes</a></h2>
                <p>Review the <a href="/community/">schedule</a>.</p>
                <figure><img src="/photo.jpg" alt="Attendees"><figcaption>Saturday session</figcaption></figure>
                <blockquote><p>Recorded remarks. <a href="https://example.com/remarks">Original</a></p></blockquote>
                <script src="https://example.com/widget.js"></script>
            </div><p>Did you find this article helpful?</p>
        </div></article>{share}</main></body></html>
    """
    capture = h4f.extract_article_html(page, url)
    assert "Session notes" in capture
    assert f'href="{url}#notes"' in capture
    assert 'href="https://securitylabs.datadoghq.com/community/"' in capture
    assert 'src="https://securitylabs.datadoghq.com/photo.jpg"' in capture
    assert "Saturday session" in capture
    assert "Recorded remarks" in capture
    assert 'href="https://example.com/remarks"' in capture
    assert "Table of contents" not in capture
    assert "Did you find this article helpful?" not in capture
    assert "widget.js" not in capture


def test_datadog_event_capture_rejects_unproven_identity_and_repeated_bodies():
    url = "https://securitylabs.datadoghq.com/articles/bsides-zurich-recap-2022/"
    body = '<div class="article-content"><p>Event recap</p></div>'
    share = f'<a title="reddit" href="https://www.reddit.com/submit?url={url}">Share</a>'
    source = '<html><head>{head}</head><body><main><article><div>{body}</div></article>{share}</main></body></html>'
    for head, article, sharing in [
        ('<link rel="canonical" href="https://example.com/alternate/">', body, share),
        ("", body, ""),
        ("", body, share.replace("reddit.com", "example.com")),
        ("", body + body, share),
    ]:
        with pytest.raises(history4feedException):
            h4f.extract_article_html(source.format(head=head, body=article, share=sharing), url)
    with patch.object(h4f, "ReadabilityDocument") as reader:
        reader.return_value.summary.return_value = "<p>Usual extraction</p>"
        assert h4f.extract_article_html(source.format(head="", body=body, share=""), f"{url}other") == "<p>Usual extraction</p>"
        assert h4f.extract_article_html(source.format(head="", body=body, share=""), url.replace("securitylabs.datadoghq.com", "example.com")) == "<p>Usual extraction</p>"


def test_datadog_event_capture_rejects_redirect_to_different_article():
    original = "https://securitylabs.datadoghq.com/articles/bsides-zurich-recap-2022/"
    other = "https://securitylabs.datadoghq.com/articles/cloud-native-security-con-2023/"
    with patch.object(h4f, "_fetch_article_page", return_value=((b"html", "text/html", other), False)):
        with pytest.raises(history4feedException, match="resolved to a different article"):
            get_full_text(original, False)


def test_extract_article_html_keeps_truesec_article_and_excludes_consent(truesec_article_capture):
    url, head, article, consent = truesec_article_capture
    result = h4f.extract_article_html(head + article + consent + "</main></body></html>", url)

    assert "Start with the services people rely on every day." in result
    assert "A planning worksheet." in result
    assert 'src="https://www.truesec.com/images/planning.png"' in result
    assert 'href="https://www.truesec.com/hub/blog/review-schedule"' in result
    assert "Accept marketing cookies" not in result


@pytest.mark.parametrize("invalid", ("missing", "ambiguous", "canonical"))
def test_extract_article_html_rejects_unverified_truesec_body(truesec_article_capture, invalid):
    url, head, article, consent = truesec_article_capture
    if invalid == "missing":
        article = ""
    elif invalid == "ambiguous":
        article += article
    else:
        head = head.replace("continuity-planning", "other-article")

    with pytest.raises(history4feedException, match="no unique matching canonical article body"):
        h4f.extract_article_html(head + article + consent + "</main></body></html>", url)


def test_extract_article_html_recovers_human_publisher_body_from_short_summary():
    paragraph = "The publisher research report describes observations and defensive findings. " * 20
    page = f"""
    <main><nav>Site navigation</nav>
        <article class="content max-w-full">
            <p>{paragraph}</p><a href="/related">Related</a><script>untrusted()</script>
        </article>
    </main>
    """
    url = "https://www.humansecurity.com/learn/blog/disrupting-pareto/"
    summary = "<p>Visit our latest research</p>"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = summary
        result = h4f.extract_article_html(page, url)
        other = h4f.extract_article_html(page, "https://www.humansecurity.com/newsroom/example")

    assert paragraph.strip() in result
    assert 'href="https://www.humansecurity.com/related"' in result
    assert "Site navigation" not in result
    assert "untrusted()" not in result
    assert other == summary


def test_extract_article_html_recovers_netscout_asert_article_from_empty_summary():
    from history4feed.h4fscripts.h4f import extract_article_html

    paragraph = "This research article provides defensive analysis of network activity. " * 12
    page = f"""
    <nav>Site navigation</nav>
    <main>
        <article class="node node--type-blog node--view-mode-full">
            <p>{paragraph}</p><a href="/related">Related</a><script>untrusted()</script>
        </article>
    </main>
    """
    url = "https://www.netscout.com/blog/asert/example-report"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = "<div></div>"
        result = extract_article_html(page, url)
        with pytest.raises(history4feedException, match="Article extraction produced an empty body"):
            extract_article_html(page, "https://www.netscout.com/blog/example-report")

    assert paragraph.strip() in result
    assert 'href="https://www.netscout.com/related"' in result
    assert "Site navigation" not in result
    assert "untrusted()" not in result


def test_extract_article_html_recovers_risky_business_episode_notes_from_empty_summary():
    description = "In this episode the hosts discuss incident response and recovery for enterprise teams."
    page = f"""
    <nav>Site navigation</nav>
    <main><div class="feed post-content">
        <h2 class="post-title">Example episode</h2>
        <p class="small">Publisher furniture</p>
        <p>{description}</p>
        <div class="custom-audio-player"><audio><source src="/episode.mp3"></audio></div>
        <article><div class="sponsor-block">Sponsor block</div><h3>Show notes</h3>
            <p><a href="/related">Related reporting</a></p>
        </article>
    </div></main>
    """
    url = "https://risky.biz/RBNEWS625/"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = "<div></div>"
        capture = h4f.extract_article_html(page, url)
        with pytest.raises(history4feedException, match="Article extraction produced an empty body"):
            h4f.extract_article_html(page, "https://example.org/RBNEWS625/")
        with pytest.raises(history4feedException, match="Article extraction produced an empty body"):
            h4f.extract_article_html(page.replace("<audio>", "<div>"), url)
        readability.return_value.summary.return_value = "<p>Existing extracted notes</p>"
        assert h4f.extract_article_html(page, url) == "<p>Existing extracted notes</p>"

    assert description in capture
    assert "Example episode" in capture
    assert 'href="https://risky.biz/related"' in capture
    assert "Site navigation" not in capture
    assert "Publisher furniture" not in capture
    assert "Sponsor block" not in capture


@pytest.mark.parametrize("summary", ["<div></div>", "<p>Home Alerts Advisories</p>"])
def test_extract_article_html_recovers_csa_article_from_short_summary(summary):
    from history4feed.h4fscripts.h4f import extract_article_html

    paragraph = "The advisory provides guidance for affected system administrators. " * 12
    page = f"""
    <nav>Site navigation</nav>
    <main id="main-content">
        <p>{paragraph}</p><a href="/related">Related</a>
        <script>untrusted()</script>
    </main>
    """
    url = "https://www.csa.gov.sg/alerts-and-advisories/alerts/al-2026-029/"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = summary
        result = extract_article_html(page, url)

    assert paragraph.strip() in result
    assert 'href="https://www.csa.gov.sg/related"' in result
    assert "Site navigation" not in result
    assert "untrusted()" not in result


def test_extract_article_html_recovers_ncsc_article_from_short_summary():
    from history4feed.h4fscripts.h4f import extract_article_html

    paragraph = "The publisher article includes guidance and clear supporting context. " * 12
    page = f"""
    <main><div id="block-ennerdale-mainpagecontent">
        <div class="c-layout-main">
            <p>{paragraph}</p><a href="/news/related">Related</a>
            <button onclick="void(0)"><h3>Extra guidance</h3></button>
        </div>
    </div></main>
    """
    url = "https://www.ncsc.gov.uk/news/test-article"
    navigation = "<p>Home News Guidance</p>"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = navigation
        result = extract_article_html(page, url)
        assert paragraph.strip() in result
        assert "<h3>Extra guidance</h3>" in result
        assert "<button" not in result and "onclick" not in result
        assert 'href="https://www.ncsc.gov.uk/news/related"' in result
        assert extract_article_html(page, "https://other.example/news/test-article") == navigation


def test_extract_article_html_preserves_unique_canonical_vmray_editorial_body():
    from history4feed.h4fscripts.h4f import extract_article_html

    url = "https://www.vmray.com/example-editorial/"
    summary = "<p>The generic extract contains only the opening paragraph.</p>"
    article = """
        <div class="elementor-element elementor-widget-theme-post-content">
            <p>The generic extract contains only the opening paragraph.</p>
            <div class="content-wrapper">
                <h2>Article details</h2>
                <ul><li><a href="/related/">Related publication</a></li></ul>
                <table><tr><td>Original value</td></tr></table>
            </div>
        </div>
    """
    page = f"""
        <html><head><link rel="canonical" href="{url}"></head>
        <body><aside>Outside the article</aside>{article}</body></html>
    """
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = summary
        repaired = extract_article_html(page, url)
        assert "<h2>Article details</h2>" in repaired
        assert 'href="https://www.vmray.com/related/"' in repaired
        assert "<td>Original value</td>" in repaired
        assert "Outside the article" not in repaired
        assert extract_article_html(page.replace(url, url + "other"), url) == summary
        assert extract_article_html(page.replace(article, article + article), url) == summary
        assert extract_article_html(page, url.replace("www.vmray.com", "example.org")) == summary


def test_extract_article_html_preserves_missing_cosmicbytez_list_item():
    from history4feed.h4fscripts.h4f import extract_article_html

    paragraph = " ".join(["A paragraph of article text."] * 25)
    summary = f"<article><p>{paragraph}</p><ul><li>First entry</li></ul></article>"
    source = f"""
        <main><article class="prose"><p>{paragraph}</p>
        <ul><li>First entry</li><li><a href="/news/reference">Second entry</a></li></ul>
        </article><aside><ul><li>Outside article</li></ul></aside></main>
    """
    url = "https://labs.cosmicbytez.ca/news/test-article"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = summary
        repaired = extract_article_html(source, url)
        other_publisher = extract_article_html(source, "https://example.org/news/test-article")
    assert 'href="https://labs.cosmicbytez.ca/news/reference"' in repaired
    assert "Second entry" in repaired and "Outside article" not in repaired
    assert other_publisher == summary


def test_extract_article_html_preserves_cosmicbytez_table_in_long_article():
    from history4feed.h4fscripts.h4f import extract_article_html

    paragraph = "The publisher article includes guidance and clear supporting context. " * 12
    summary = f"<p>{paragraph}</p>"
    page = f"""
    <article class="prose prose-invert">
        {summary}
        <table><tr><th>Product</th><td>Example product</td></tr></table>
    </article>
    <article><p>Related reading.</p></article>
    """
    url = "https://labs.cosmicbytez.ca/news/test-article"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = summary
        assert "<td>Example product</td>" in extract_article_html(page, url)
        assert extract_article_html(page, "https://other.example/news/test-article") == summary


def test_extract_article_html_recovers_security_affairs_roundup_links():
    from history4feed.h4fscripts.h4f import extract_article_html

    summary = "<p>Site navigation and other unrelated content.</p>"
    body = "The article describes relevant defensive findings and provides a reference." * 5
    paragraphs = "".join(f'<p>{body} <a href="/story{i}.html">Source</a></p>' for i in range(4))
    page = f'<div class="article-details-block">{paragraphs}</div>'
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = summary
        result = extract_article_html(page, "https://securityaffairs.com/100/news/roundup.html")
        assert 'href="https://securityaffairs.com/story0.html"' in result
        assert result.count("<p>") == 4
        assert extract_article_html(page, "https://other.example/100/news/roundup.html") == summary


@pytest.mark.parametrize("path", [
    "/news-events/ics-advisories/icsa-26-335-01",
    "/news-events/ics-medical-advisories/icsma-26-335-02",
])
def test_extract_article_html_recovers_cisa_advisory_table_cells(path):
    from history4feed.h4fscripts.h4f import extract_article_html

    summary = "<p>Advisory summary.</p><table><tr><td>Product</td></tr></table>"
    table = "<table><tr><td>Product</td><td>Supported versions</td></tr></table>"
    body = f'<section class="l-full__main"><p>Advisory summary.</p>{table}</section>'
    page = f"<main>{body}</main>"
    url = f"https://www.cisa.gov{path}"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = summary
        assert table in extract_article_html(page, url)
        assert extract_article_html(page, f"https://other.example{path}") == summary
        assert extract_article_html(page, f"{url}/extra") == summary
        assert extract_article_html(f"<main>{body}{body}</main>", url) == summary
        readability.return_value.summary.return_value = table
        assert extract_article_html(page, url) == table


def test_extract_article_html_deduplicates_exact_cisa_accordion_sections():
    from history4feed.h4fscripts.h4f import extract_article_html

    repeated = '<hr><h5>Product A</h5><div><p><a href="/a">Vendor notice</a></p></div>'
    distinct = repeated.replace('href="/a"', 'href="/b"')
    wrappers = "".join(
        f'<div class="c-expandable-textbox icsa-etb"><div class="c-expandable-textbox__body2">{content}</div></div>'
        for content in (repeated, repeated + distinct)
    )
    table = "<table><tr><td>Product</td><td>Supported versions</td></tr></table>"
    page = f'<main><section class="l-full__main">{wrappers}{table}</section></main>'
    url = "https://www.cisa.gov/news-events/ics-advisories/icsa-26-295-14"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = "<p>Advisory summary.</p>"
        result = extract_article_html(page, url)
        assert readability.call_args.args[0].count('href="/a"') == 1
        assert result.count('href="https://www.cisa.gov/a"') == 1
        assert result.count('href="https://www.cisa.gov/b"') == 1
        assert table in result
        extract_article_html(page, url.replace("www.cisa.gov", "example.org"))
        assert readability.call_args.args[0].count('href="/a"') == 2


@patch("history4feed.h4fscripts.h4f.requests.Session")
def test_feed_fetch_direct_timeout_does_not_retry(mock_session, settings, dummy_url):
    from requests import ReadTimeout

    settings.HISTORY4FEED_SETTINGS = {"SCRAPFLY_APIKEY": None}
    session = mock_session.return_value
    session.get.side_effect = ReadTimeout("simulated read timeout")
    with pytest.raises(ConnectionError) as failure:
        parse_feed_from_url(dummy_url)

    assert isinstance(failure.value.__cause__, ReadTimeout)
    assert session.get.call_count == 1
    assert session.get.call_args.kwargs["timeout"] == (10, 90)


@patch("history4feed.h4fscripts.h4f.requests.Session")
def test_feed_fetch_proxy_bounds_scrape_and_blob_requests(mock_session, settings, dummy_url):
    settings.HISTORY4FEED_SETTINGS = {"SCRAPFLY_APIKEY": "fixture"}
    session = mock_session.return_value
    response = MagicMock(status_code=200)
    response.json.return_value = {"result": {
        "content": "https://example.com/feed.xml",
        "content_type": "application/rss+xml",
        "format": "blob",
        "url": dummy_url,
        "status_code": 200,
    }}
    session.get.side_effect = [response, MagicMock(content=b"<rss/>")]
    with patch("history4feed.h4fscripts.h4f.parse_feed_from_content") as parse:
        parse_feed_from_url(dummy_url)

    assert [c.kwargs["timeout"] for c in session.get.call_args_list] == [(10, 90), (10, 90)]
    parse.assert_called_once_with(b"<rss/>", dummy_url)


def test_extract_article_html_recovers_cyber_press_subheadings_for_matching_body():
    from history4feed.h4fscripts.h4f import extract_article_html

    paragraph = "<p>The article describes the affected software and its mitigations.</p>"
    summary = f"<div>{paragraph}</div>"
    body = f'<div class="td-post-content"><h2>Mitigations</h2>{paragraph}</div>'
    url = "https://cyberpress.org/example-article/"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = summary
        assert "<h2>Mitigations</h2>" in extract_article_html(body, url)
        assert extract_article_html(body + body, url) == summary
        assert extract_article_html(body.replace("affected software", "another product"), url) == summary
        assert extract_article_html(body, "https://example.org/example-article/") == summary


def test_extract_article_html_recovers_omitted_cisa_alert_paragraph():
    from history4feed.h4fscripts.h4f import extract_article_html

    summary = "".join(
        f"<p>The {topic} part of this alert includes useful background for readers of this notice.</p>"
        for topic in ("first", "second", "third")
    )
    missing = '<p>Read the <a href="/guidance">related guidance</a> for more information about this alert and next steps.</p>'
    canonical = f'<div class="c-field--name-body">{missing}</div>'
    section = f'<div class="l-full__main">{summary}{canonical}</div>'
    page = f"<main>{section}</main>"
    url = "https://www.cisa.gov/news-events/alerts/2026/10/14/example-alert"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = summary
        assert 'href="https://www.cisa.gov/guidance"' in extract_article_html(page, url)
        assert extract_article_html(page, url.replace("www.cisa.gov", "example.org")) == summary
        assert extract_article_html(page.replace(canonical, canonical * 2), url) == summary
        assert extract_article_html(page.replace(canonical, ""), url) == summary

        complete_summary = summary + missing
        readability.return_value.summary.return_value = complete_summary
        assert extract_article_html(page, url) == complete_summary


@pytest.mark.parametrize("summary", [
    "",
    '<div class="c-dhs-logo__content">Department of Homeland Security</div>',
])
def test_extract_article_html_recovers_cisa_alert_from_empty_or_logo_summary(summary):
    from history4feed.h4fscripts.h4f import extract_article_html

    prose = "<p>This notice announces newly published advisories and explains where readers can find more information.</p>"
    body = f'<div class="c-field--name-body">{prose}</div>'
    links = '<ul><li><a href="/news-events/ics-advisories/icsa-25-352-01">Advisory</a></li></ul>'
    section = f'<div class="l-full__main">{body}{links}</div>'
    page = f"<main>{section}</main>"
    url = "https://www.cisa.gov/news-events/alerts/2025/12/18/example-alert"

    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = summary
        result = extract_article_html(page, url)
        assert prose in result
        assert 'href="https://www.cisa.gov/news-events/ics-advisories/icsa-25-352-01"' in result
        for unverified_page, unverified_url in (
            (page, url.replace("www.cisa.gov", "example.org")),
            (page.replace(body, body * 2), url),
            (page.replace(prose, "<p>Short notice.</p>"), url),
        ):
            if summary:
                assert extract_article_html(unverified_page, unverified_url) == summary
            else:
                with pytest.raises(history4feedException, match="Article extraction produced an empty body"):
                    extract_article_html(unverified_page, unverified_url)

        actual_short_summary = "<p>Legitimate short description.</p>"
        readability.return_value.summary.return_value = actual_short_summary
        assert extract_article_html(page, url) == actual_short_summary


def test_extract_article_html_preserves_linked_cisa_resource_lists_for_matching_body():
    from history4feed.h4fscripts.h4f import extract_article_html

    paragraph = "<p>This guidance covers deployment and operational controls.</p>"
    links = '<ul><li><a href="/guidance">Read the related guidance</a></li></ul>'
    summary = f"<div>{paragraph}</div>"
    body = f'<div class="l-full__main">{paragraph}{links}</div>'
    page = f"<main>{body}</main>"
    url = "https://www.cisa.gov/resources-tools/resources/example-guidance"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = summary
        assert 'href="https://www.cisa.gov/guidance"' in extract_article_html(page, url)
        assert extract_article_html(f"<main>{body}{body}</main>", url) == summary
        assert extract_article_html(page.replace("deployment", "another topic"), url) == summary
        assert extract_article_html(page, url.replace("www.cisa.gov", "example.org")) == summary


def test_extract_article_html_preserves_linked_cyble_article_lists_for_matching_body():
    from history4feed.h4fscripts.h4f import extract_article_html

    paragraph = "<p>The advisory describes the issue and offers mitigations.</p>"
    links = '<ul><li><a href="/guidance">Read the vendor guidance</a></li></ul>'
    summary = f"<div>{paragraph}</div>"
    page = f'<article class="cbp-article">{paragraph}{links}</article>'
    url = "https://cyble.com/blog/example-advisory/"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = summary
        assert 'href="https://cyble.com/guidance"' in extract_article_html(page, url)
        assert extract_article_html(page + page, url) == summary
        assert extract_article_html(page.replace("the issue", "another issue"), url) == summary
        assert extract_article_html(page, url.replace("/blog/", "/other/")) == summary


def test_extract_article_html_preserves_security_boulevard_linked_references():
    from history4feed.h4fscripts.h4f import extract_article_html

    paragraph = "<p>The article describes the advisory and links to related guidance.</p>"
    summary = f"<div>{paragraph}</div>"
    linked = '<ul><li><a href="/reference">Related guidance</a></li></ul>'
    page = f'<article><aside>Share</aside><div class="article-body">{paragraph}{linked}</div></article>'
    url = "https://securityboulevard.com/2026/12/advisory-summary/"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = summary
        captured = extract_article_html(page, url)
        assert 'href="https://securityboulevard.com/reference"' in captured
        assert "Share" not in captured
        assert extract_article_html(page + page, url) == summary
        assert extract_article_html(page.replace("the advisory", "a different document"), url) == summary
        assert extract_article_html(page, url.replace("/2026/12/", "/feed/")) == summary


@pytest.mark.parametrize("prefix", ("snyk:", ""))
def test_extract_article_html_selects_current_snyk_canonical_body(prefix):
    from history4feed.h4fscripts.h4f import extract_article_html

    url = "https://snyk.io/blog/integration-announcement/"
    body = f"""
        <div class="{prefix}flex {prefix}gap-stack-spacious">
            <p>Integration documentation and configuration details.</p>
            <figure><img src="/editorial.png"><figcaption>Architecture diagram</figcaption></figure>
            <ul><li><a href="/docs">Integration guide</a></li></ul>
            <article class="{prefix}group/card">Promotional card</article>
        </div>
    """
    page = f"""
        <html><head><link rel="canonical" href="{url}"></head>
        <body><main id="main-content"><article class="{prefix}max-w-article">
            <header>Page chrome</header>{body}
        </article></main></body></html>
    """
    fallback = "<p>Generic result</p>"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = fallback
        captured = extract_article_html(page, url)
        assert 'href="https://snyk.io/docs"' in captured
        assert 'src="https://snyk.io/editorial.png"' in captured
        assert "Architecture diagram" in captured
        assert "Page chrome" not in captured
        assert "Promotional card" not in captured
        readability.assert_not_called()
        assert extract_article_html(page.replace(url, url + "unrelated"), url) == fallback
        assert extract_article_html(page.replace(body, body + body), url) == fallback
        assert extract_article_html(page, "https://example.com/blog/integration-announcement/") == fallback


def test_extract_article_html_preserves_snyk_article_resource_links():
    from history4feed.h4fscripts.h4f import extract_article_html

    paragraph = "<p>The article describes the new integration and its configuration.</p>"
    summary = f"<div>{paragraph}<h2>Resources</h2></div>"
    links = '<ul><li><p><a href="/docs">Integration guide</a></p></li></ul>'
    article = (
        '<div id="rich-text-article-example" class="txt-rich-long">'
        f"{paragraph}<h2>Resources</h2>{links}</div>"
    )
    page = f"<main><aside>Related stories</aside>{article}</main>"
    url = "https://snyk.io/blog/integration-announcement/"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = summary
        captured = extract_article_html(page, url)
        assert 'href="https://snyk.io/docs"' in captured
        assert "Related stories" not in captured
        assert extract_article_html(article + article, url) == summary
        assert extract_article_html(page.replace("its configuration", "another topic"), url) == summary
        assert extract_article_html(page.replace("rich-text-article-", "rich-text-sidebar-"), url) == summary
        assert extract_article_html(page, url.replace("/blog/", "/resources/")) == summary


def test_extract_article_html_preserves_unlinked_cyble_article_lists():
    from history4feed.h4fscripts.h4f import extract_article_html

    paragraph = "<p>The article describes the service and its deployment options.</p>"
    summary = f"<div>{paragraph}<ul><li>Starter</li></ul></div>"
    article = (
        f'<article class="cbp-article">{paragraph}'
        "<ul><li>Starter</li><li>Standard</li></ul></article>"
    )
    page = f"<main><aside>Related products</aside>{article}</main>"
    url = "https://cyble.com/blog/service-announcement/"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = summary
        capture = extract_article_html(page, url)
        assert "<li>Standard</li>" in capture
        assert "Related products" not in capture
        assert extract_article_html(article + article, url) == summary
        assert extract_article_html(page.replace("Starter", "Premium"), url) == summary
        assert extract_article_html(page.replace("deployment options", "supported integrations"), url) == summary
        assert extract_article_html(page, url.replace("cyble.com", "example.org")) == summary



def test_extract_article_html_preserves_cyble_list_when_readability_merges_items():
    paragraph = "<p>The article describes the service and its deployment options.</p>"
    summary = f"<div>{paragraph}<ul><li>Starter Standard</li></ul></div>"
    article = (
        f'<article class="cbp-article">{paragraph}'
        "<ul><li>Starter</li><li>Standard</li><li>Enterprise</li></ul></article>"
    )
    url = "https://cyble.com/blog/service-announcement/"
    with patch.object(h4f.ReadabilityDocument, "summary", return_value=summary):
        assert "<li>Enterprise</li>" in h4f.extract_article_html(article, url)
        assert h4f.extract_article_html(article.replace("Standard", "Premium"), url) == summary
        assert h4f.extract_article_html(article.replace("deployment options", "supported integrations"), url) == summary

    summary_with_link = summary.replace("Standard", '<a href="/unmatched">Standard</a>')
    with patch.object(h4f.ReadabilityDocument, "summary", return_value=summary_with_link):
        assert h4f.extract_article_html(article, url) == summary_with_link


def test_extract_article_html_recovers_truncated_brandefense_body():
    from history4feed.h4fscripts.h4f import extract_article_html

    matching = "".join(
        f"<p>Section {number} describes how the team studied the impact on its operations.</p>"
        for number in range(3)
    )
    restored = "".join(
        f"<p>Finding {number} adds detailed evidence about service restoration milestones and recovery progress.</p>"
        for number in range(10)
    )
    summary = f"<div>{matching}</div>"
    body = f'<div class="kb-native-body">{matching}{restored}<a href="/source/">Source</a></div>'
    page = f'<main class="bd-blogkit"><article><aside>Publisher sidebar</aside>{body}</article></main>'
    url = "https://brandefense.io/security-news/example-report/"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = summary
        captured = extract_article_html(page, url)
        assert "Finding 9" in captured
        assert 'href="https://brandefense.io/source/"' in captured
        assert "Publisher sidebar" not in captured
        assert extract_article_html(page.replace(body, body + body), url) == summary
        assert extract_article_html(page.replace("Section 0", "Different article"), url) == summary
        assert extract_article_html(page.replace(restored, ""), url) == summary
        assert extract_article_html(page, url.replace("/security-news/", "/other/")) == summary


def test_extract_article_html_removes_bleeping_computer_article_ads_before_readability():
    from history4feed.h4fscripts.h4f import extract_article_html

    url = "https://www.bleepingcomputer.com/news/security/example-article/"
    article = (
        '<article><div class="articleBody"><h2>Editorial section</h2>'
        '<div class="fl_ad"><h2>Advertisement heading</h2><p>Advertisement text</p></div>'
        '<div class="article-callout"><div class="article-body">'
        '<a class="article-link" href="https://vendor.example/event?utm_source=BleepingComputer'
        '&amp;utm_medium=paid_media">Paid event CTA</a></div></div>'
        '<div class="article-callout"><div class="article-body">'
        '<a class="article-link" href="https://vendor.example/report?utm_source=BleepingComputer">'
        'Editorial report link</a></div></div>'
        'Text following the advertisement.<p>More reporting.</p></div></article>'
    )
    page = '<div class="fl_ad">Outside article</div>' + article
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = "<div>Article summary.</div>"
        extract_article_html(page, url)
        cleaned = readability.call_args.args[0]
        assert "Advertisement heading" not in cleaned
        assert "Advertisement text" not in cleaned
        assert "Paid event CTA" not in cleaned
        assert "Editorial report link" in cleaned
        assert "Editorial section" in cleaned
        assert "Text following the advertisement." in cleaned
        assert "Outside article" in cleaned

        for other_page, other_url in (
            (page, url.replace("www.bleepingcomputer.com", "example.com")),
            (page, url.replace("/security/", "/technology/")),
            (article + article, url),
        ):
            extract_article_html(other_page, other_url)
            assert readability.call_args.args[0] == other_page


def test_extract_article_html_preserves_bleeping_computer_microsoft_tables():
    from lxml import html

    from history4feed.h4fscripts.h4f import extract_article_html

    url = "https://www.bleepingcomputer.com/news/microsoft/example-patch-roundup/"
    prose = "<p>These are the updates released this month.</p>"
    table = '<table><tr><td><a href="/news/microsoft/example-update/">Update</a></td></tr></table>'
    body = f'<article><div class="articleBody">{prose}{table}<div class="fl_ad">Ad text</div></div></article>'
    page = f'<aside><table><tr><td>Outside the article</td></tr></table></aside>{body}'
    summary = "<div>Flattened publisher summary</div>"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = summary
        result = html.fromstring(extract_article_html(page, url))
        assert result.xpath(".//table//td//text()") == ["Update"]
        assert result.xpath(".//table//a/@href") == [
            "https://www.bleepingcomputer.com/news/microsoft/example-update/"
        ]
        assert "These are the updates" in result.text_content()
        assert "Outside the article" not in result.text_content()
        assert "Ad text" not in result.text_content()
        readability.assert_not_called()

        for fallback_page, fallback_url in (
            (page.replace(table, ""), url),
            (page.replace(prose, ""), url),
            (body + body, url),
            (page, url.replace("/microsoft/", "/security/")),
            (page, url.replace("www.bleepingcomputer.com", "example.com")),
        ):
            assert extract_article_html(fallback_page, fallback_url) == summary


def test_extract_article_html_restores_security_boulevard_table_with_matching_prose():
    from lxml import html

    from history4feed.h4fscripts.h4f import extract_article_html

    url = "https://securityboulevard.com/2026/12/editorial-table/"
    summary = "<div><p>The editorial findings are shown below.</p><p>End of report.</p></div>"
    body = (
        '<article><div class="article-body"><p>The editorial findings are shown below.</p>'
        '<table onclick="alert(1)"><thead><tr><th>Year</th></tr></thead>'
        '<tbody><tr><td><a href="/reports/">2027</a></td></tr></tbody></table>'
        '<p>End of report.</p></div></article>'
    )
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = summary
        captured = html.fragment_fromstring(extract_article_html(body, url))
        assert captured.xpath(".//th/text()") == ["Year"]
        assert captured.xpath(".//td/a/@href") == ["https://securityboulevard.com/reports/"]
        assert captured.xpath(".//table/@onclick") == []

        for other_body, other_url in (
            (body.replace("End of report.", "Different ending."), url),
            (body + body, url),
            (body, url.replace("securityboulevard.com", "example.org")),
        ):
            assert extract_article_html(other_body, other_url) == summary

        complete = '<div><p>The editorial findings are shown below.</p><table><tr><td>2027</td></tr></table><p>End of report.</p></div>'
        readability.return_value.summary.return_value = complete
        assert extract_article_html(body, url) == complete


def test_extract_article_html_restores_ordered_security_boulevard_list():
    from lxml import html

    from history4feed.h4fscripts.h4f import extract_article_html

    url = "https://securityboulevard.com/2026/12/editorial-list/"
    intro = "<p>The operations team published its assessment below.</p>"
    conclusion = '<p>See the <a href="/report/">published report</a> for context.</p>'
    editorial_list = "<ol><li>First recommendation.</li><li>Second recommendation.</li></ol>"
    article = f'<article><div class="article-body">{intro}<h3>Recommendations</h3>{editorial_list}{conclusion}</div></article>'
    summary = f"<div>{intro}{conclusion}</div>"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = summary
        capture = html.fragment_fromstring(extract_article_html(article, url))
        assert capture.xpath(".//li/text()") == ["First recommendation.", "Second recommendation."]
        assert capture.xpath(".//p/a/@href") == ["https://securityboulevard.com/report/"]

        for other_article, other_url in (
            (article.replace("published its assessment", "updated its assessment"), url),
            (article.replace('href="/report/"', 'href="/different/"'), url),
            (article + article, url),
            (article, url.replace("securityboulevard.com", "example.org")),
        ):
            assert extract_article_html(other_article, other_url) == summary


def test_cyberpress_preserves_editorial_blocks_only_for_a_matching_summary():
    from history4feed.h4fscripts.h4f import extract_article_html

    paragraphs = "".join(
        f"<p>Paragraph {index} provides enough relevant editorial text to identify the article body.</p>"
        for index in range(3)
    )
    structure = "<h4>Affected releases and remediation</h4><figcaption>Release notes</figcaption>"
    page = (
        '<html><body><aside>Site navigation</aside>'
        f'<div class="td-post-content">{paragraphs}{structure}</div></body></html>'
    )
    summary = f"<div>{paragraphs}</div>"
    url = "https://cyberpress.org/sample-advisory/"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = summary
        captured = extract_article_html(page, url)
        assert structure in captured
        assert "Site navigation" not in captured
        assert extract_article_html(page, "https://example.org/sample-advisory/") == summary

        unrelated = "<div><p>Unrelated material from a different article should remain on the generic parser path.</p></div>"
        readability.return_value.summary.return_value = unrelated
        assert extract_article_html(page, url) == unrelated


def test_extract_article_html_recovers_snyk_editorial_content_without_losing_captured_text():
    from history4feed.h4fscripts.h4f import extract_article_html

    intro = '<p>Read the <a href="/guide">configuration guide</a>.</p>'
    ending = '<p>Review the deployment requirements.</p>'
    omitted = '<ul><li>Check the platform prerequisites.</li></ul>'
    summary = f"<div>{intro}{ending}</div>"
    article = f'<div id="rich-text-article-example" class="txt-rich-long">{intro}{omitted}{ending}</div>'
    url = "https://snyk.io/blog/integration-announcement/"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = summary
        assert omitted in extract_article_html(article, url)
        assert extract_article_html(article.replace("/guide", "/homepage"), url) == summary
        assert extract_article_html(article.replace("deployment", "upgrade"), url) == summary
        assert extract_article_html(article.replace(omitted, ""), url) == summary


def test_extract_article_html_recovers_zdnet_editorial_content_from_single_article():
    from history4feed.h4fscripts.h4f import extract_article_html

    intro = '<p>Read the <a href="/guide">configuration guide</a>.</p>'
    ending = '<p>Review the deployment requirements.</p>'
    omitted = '<ul><li>Check the platform prerequisites.</li></ul>'
    control = '<span class="zd-best-list-precap__expand-toggle-text">Expand Pros &amp; Cons</span>'
    summary = f"<div>{intro}{control}{ending}</div>"
    body = f'<div class="entry-content">{intro}{omitted}{ending}</div>'
    page = f"<article>{body}</article>"
    url = "https://www.zdnet.com/article/example-device-review/"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = summary
        assert omitted in extract_article_html(page, url)
        assert extract_article_html(page + page, url) == summary
        assert extract_article_html(page.replace("deployment", "upgrade"), url) == summary
        assert extract_article_html(page.replace("/guide", "/homepage"), url) == summary
        assert extract_article_html(page, url.replace("/article/", "/other/")) == summary


def test_extract_article_html_preserves_chainguard_headings():
    from history4feed.h4fscripts.h4f import extract_article_html

    url = "https://www.chainguard.dev/unchained/an-example-article"
    paragraphs = "".join(
        f"<p>Paragraph {i} contains enough distinct article words for a stable comparison fixture.</p>"
        for i in range(3)
    )
    heading = "<h2>Published section heading</h2>"
    body = f"<div class='richtext'>{heading}{paragraphs}</div>"
    page = f"<main>{body}</main>"
    summary = f"<div>{paragraphs}</div>"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = summary
        assert heading in extract_article_html(page, url)
        assert extract_article_html(f"<main>{body}{body}</main>", url) == summary
        assert extract_article_html(page, url.replace("/unchained/", "/about/")) == summary
        assert extract_article_html(page, url.replace("www.chainguard.dev", "example.org")) == summary
        assert extract_article_html(page.replace("distinct article", "changed source"), url) == summary
        assert extract_article_html(page.replace(heading, ""), url) == summary


def test_extract_article_html_restores_chainguard_images_on_matching_text():
    from history4feed.h4fscripts.h4f import extract_article_html

    url = "https://www.chainguard.dev/unchained/an-example-article"
    paragraphs = "".join(
        f"<p>Paragraph {i} contains enough distinct article words for a stable comparison fixture.</p>"
        for i in range(3)
    )
    image = '<img src="/_next/image?url=chart" alt="Article chart">'
    body = f'<div class="richtext">{paragraphs}{image}</div>'
    page = f'<main>{body}<img src="/promotion.png"></main>'
    summary = f"<div>{paragraphs}</div>"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = summary
        result = extract_article_html(page, url)
        assert 'src="https://www.chainguard.dev/_next/image?url=chart"' in result
        assert "Article chart" in result
        assert "/promotion.png" not in result
        assert extract_article_html(page.replace("distinct article", "changed source"), url) == summary
        assert extract_article_html(f"<main>{body}{body}</main>", url) == summary
        readability.return_value.summary.return_value = f'<div>{paragraphs}<img src="/other.png"></div>'
        assert extract_article_html(page, url) == readability.return_value.summary.return_value


def test_extract_article_html_restores_chainguard_article_link_list():
    from history4feed.h4fscripts.h4f import extract_article_html

    url = "https://www.chainguard.dev/unchained/container-migration-guide"
    paragraphs = "".join(
        f"<p>Paragraph {i} contains enough distinct article words for a stable comparison fixture.</p>"
        for i in range(3)
    )
    links = '<ul><li><p><a href="/guide">Distribution guide</a></p></li></ul>'
    body = f'<div class="richtext">{paragraphs}{links}</div>'
    summary = f"<div>{paragraphs}</div>"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = summary
        result = extract_article_html(f"<main>{body}</main>", url)
        assert '<a href="https://www.chainguard.dev/guide">Distribution guide</a>' in result
        assert extract_article_html(f"<main>{body}{body}</main>", url) == summary
        assert extract_article_html(body.replace("distinct article", "changed source"), url) == summary
        assert extract_article_html(body, url.replace("/unchained/", "/about/")) == summary


def test_extract_article_html_recovers_cert_polska_advisory_body():
    from history4feed.h4fscripts.h4f import extract_article_html, history4feedException

    url = "https://cert.pl/en/posts/2025/10/CVE-2025-9313/"
    body = (
        '<div class="main cell entry"><div class="cve-metadata">'
        '<table><tr><td>Identifier</td><td>CVE-2025-9313</td></tr></table></div>'
        '<h2>Summary</h2><p>The vendor released an update for affected users.</p></div>'
    )
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = "<html><body></body></html>"
        output = extract_article_html(f"<main>{body}</main>", url)
        assert "<td>CVE-2025-9313</td>" in output
        assert "<h2>Summary</h2>" in output
        assert "The vendor released an update" in output
        for invalid_body, invalid_url in (
            (body + body, url),
            (body.replace("CVE-2025-9313", "CVE-2025-9999"), url),
            (body, url.replace("cert.pl", "example.org")),
        ):
            with pytest.raises(history4feedException, match="empty body"):
                extract_article_html(f"<main>{invalid_body}</main>", invalid_url)


def test_extract_article_html_recovers_threatpost_from_short_summary():
    from history4feed.h4fscripts.h4f import extract_article_html

    url = "https://threatpost.com/example-publisher-article/180448/"
    summary = "<div><h3>Notice</h3><p>Publisher notice without the article body.</p></div>"
    text = "This editorial paragraph contains source evidence for the publisher recovery fixture. " * 5
    heading = "<h2>Article details</h2>"
    body = (
        f"<article class='c-article'><div class='c-article__content js-reading-content'>"
        f"{heading}<p>{text}<a href='/source/'>Source</a></p>"
        f"<p>{text}</p><p>{text}</p></div></article>"
    )

    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = summary
        result = extract_article_html(body, url)
        assert heading in result and 'href="https://threatpost.com/source/"' in result
        assert extract_article_html(body + body, url) == summary
        assert extract_article_html(body, url.replace("threatpost.com", "example.org")) == summary
        assert extract_article_html(body, "https://threatpost.com/feed/") == summary
        assert extract_article_html(body.replace(text, "Short teaser."), url) == summary
        readability.return_value.summary.return_value = f"<div><p>{text * 2}</p></div>"
        assert extract_article_html(body, url) == readability.return_value.summary.return_value


@pytest.mark.parametrize(
    "host, path, unsupported_path, article_class",
    [
        ("threatlabs.netskope.com", "/blog/2026/05/example-article/", "/blog/2026/13/example-article/", "max-w-4xl"),
        ("cyble.com", "/blog/example-article/", "/news/example-article/", "cbp-article"),
    ],
)
def test_recovers_missing_article_table_with_matching_prose(host, path, unsupported_path, article_class):
    from history4feed.h4fscripts.h4f import extract_article_html

    url = f"https://{host}{path}"
    paragraphs = "".join(
        f"<p>Editorial paragraph {i} describes matching publisher content and includes a reference.</p>"
        for i in range(6)
    )
    table = '<table><tr><td><a href="/reference">Table entry</a></td></tr></table>'
    body = f"<article class='{article_class}'>{paragraphs}{table}</article>"
    page = f"<main>{body}</main>"
    summary = f"<div>{paragraphs}</div>"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = summary
        assert f'<a href="https://{host}/reference">Table entry</a>' in extract_article_html(page, url)
        assert extract_article_html(page.replace("matching", "different"), url) == summary
        assert extract_article_html(f"<main>{body}{body}</main>", url) == summary
        assert extract_article_html(page, f"https://{host}{unsupported_path}") == summary
        assert extract_article_html(page, f"https://example.org{path}") == summary
        assert extract_article_html(page.replace(table, ""), url) == summary


def test_cyble_recovers_list_when_summary_retains_consent_prompt():
    from history4feed.h4fscripts.h4f import extract_article_html

    url = "https://cyble.com/blog/example-article/"
    prose = "".join(f"<p>Editorial paragraph {i} supplies coherent context for the source article.</p>" for i in range(6))
    article_list = "<ul><li>First item</li></ul>"
    consent = "<p><a>Click here</a> to accept Advertising cookies and load this content</p>"
    page = f"<article class='cbp-article'>{prose}{article_list}</article>"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        summary = f"<div>{prose}{consent}</div>"
        readability.return_value.summary.return_value = summary
        assert article_list in extract_article_html(page, url)
        assert consent not in extract_article_html(page, url)
        assert extract_article_html(page.replace("coherent", "different"), url) == summary
        assert extract_article_html(page, url.replace("/blog/", "/news/")) == summary
        nonconsent = summary.replace("load this content", "receive additional updates")
        readability.return_value.summary.return_value = nonconsent
        assert extract_article_html(page, url) == nonconsent


@pytest.mark.parametrize(
    "path, matches, duplicate, restores",
    [
        ("/labs/articles/example-article", True, False, True),
        ("/labs/articles/example--article", True, False, True),
        ("/labs/articles/threat-intelligence/example-article", True, False, True),
        ("/labs/articles/example-article", False, False, False),
        ("/labs/articles/example-article", True, True, False),
        ("/resources/example-article", True, False, False),
    ],
)
def test_extract_article_html_recovers_f5_table(path, matches, duplicate, restores):
    paragraphs = "".join(
        f"<p>Paragraph {index} provides a separate observation for our article fixture with enough words.</p>"
        for index in range(3)
    )
    body = (
        '<div id="custom-portable-text-rich-text" class="article-portable-text">'
        f'{paragraphs}<table><tr><td><a href="/labs/reference">Evidence</a></td></tr></table></div>'
    )
    page = f"<main><article>{body}{body if duplicate else ''}</article></main>"
    summary = f"<article>{paragraphs if matches else '<p>Unrelated capture.</p>'}</article>"
    with patch.object(h4f.ReadabilityDocument, "summary", return_value=summary):
        result = h4f.extract_article_html(page, f"https://www.f5.com{path}")
    if restores:
        assert "<td>" in result
        assert 'href="https://www.f5.com/labs/reference"' in result
    else:
        assert result == summary


@pytest.mark.parametrize("case", ["restore", "unrelated", "duplicate", "already_present"])
def test_extract_article_html_restores_f5_action_callout(case):
    paragraphs = "".join(
        f"<p>Article paragraph {index} describes a separate observation with enough words for matching.</p>"
        for index in range(4)
    )
    actions = (
        '<aside id="article-actions-section"><ul><li>'
        'Review the recorded security events and report unexpected changes to the incident response team.'
        '</li></ul></aside>'
    )
    sidebar = '<aside id="related-resources"><p>Unrelated resource listing.</p></aside>'
    page = (
        '<main><article><div id="custom-portable-text-rich-text" class="article-portable-text">'
        f"{paragraphs}</div>{actions}{actions if case == 'duplicate' else ''}{sidebar}</article></main>"
    )
    summary = f"<article>{paragraphs}</article>"
    if case == "unrelated":
        summary = "<article><p>Unrelated capture.</p></article>"
    elif case == "already_present":
        summary = f"<article>{paragraphs}{actions}</article>"
    with patch.object(h4f.ReadabilityDocument, "summary", return_value=summary):
        result = h4f.extract_article_html(page, "https://www.f5.com/labs/articles/example-article")
    if case == "restore":
        assert "incident response team" in result
        assert "Unrelated resource listing" not in result
    else:
        assert result == summary


@pytest.mark.parametrize("list_missing", [True, False])
def test_extract_article_html_f5_list_ignores_footnote_markers_for_matching(list_missing):
    paragraphs = [
        f"<p>Article paragraph {index} describes a separate observation with enough words for body matching.</p>"
        for index in range(4)
    ]
    source_paragraphs = "".join(
        paragraph.replace("</p>", f'<a href="#article-footnote_{index}"><sup>{index}</sup></a></p>')
        for index, paragraph in enumerate(paragraphs)
    )
    lessons = "<ul><li>These lessons contain enough substantive source text to justify restoring the missing article list.</li></ul>"
    page = (
        '<main><article><div id="custom-portable-text-rich-text" class="article-portable-text">'
        f"{source_paragraphs}{lessons}</div></article></main>"
    )
    summary = f"<article>{''.join(paragraphs)}{'' if list_missing else lessons}</article>"
    with patch.object(h4f.ReadabilityDocument, "summary", return_value=summary):
        result = h4f.extract_article_html(page, "https://www.f5.com/labs/articles/example-article")
    if list_missing:
        assert lessons in result
        assert "<sup>1</sup>" in result
    else:
        assert result == summary


@pytest.mark.parametrize(
    "link, request_url",
    [
        (
            "https://www.f5.com/labs/labs/articles/example--article/?campaign=rss",
            "https://www.f5.com/labs/articles/example--article/?campaign=rss",
        ),
        (
            "https://www.f5.com/labs/articles/example-article",
            "https://www.f5.com/labs/articles/example-article",
        ),
        (
            "https://example.com/labs/labs/articles/example-article",
            "https://example.com/labs/labs/articles/example-article",
        ),
        (
            "https://www.f5.com/labs/labs/resources/example-article",
            "https://www.f5.com/labs/labs/resources/example-article",
        ),
    ],
)
def test_get_full_text_corrects_duplicate_f5_labs_path_only_for_article(link, request_url):
    page = b"<article><p>Publisher article</p></article>"
    with (
        patch.object(h4f, "fetch_page_with_retries", return_value=(page, "text/html", request_url)) as fetch,
        patch.object(h4f, "extract_article_html", return_value=page.decode()) as extract,
    ):
        assert h4f.get_full_text(link, use_scrapfly_asp=True) == (page.decode(), "text/html")
    fetch.assert_called_once_with(request_url, use_scrapfly_asp=True)
    extract.assert_called_once_with(page.decode(), request_url)


def test_reviewed_archive_uses_fixed_snapshot_and_original_publisher_url():
    link = "https://publisher.example/articles/example"
    timestamp = "20261202075031"
    page = b"<article><p>Reviewed historical article</p></article>"
    with (
        patch.object(h4f.requests, "get") as get,
        patch.object(h4f, "extract_article_html", return_value=page.decode()) as extract,
        patch.object(h4f, "publisher_og_image", return_value=None) as preview,
    ):
        response = get.return_value.__enter__.return_value
        response.status_code = 200
        response.headers = {"Content-Type": "text/html"}
        response.iter_content.return_value = [page]
        assert h4f.get_reviewed_archive_text(link, timestamp) == (page.decode(), "text/html", None)

    get.assert_called_once_with(
        f"https://web.archive.org/web/{timestamp}id_/{link}",
        timeout=(3, 10),
        allow_redirects=False,
        stream=True,
    )
    extract.assert_called_once_with(page.decode(), link)
    preview.assert_called_once_with(page, link)


def test_reviewed_archive_refuses_a_redirect():
    with patch.object(h4f.requests, "get") as get:
        response = get.return_value.__enter__.return_value
        response.status_code = 302
        with pytest.raises(h4f.HTTPFetchError):
            h4f.get_reviewed_archive_text("https://publisher.example/article", "20261202075031")
        response.iter_content.assert_not_called()


def test_reviewed_archive_preserves_pdf_from_extensionless_publisher_url():
    from base64 import b64decode

    from lxml import html

    article = b"%PDF-1.7\nExample source report\n%%EOF\n"
    with patch.object(h4f.requests, "get") as get, patch.object(h4f, "extract_article_html") as extract:
        response = get.return_value.__enter__.return_value
        response.status_code = 200
        response.headers = {"Content-Type": "application/pdf; charset=binary"}
        response.iter_content.return_value = [article[:8], article[8:]]
        capture, content_type, image = h4f.get_reviewed_archive_text(
            "https://publisher.example/articles/report", "20261202075031"
        )
    assert content_type == "application/pdf"
    assert image is None
    assert b64decode(html.fromstring(capture).xpath('//body[@id="readabilityBody"]/text()')[0]) == article
    extract.assert_not_called()


def test_reviewed_archive_rejects_an_invalid_pdf_response():
    with patch.object(h4f.requests, "get") as get:
        response = get.return_value.__enter__.return_value
        response.status_code = 200
        response.headers = {"Content-Type": "application/pdf"}
        response.iter_content.return_value = [b"<html>Unavailable</html>"]
        with pytest.raises(ValueError, match="PDF header or end marker"):
            h4f.get_reviewed_archive_text("https://publisher.example/articles/report", "20261202075031")


def test_extract_article_html_recovers_netcraft_framer_body_when_summary_is_empty():
    from history4feed.h4fscripts.h4f import extract_article_html

    paragraph = "Netcraft retained this historical report on the acquisition. " * 5
    page = f'''<html><body><main><section data-framer-name="Content">
        <div data-framer-name="Container"><div data-framer-name="Content">
            <div data-framer-component-type="RichTextContainer">
                <p>{paragraph}</p><p>{paragraph}<a href="/related">Source</a></p>
            </div>
        </div><div data-framer-name="Related"><p>Related posts</p></div></div>
    </section></main></body></html>'''
    empty = "<div></div>"

    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = empty
        result = extract_article_html(page, "https://www.netcraft.com/blog/example-report")
        assert paragraph in result
        assert 'href="https://www.netcraft.com/related"' in result
        assert "Related posts" not in result
        with pytest.raises(history4feedException, match="empty body"):
            extract_article_html(page, "https://example.org/blog/example-report")


def test_extract_article_html_preserves_missing_netcraft_self_linked_section_heading():
    paragraphs = [
        f"Section {i} contains the substantive publisher article content and a supporting explanation."
        for i in range(6)
    ]
    intro = "".join(f"<p>{text}</p>" for text in paragraphs[:3])
    middle = "".join(f"<p>{text}</p>" for text in paragraphs[3:])
    heading = '<h2 id="article-section"><a href="#article-section">A separate section</a></h2>'
    page = f"""
    <main><section data-framer-name="Content">
      <div data-framer-name="Container"><div data-framer-name="Content">
        <div data-framer-component-type="RichTextContainer">
          {intro}{heading}{middle}<script>untrusted()</script>
        </div>
      </div><aside>Related posts</aside></div>
    </section></main>
    """
    url = "https://www.netcraft.com/blog/example-report"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = intro + middle
        capture = h4f.extract_article_html(page, url)
        assert capture.index(paragraphs[2]) < capture.index("A separate section") < capture.index(paragraphs[3])
        assert "Related posts" not in capture and "untrusted()" not in capture
        assert h4f.extract_article_html(page, "https://netcraft.example/blog/example-report") == intro + middle
        assert h4f.extract_article_html(page.replace('href="#article-section"', 'href="#elsewhere"'), url) == intro + middle
        readability.return_value.summary.return_value = intro
        assert h4f.extract_article_html(page, url) == intro
        readability.return_value.summary.return_value = intro + heading + middle
        assert h4f.extract_article_html(page, url) == intro + heading + middle

        faq = '<div data-framer-component-type="RichTextContainer"><h3>FAQs</h3><p>A publisher answer.</p></div>'
        page_with_faq = page.replace('</div><aside>', faq + '</div><aside>')
        readability.return_value.summary.return_value = intro + middle
        capture = h4f.extract_article_html(page_with_faq, url)
        assert capture.index("A separate section") < capture.index("A publisher answer.")
        unrelated = page_with_faq.replace("<h3>FAQs</h3>", "<h3>Related posts</h3>")
        assert h4f.extract_article_html(unrelated, url) == intro + middle


def test_extract_article_html_preserves_cio_dive_deck_only_when_missing():
    from history4feed.h4fscripts.h4f import extract_article_html

    deck = "The subtitle provides related context."
    page = f'<article class="brief"><div class="article-title-wrapper"><p>{deck}</p></div></article>'
    body = '<p>' + 'Publisher article body text. ' * 20 + '</p>'
    url = "https://www.ciodive.com/news/example-report/123456/"
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = body
        assert extract_article_html(page, url) == f"<p>{deck}</p>" + body
        assert extract_article_html(page, "https://example.org/news/example-report/123456/") == body
        contains_deck = f"<p>{deck}</p>" + body
        readability.return_value.summary.return_value = contains_deck
        assert extract_article_html(page, url) == contains_deck


def test_extract_article_html_removes_esentire_blog_promotions_only():
    from history4feed.h4fscripts.h4f import extract_article_html

    page = """
    <html><body><div class="BlogBodyV2__ContentLeft">
      <p>Publisher article body.</p><table><tr><td>Publisher data cell</td></tr></table>
      <div class="BlogBodyV2__GetStarted"><p>Sales promotion.</p></div>
      <div class="BlogAuthorV2"><p>Author biography.</p></div>
    </div></body></html>
    """
    with patch("history4feed.h4fscripts.h4f.ReadabilityDocument") as readability:
        readability.return_value.summary.return_value = "<p>" + "Article text. " * 40 + "</p>"
        extract_article_html(page, "https://www.esentire.com/blog/example-report")
        cleaned = readability.call_args.args[0]
        assert "Publisher article body." in cleaned and "Publisher data cell" in cleaned
        assert "Sales promotion." not in cleaned and "Author biography." not in cleaned
        extract_article_html(page, "https://example.org/blog/example-report")
        assert readability.call_args.args[0] == page


@pytest.mark.parametrize("status,content_type,expected_error", [
    (302, "text/html", h4f.HTTPFetchError),
    (200, "application/json", h4f.history4feedException),
])
def test_reviewed_syndicated_article_rejects_redirects_and_non_html(status, content_type, expected_error):
    original = next(iter(h4f._REVIEWED_SYNDICATED_SOURCES))
    with patch.object(h4f.requests, "get") as get:
        response = get.return_value.__enter__.return_value
        response.status_code = status
        response.headers = {"Content-Type": content_type}
        with pytest.raises(expected_error):
            h4f.get_reviewed_syndicated_text(original)
        response.iter_content.assert_not_called()


def test_reviewed_syndicated_article_fetches_only_exact_publisher_pair():
    (original, publisher), = h4f._REVIEWED_SYNDICATED_SOURCES.items()
    page = b"<article><p>Reviewed public publisher article.</p></article>"
    with patch.object(h4f.requests, "get") as get:
        assert h4f.get_reviewed_syndicated_text(original + "?different") is None
        get.assert_not_called()
        response = get.return_value.__enter__.return_value
        response.status_code = 200
        response.headers = {"Content-Type": "text/html; charset=utf-8"}
        response.iter_content.return_value = [page]
        assert "Reviewed public publisher article." in h4f.get_reviewed_syndicated_text(original)[0]
        get.assert_called_once_with(publisher, timeout=(3, 10), allow_redirects=False, stream=True)


def test_reviewed_syndicated_pdf_requires_exact_url_and_reviewed_bytes():
    (original, (publisher, _, _)), = h4f._REVIEWED_SYNDICATED_PDFS.items()
    body = b"%PDF-1.7\nreviewed report\n%%EOF"
    source = (publisher, len(body), h4f.sha256(body).hexdigest())
    with patch.dict(h4f._REVIEWED_SYNDICATED_PDFS, {original: source}):
        with patch.object(h4f.requests, "get") as get:
            assert h4f.get_reviewed_syndicated_text(original + "?different") is None
            get.assert_not_called()
            response = get.return_value.__enter__.return_value
            response.status_code = 200
            response.headers = {"Content-Type": "application/pdf; charset=binary"}
            response.iter_content.return_value = [body[:9], body[9:]]
            payload = h4f.b64encode(body).decode("ascii")
            assert h4f.get_reviewed_syndicated_text(original) == (
                f'<html><body id="readabilityBody">{payload}</body></html>', "application/pdf", None
            )
            get.assert_called_once_with(publisher, timeout=(3, 10), allow_redirects=False, stream=True)

            response.iter_content.return_value = [body.replace(b"reviewed", b"modified")]
            with pytest.raises(h4f.history4feedException, match="differs from the approved file"):
                h4f.get_reviewed_syndicated_text(original)
            response.iter_content.return_value = [body + b"oversized"]
            with pytest.raises(h4f.history4feedException, match="exceeds the size limit"):
                h4f.get_reviewed_syndicated_text(original)


@pytest.mark.parametrize("canonical, copies, matched", [
    ("cve-2025-20188", 1, True),
    ("another-article", 1, False),
    ("cve-2025-20188", 2, False),
])
def test_horizon3_advisory_requires_unique_matching_body(canonical, copies, matched):
    base = "https://horizon3.ai/attack-research/vulnerabilities/"
    article = (
        '<div class="brxe-post-content"><h2>Advisory</h2>'
        '<p class="wp-block-paragraph">Affected systems</p>'
        '<ul><li><a href="/reference">Vendor guidance</a></li></ul></div>'
    )
    page = (
        f'<html><head><link rel="canonical" href="{base}{canonical}/"></head>'
        f'<body><main><h1>Notice</h1>{article * copies}'
        '<div><p>Get a demo</p></div></main></body></html>'
    )
    with patch.object(h4f, "ReadabilityDocument") as reader:
        reader.return_value.summary.return_value = "<div><p>Fallback</p></div>"
        result = h4f.extract_article_html(page, base + "cve-2025-20188/")
    if matched:
        assert "Affected systems" in result
        assert "https://horizon3.ai/reference" in result
        assert "Get a demo" not in result
    else:
        assert "Fallback" in result


def test_extract_article_html_keeps_ibm_interview_questions_answers_and_editorial_media():
    url = "https://www.ibm.com/think/x-force/cyber-frontlines-greg-tkaczyk"
    source = f"""
    <html><head><link rel="canonical" href="{url}"></head><body>
      <main>
        <div class="body-article-8"><div class="cmp-container">
          <div class="author-byline">Duplicate outer byline</div>
          <div class="rich-text text"><p>Introduction to the interview.</p></div>
          <div class="image-dm image">
            <img src="/portrait.jpg" alt="Interview portrait"
                 srcset="data:image/gif;base64,R0lGODlhAQABAAAAACH5BAEKAAEALAAAAAABAAEAAAICTAEAOw==">
          </div>
          <div class="standalone-title enhanced-title"><h2>What is your role?</h2></div>
          <div class="rich-text text"><p>I help teams prepare for incidents.</p></div>
          <div class="article-content-slot"><p>Unrelated promotion.</p></div>
          <div class="link button"><a href="/think/x-force/cyber-frontlines-next">Next interview</a></div>
          <div class="share-module">Link copied</div>
        </div></div>
      </main>
    </body></html>
    """
    result = h4f.html.fromstring(h4f.extract_article_html(source, url))

    assert result.xpath(".//h2/text()") == ["What is your role?"]
    assert result.xpath(".//p/text()") == ["Introduction to the interview.",
                                          "I help teams prepare for incidents."]
    assert result.xpath(".//img/@src") == ["https://www.ibm.com/portrait.jpg"]
    assert result.xpath(".//a/@href") == ["https://www.ibm.com/think/x-force/cyber-frontlines-next"]
    assert "Duplicate outer byline" not in result.text_content()
    assert "Link copied" not in result.text_content()


@pytest.mark.parametrize("canonical,question", [
    ("https://www.ibm.com/think/x-force/different-article", "<h2>What is your role?</h2>"),
    ("https://www.ibm.com/think/x-force/cyber-frontlines-norman-dorsch", ""),
])
def test_extract_article_html_rejects_unverified_ibm_interview_capture(canonical, question):
    url = "https://www.ibm.com/think/x-force/cyber-frontlines-norman-dorsch"
    source = f"""
    <html><head><link rel="canonical" href="{canonical}"></head><body>
      <div class="body-article-8"><div class="cmp-container">
        <div class="standalone-title enhanced-title">{question}</div>
        <div class="rich-text text"><p>Saved content.</p></div>
      </div></div>
    </body></html>
    """
    with pytest.raises(h4f.history4feedException, match="IBM interview capture"):
        h4f.extract_article_html(source, url)
