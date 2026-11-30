import pytest

from spyne_gtm.core.cache import URL_NAMESPACE, ContentCache, llm_key, url_key
from spyne_gtm.core.storage import Database


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


async def test_hit_then_expiry(database: Database) -> None:
    clock = Clock()
    cache = ContentCache(database, clock=clock)
    key = url_key("https://example.com/a")
    assert await cache.get(key) is None
    await cache.set(key, "body", namespace=URL_NAMESPACE, ttl_seconds=60)
    hit = await cache.get(key)
    assert hit is not None
    assert (hit.value, hit.created_at) == ("body", 1000.0)
    clock.now += 60
    assert await cache.get(key) is None


async def test_overwrite_and_delete(database: Database) -> None:
    cache = ContentCache(database)
    await cache.set("k", "one", namespace=URL_NAMESPACE, ttl_seconds=60)
    await cache.set("k", "two", namespace=URL_NAMESPACE, ttl_seconds=60)
    hit = await cache.get("k")
    assert hit is not None
    assert hit.value == "two"
    await cache.delete("k")
    assert await cache.get("k") is None


async def test_zero_ttl_disables(database: Database) -> None:
    cache = ContentCache(database)
    await cache.set("k", "v", namespace=URL_NAMESPACE, ttl_seconds=0)
    assert await cache.get("k") is None


def test_url_key_normalizes_but_respects_params() -> None:
    base = url_key("https://example.com/a?x=1&y=2")
    assert url_key("HTTPS://EXAMPLE.com:443/a?y=2&x=1&utm_medium=z") == base
    assert url_key("https://example.com/a?x=2&y=2") != base
    assert url_key("https://example.com/a?x=1&y=2", {"scroll": True}) != base


@pytest.mark.parametrize("changed", ["content", "schema", "prompt_version", "model"])
def test_llm_key_depends_on_every_input(changed: str) -> None:
    args: dict[str, object] = {
        "content": "page",
        "schema": {"type": "object"},
        "prompt_version": "1",
        "model": "m",
    }
    other = args | {changed: {"type": "array"} if changed == "schema" else "different"}
    assert llm_key(**args) != llm_key(**other)  # type: ignore[arg-type]


def test_unserializable_params_rejected() -> None:
    with pytest.raises(TypeError):
        url_key("https://example.com", {"x": object()})
