from copy import deepcopy
import json
from unittest import TestCase
from unittest.mock import Mock, patch

from lxml import html

from history4feed.h4fscripts import wordfence


ARTICLE = "https://www.wordfence.com/blog/2026/11/example-article/"
PUBLISHED = {
    "link": ARTICLE,
    "status": "publish",
    "title": {"rendered": "Example &amp; article"},
    "content": {
        "protected": False,
        "rendered": '<p>Publisher text.</p><figure><img src="/blog/chart.png" onload="bad()"><figcaption>Caption</figcaption></figure><script>bad()</script>',
    },
}


def response(posts, *, status=200):
    result = Mock()
    result.__enter__ = Mock(return_value=result)
    result.__exit__ = Mock(return_value=False)
    result.status_code = status
    result.headers = {"Content-Type": "application/json; charset=UTF-8"}
    result.iter_content.return_value = [json.dumps(posts).encode()]
    return result


class WordfenceHistoricalArticleTest(TestCase):
    @patch.object(wordfence.requests, "get")
    def test_preserves_article_and_figure_from_public_canonical_post(self, get):
        get.return_value = response([PUBLISHED])
        content, mime, image = wordfence.fetch_historical_article(ARTICLE)
        document = html.fromstring(content)
        self.assertEqual(mime, "text/html")
        self.assertIsNone(image)
        self.assertEqual(document.xpath("./h1/text()"), ["Example & article"])
        self.assertEqual(document.xpath(".//img/@src"), ["https://www.wordfence.com/blog/chart.png"])
        self.assertEqual(document.xpath(".//figcaption/text()"), ["Caption"])
        self.assertFalse(document.xpath(".//script | .//@onload"))
        get.assert_called_once_with(
            wordfence.POSTS_URL,
            params={"slug": "example-article", "per_page": 2, "_fields": "link,status,title,content"},
            allow_redirects=False, stream=True, timeout=(3, 6),
        )

    @patch.object(wordfence.requests, "get")
    def test_refuses_wrong_canonical_dates_private_posts_or_ambiguous_results(self, get):
        wrong_date = {**PUBLISHED, "link": ARTICLE.replace("/11/", "/10/")}
        protected = deepcopy(PUBLISHED)
        protected["content"]["protected"] = True
        for results in ([wrong_date], [protected], [PUBLISHED, PUBLISHED]):
            with self.subTest(results=results):
                get.return_value = response(results)
                self.assertIsNone(wordfence.fetch_historical_article(ARTICLE))

    @patch.object(wordfence.requests, "get")
    def test_does_not_follow_redirects_or_use_unbounded_responses(self, get):
        get.return_value = response([PUBLISHED], status=302)
        self.assertIsNone(wordfence.fetch_historical_article(ARTICLE))
        get.return_value = response([PUBLISHED])
        get.return_value.iter_content.return_value = [b"x" * (wordfence.MAX_RESPONSE_BYTES + 1)]
        self.assertIsNone(wordfence.fetch_historical_article(ARTICLE))

    @patch.object(wordfence.requests, "get")
    def test_larger_quarterly_report_limit_is_scoped_to_its_canonical_path(self, get):
        url = "https://www.wordfence.com/blog/2026/12/quarterly-wordpress-threat-intelligence-report-q3-2026/"
        report = deepcopy(PUBLISHED)
        report["link"] = url
        report["content"]["rendered"] = "<p>" + "Publisher text. " * 128_000 + "</p>"
        payload = json.dumps([report]).encode()
        self.assertGreater(len(payload), wordfence.MAX_RESPONSE_BYTES)
        get.return_value = response([report])
        self.assertIsNotNone(wordfence.fetch_historical_article(url))

        report["link"] = ARTICLE
        get.return_value = response([report])
        self.assertIsNone(wordfence.fetch_historical_article(ARTICLE))

        get.return_value.iter_content.return_value = [b"x" * 2_200_001]
        self.assertIsNone(wordfence.fetch_historical_article(url))

    @patch.object(wordfence.requests, "get")
    def test_other_sites_and_non_article_urls_use_the_regular_fetch_path(self, get):
        for url in ("https://www.wordfence.com/blog/", ARTICLE + "?other=1",
                    ARTICLE.replace("www.wordfence.com", "wordfence.example")):
            self.assertIsNone(wordfence.fetch_historical_article(url))
        get.assert_not_called()
