import asyncio
from typing import Any

from core.plugin.base import BaseSitePlugin, SiteConfig


class _StoragePlugin(BaseSitePlugin):
    type_name = "storage"
    site = SiteConfig(
        start_url="https://example.com",
        api_base="https://example.com",
        cookie_name="session",
        cookie_domain=".example.com",
        auth_keys=["session"],
    )

    async def fetch_workspace(self, context: Any) -> dict[str, Any] | None:
        return {}

    async def create_session(self, context: Any, workspace: dict[str, Any]) -> str | None:
        return "session-1"

    def build_completion_url(self, session_id: str, state: dict[str, Any]) -> str:
        return "https://example.com/chat"

    def build_completion_body(self, message: str, session_id: str, state: dict[str, Any]) -> dict[str, Any]:
        return {}

    def parse_sse_event(self, payload: str) -> tuple[list[str], str | None, str | None]:
        return ([], None, None)


class _Context:
    def __init__(self) -> None:
        self.cookies: list[dict[str, Any]] | None = None

    async def add_cookies(self, cookies: list[dict[str, Any]]) -> None:
        self.cookies = cookies


class _Page:
    url = "https://example.com"

    def __init__(self) -> None:
        self.evals: list[tuple[str, dict[str, Any]]] = []
        self.reload_calls = 0

    async def evaluate(self, script: str, payload: dict[str, Any]) -> bool:
        self.evals.append((script, payload))
        return True

    async def reload(self, wait_until: str = "domcontentloaded") -> None:
        self.reload_calls += 1


def test_apply_auth_restores_storage_state() -> None:
    plugin = _StoragePlugin()
    context = _Context()
    page = _Page()
    asyncio.run(
        plugin.apply_auth(
            context,
            page,
            {
                "session": "cookie-value",
                "local_storage": {"access_token": "abc"},
                "session_storage": {"draft": "hello"},
            },
        )
    )
    assert context.cookies is not None
    assert context.cookies[0]["name"] == "session"
    assert page.evals[0][1]["localStorageItems"] == {"access_token": "abc"}
    assert page.evals[0][1]["sessionStorageItems"] == {"draft": "hello"}
    assert page.reload_calls == 1



def test_apply_auth_supports_storage_only_auth() -> None:
    plugin = _StoragePlugin()
    plugin.build_auth_cookies = lambda auth: []  # type: ignore[assignment]
    context = _Context()
    page = _Page()
    asyncio.run(
        plugin.apply_auth(
            context,
            page,
            {
                "local_storage": {"access_token": "abc"},
            },
        )
    )
    assert context.cookies is None
    assert page.evals[0][1]["localStorageItems"] == {"access_token": "abc"}
    assert page.reload_calls == 1
