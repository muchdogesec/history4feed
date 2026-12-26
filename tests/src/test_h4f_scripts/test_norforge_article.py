from unittest.mock import patch

import pytest
from lxml import html

from history4feed.h4fscripts.h4f import extract_article_html, history4feedException


ARTICLE_URL = "https://norforge.com/blog/maintenance-review"


def make_page(canonical=ARTICLE_URL):
    paragraph = "The maintenance team reviewed the schedule and confirmed the expected service behavior. " * 12
    return (
        f'<html><head><link rel="canonical" href="{canonical}"></head><body><main>'
        '<h1>Maintenance review</h1><article class="nf-post">'
        f'<section class="nf-post-section"><h2>Results</h2><p>{paragraph}</p>'
        '<img src="/assets/overview.png" alt="Service overview"></section>'
        '<button>Back to top</button></article></main></body></html>'
    )


@patch("history4feed.h4fscripts.h4f.ReadabilityDocument")
def test_norforge_recovers_the_canonical_article_when_readability_is_empty(readability):
    readability.return_value.summary.return_value = "<div></div>"
    article = html.fromstring(extract_article_html(make_page(), ARTICLE_URL))

    assert article.xpath("./h1/text()") == ["Maintenance review"]
    assert article.xpath(".//h2/text()") == ["Results"]
    assert article.xpath(".//img/@src") == ["https://norforge.com/assets/overview.png"]
    assert not article.xpath(".//button")


@patch("history4feed.h4fscripts.h4f.ReadabilityDocument")
def test_norforge_leaves_a_mismatched_canonical_unprocessed(readability):
    readability.return_value.summary.return_value = "<div></div>"
    with pytest.raises(history4feedException, match="empty body"):
        extract_article_html(make_page("https://norforge.com/blog/other"), ARTICLE_URL)
