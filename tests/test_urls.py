import pytest

from spyne_gtm.core.urls import domain_matches, normalize_url


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("HTTPS://Example.COM:443", "https://example.com/"),
        ("http://example.com:8080/a", "http://example.com:8080/a"),
        ("https://example.com/p?b=2&a=1&utm_source=x&gclid=y", "https://example.com/p?a=1&b=2"),
        ("https://example.com/p#reviews", "https://example.com/p"),
        ("https://example.com/#/inventory", "https://example.com/#/inventory"),
        ("https://user:pw@example.com/", "https://example.com/"),
    ],
)
def test_normalize_url(raw: str, expected: str) -> None:
    assert normalize_url(raw) == expected


@pytest.mark.parametrize("raw", ["ftp://example.com", "example.com", "file:///etc/passwd", ""])
def test_non_http_rejected(raw: str) -> None:
    with pytest.raises(ValueError, match="http"):
        normalize_url(raw)


def test_domain_matching_respects_label_boundaries() -> None:
    assert domain_matches("www.example.com", "example.com")
    assert not domain_matches("badexample.com", "example.com")
    assert not domain_matches("example.com.evil.net", "example.com")
