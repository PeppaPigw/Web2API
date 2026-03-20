import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from core.api.chat_handler import ChatHandler, _RequestTarget
from core.api.schemas import OpenAIChatRequest, OpenAIMessage
from core.config.schema import AccountConfig, ProxyGroupConfig
from core.runtime.keys import ProxyKey


class _FakePlugin:
    def __init__(self) -> None:
        self.stream_kwargs: dict[str, Any] | None = None

    async def stream_completion(
        self,
        context: Any,
        page: Any,
        session_id: str,
        message: str,
        **kwargs: Any,
    ):
        self.stream_kwargs = {
            "context": context,
            "page": page,
            "session_id": session_id,
            "message": message,
            **kwargs,
        }
        yield "chunk"


def test_chat_handler_forwards_model_into_plugin_stream(monkeypatch: Any) -> None:
    plugin = _FakePlugin()
    pool = SimpleNamespace(account_id=lambda group, account: f"{group.fingerprint_id}:{account.name}")
    browser_manager = SimpleNamespace(release_tab=lambda proxy_key, type_name: None)
    handler = ChatHandler(
        pool=pool,
        session_cache=SimpleNamespace(),
        browser_manager=browser_manager,
        config_repo=None,
    )

    proxy_key = ProxyKey("proxy.example", "user", "fp-1", "Asia/Shanghai")
    group = ProxyGroupConfig(
        proxy_host="proxy.example",
        proxy_user="user",
        proxy_pass="pass",
        fingerprint_id="fp-1",
        timezone="Asia/Shanghai",
        accounts=[],
    )
    account = AccountConfig(name="acc-1", type="glm", auth={})
    target = _RequestTarget(
        proxy_key=proxy_key,
        group=group,
        account=account,
        context=object(),
        page=object(),
        session_id="session-1",
        full_history=False,
    )

    async def fake_reuse(
        self: ChatHandler,
        plugin_obj: Any,
        type_name: str,
        session_id: str,
    ) -> _RequestTarget | None:
        return target

    async def fake_allocate(self: ChatHandler, type_name: str) -> _RequestTarget:
        raise AssertionError("should reuse existing session")

    async def fake_reconcile(self: ChatHandler) -> None:
        return None

    monkeypatch.setattr("core.api.chat_handler.PluginRegistry.get", lambda type_name: plugin)
    monkeypatch.setattr("core.api.chat_handler.parse_conv_uuid_from_messages", lambda messages: "session-1")
    monkeypatch.setattr(ChatHandler, "_reuse_session_target_locked", fake_reuse)
    monkeypatch.setattr(ChatHandler, "_allocate_new_target_locked", fake_allocate)
    monkeypatch.setattr(ChatHandler, "_reconcile_tabs_locked", fake_reconcile)
    monkeypatch.setattr(Path, "write_text", lambda self, data, encoding=None: 0)

    req = OpenAIChatRequest(
        model="glm-4-flash",
        stream=False,
        messages=[OpenAIMessage(role="user", content="hello")],
    )

    async def run() -> list[str]:
        chunks: list[str] = []
        async for chunk in handler.stream_completion("glm", req):
            chunks.append(chunk)
        return chunks

    chunks = asyncio.run(run())

    assert plugin.stream_kwargs is not None
    assert plugin.stream_kwargs["session_id"] == "session-1"
    assert plugin.stream_kwargs["model"] == "glm-4-flash"
    assert chunks[0] == "chunk"

