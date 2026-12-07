import pytest
from backend.app.config import Settings


def test_public_app_origin_is_normalized():
    assert Settings(PUBLIC_APP_URL="https://portal.example.test/").PUBLIC_APP_URL == "https://portal.example.test"


@pytest.mark.parametrize("url", ["javascript:alert(1)", "https://user:password@example.test", "https://example.test/path", "https://example.test?next=evil", "https://example.test#fragment"])
def test_public_app_origin_rejects_unsafe_or_non_origin_urls(url):
    with pytest.raises(ValueError, match="PUBLIC_APP_URL"):
        Settings(PUBLIC_APP_URL=url)
