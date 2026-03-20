import asyncio
import json
from typing import Any

from core.plugin.base import BaseSitePlugin, SiteConfig


class _FakePlugin(BaseSitePlugin):
    type_name = "fake"
    site = SiteConfig(
        start_url="https://example.com",
        api_base="https://example.com",
        cookie_name="session",
        cookie_domain=".example.com",
        auth_keys=["session"],
    )

    async def fetch_workspace(self, context: Any) -> dict[str, Any] | None:
        return {}

    async def create_session(
        self,
        context: Any,
        workspace: dict[str, Any],
    ) -> str | None:
        return "session-1"

    def build_completion_url(self, session_id: str, state: dict[str, Any]) -> str:
        return f"https://example.com/chat/{session_id}"

    def build_completion_body(
        self,
        message: str,
        session_id: str,
        state: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "message": message,
            "model": state.get("model"),
            "timezone": state.get("timezone"),
        }

    def parse_sse_event(
        self,
        payload: str,
    ) -> tuple[list[str], str | None, str | None]:
        return ([], None, None)


class _MultiCookiePlugin(_FakePlugin):
    type_name = "multi-cookie"

    def build_auth_cookies(self, auth: dict[str, Any]) -> list[dict[str, Any]]:
        return [
            {
                "name": "token_a",
                "value": auth["token_a"],
                "domain": ".example.com",
                "path": "/",
                "secure": True,
                "httpOnly": True,
            },
            {
                "name": "token_b",
                "value": auth["token_b"],
                "domain": ".example.com",
                "path": "/",
                "secure": True,
                "httpOnly": True,
            },
        ]


def test_stream_completion_updates_session_state_from_request(monkeypatch: Any) -> None:
    plugin = _FakePlugin()
    plugin._session_state["session-1"] = {
        "workspace": {},
        "model": "old-model",
        "timezone": "America/Chicago",
    }
    captured: dict[str, Any] = {}

    async def fake_stream_completion_via_sse(
        context: Any,
        page: Any,
        url: str,
        body: str,
        parse_event: Any,
        request_id: str,
        **kwargs: Any,
    ):
        captured["url"] = url
        captured["body"] = json.loads(body)
        if False:
            yield ""

    monkeypatch.setattr(
        "core.plugin.base.stream_completion_via_sse",
        fake_stream_completion_via_sse,
    )

    async def run() -> None:
        async for _ in plugin.stream_completion(
            context=None,
            page=None,
            session_id="session-1",
            message="hello",
            request_id="req-1",
            model="new-model",
            timezone="Asia/Shanghai",
        ):
            pass

    asyncio.run(run())

    assert captured["url"] == "https://example.com/chat/session-1"
    assert captured["body"]["model"] == "new-model"
    assert captured["body"]["timezone"] == "Asia/Shanghai"


def test_apply_auth_can_set_multiple_cookies() -> None:
    plugin = _MultiCookiePlugin()
    captured: dict[str, Any] = {}

    class _Context:
        async def add_cookies(self, cookies: list[dict[str, Any]]) -> None:
            captured["cookies"] = cookies

    class _Page:
        url = "https://example.com"

        async def reload(self, wait_until: str = "domcontentloaded") -> None:
            captured["reloaded"] = True

    asyncio.run(
        plugin.apply_auth(
            _Context(),
            _Page(),
            {"token_a": "value-a", "token_b": "value-b"},
            reload=False,
        )
    )

    assert [cookie["name"] for cookie in captured["cookies"]] == [
        "token_a",
        "token_b",
    ]
