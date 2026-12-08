import pytest

from history4feed.h4fscripts.opengraph import publisher_og_image


@pytest.mark.parametrize(("markup", "expected"), [
    ('<head><meta property="og:image" content="/media/cover.jpg"></head>', "https://example.com/media/cover.jpg"),
    ('<meta name="OG:IMAGE" content="//cdn.example.com/cover.png#fragment">', "https://cdn.example.com/cover.png"),
    (
        '<meta property="og:image" content="http://example.com/cover.png">'
        '<meta property="og:image:secure_url" content="https://cdn.example.com/cover.png">',
        "https://cdn.example.com/cover.png",
    ),
    ('<meta property="og:image" content="https://cdn.example.com/img?a=1&amp;b=2">', "https://cdn.example.com/img?a=1&b=2"),
    ('<meta property="og:image" content="https://user:secret@example.com/image">', None),
    ('<meta property="og:image" content="javascript:alert(1)">', None),
    ('<meta property="og:image" content="https://127.0.0.1/image.png">', None),
    ('<meta property="og:image" content="https://server.local/image.png">', None),
    ('<body><meta property="og:image" content="https://example.com/image">', None),
    ('<meta property="twitter:image" content="https://example.com/image">', None),
])
def test_publisher_og_image(markup, expected):
    assert publisher_og_image(markup.encode(), "https://example.com/posts/article") == expected
