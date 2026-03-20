"""
LongCat (美团 AI) Chat Web2API 插件。

API 流程（longcat.chat）：
  1. fetch_workspace: 无强依赖，返回空 workspace 即可
  2. create_session: POST /api/v1/session-create
     body={"model":"","agentId":"1"} → 返回 {conversationId: "<id>"}
  3. build_completion_url: POST /api/v1/chat-completion-V2
  4. build_completion_body:
     {"conversationId": ..., "content": "...", "agentId":"1", "files": [],
      "creationParam": {}, "reasonEnabled": 0|1, "searchEnabled": 0|1,
      "parentMessageId": 0|n, "location": []}
  5. parse_sse_event:
     data: {"content":"...","finish_reason":null|"stop","message_id":"..."}

SSE 结束：finish_reason == "stop"  或  data: [DONE]
认证 Cookie：passport_token_key

能力映射：
  - "longcat-chat" / "longcat"      → 普通对话
  - "longcat-reasoner"               → 深度思考
"""

import json
import logging
from typing import Any

from playwright.async_api import BrowserContext

from core.plugin.base import BaseSitePlugin, PluginRegistry, SiteConfig
from core.plugin.helpers import build_cookie_auth_entry, build_cookie_auth_entries

logger = logging.getLogger(__name__)


class LongCatPlugin(BaseSitePlugin):
    """LongCat Chat Web2API 插件（美团 AI）。auth 需含 passport_token_key。"""

    type_name = "longcat"

    site = SiteConfig(
        start_url="https://longcat.chat",
        api_base="https://longcat.chat",
        cookie_name="passport_token_key",
        cookie_domain="longcat.chat",
        auth_keys=["passport_token_key", "token", "session"],
    )

    def model_mapping(self) -> dict[str, str] | None:
        return {
            "longcat": "longcat-chat",
            "longcat-chat": "longcat-chat",
            "longcat-reasoner": "longcat-reasoner",
        }

    def model_catalog(self) -> list[dict[str, Any]]:
        return [
            {
                "id": "longcat",
                "provider_model_id": "longcat-chat",
                "capabilities": {"thinking": False, "web_search": False},
            },
            {
                "id": "longcat-chat",
                "provider_model_id": "longcat-chat",
                "capabilities": {"thinking": False, "web_search": False},
            },
            {
                "id": "longcat-reasoner",
                "provider_model_id": "longcat-reasoner",
                "capabilities": {"thinking": True, "web_search": False},
            },
        ]

    def build_auth_cookies(self, auth: dict[str, Any]) -> list[dict[str, Any]]:
        cookies = build_cookie_auth_entries(auth, self.site.cookie_name, self.site.auth_keys, self.site.cookie_domain)
        region = str(auth.get('long_cat_region_key') or auth.get('region_key') or '').strip()
        if region:
            cookies.append(build_cookie_auth_entry('long_cat_region_key', region, 'longcat.chat'))
        return cookies

    # ---- hooks ----

    async def fetch_workspace(self, context: BrowserContext) -> dict[str, Any] | None:
        return {}

    async def create_session(
        self,
        context: BrowserContext,
        workspace: dict[str, Any],
    ) -> str | None:
        resp = await context.request.post(
            f"{self.api_base}/api/v1/session-create",
            data=json.dumps({"model": "", "agentId": "1"}),
            headers={"Content-Type": "application/json"},
            timeout=15000,
        )
        if resp.status not in (200, 201):
            text = (await resp.text())[:500]
            await resp.dispose()
            logger.warning("[longcat] 创建会话失败 %s: %s", resp.status, text)
            return None
        data = await resp.json()
        await resp.dispose()
        return data.get("conversationId") or data.get("conversation_id") or data.get("id") or (data.get("data") or {}).get("conversationId") or (data.get("data") or {}).get("conversation_id")

    def build_completion_url(self, session_id: str, state: dict[str, Any]) -> str:
        return f"{self.api_base}/api/v1/chat-completion-V2"

    def build_completion_body(
        self,
        message: str,
        session_id: str,
        state: dict[str, Any],
    ) -> dict[str, Any]:
        thinking = state.get("thinking")
        if thinking is None:
            thinking = state.get("reason_enabled", 0) == 1 or state.get("model") == "longcat-reasoner"
        web_search = state.get("web_search")
        if web_search is None:
            web_search = state.get("search_enabled", 0) == 1
        return {
            "conversationId": session_id,
            "content": message,
            "agentId": "1",
            "files": [],
            "creationParam": {},
            "reasonEnabled": 1 if thinking else 0,
            "searchEnabled": 1 if web_search else 0,
            "parentMessageId": state.get("parent_message_id", 0),
            "location": [],
        }

    def parse_sse_event(
        self,
        payload: str,
    ) -> tuple[list[str], str | None, str | None]:
        texts: list[str] = []
        message_id: str | None = None
        error_message: str | None = None
        try:
            if not payload or payload == "[DONE]":
                return (texts, message_id, error_message)
            obj = json.loads(payload)
            if not isinstance(obj, dict):
                return (texts, message_id, error_message)
            event = obj.get('event') or {}
            event_type = event.get('type')
            content = event.get('content') or obj.get('content', '')
            if content and event_type in ('content', 'text') and obj.get('chatType') == 'chat':
                texts.append(str(content))
            if event_type == 'finish':
                final_content = event.get('finalContentX') or event.get('finalContent') or ''
                if final_content:
                    texts.append(str(final_content))
            mid = obj.get('messageId') or obj.get('message_id') or obj.get('id')
            if mid:
                message_id = str(mid)
            err = obj.get('error')
            if err:
                error_message = str(err)
        except (json.JSONDecodeError, TypeError):
            pass
        return (texts, message_id, error_message)

    def is_terminal_sse_event(self, payload: str) -> bool:
        if payload.strip() == "[DONE]":
            return True
        try:
            obj = json.loads(payload)
            return isinstance(obj, dict) and bool(obj.get('lastOne'))
        except (json.JSONDecodeError, TypeError):
            return False

    def build_chat_page_url(
        self,
        session_id: str,
        state: dict[str, Any],
    ) -> str | None:
        return f"{self.site.start_url}/c/{session_id}"

    def init_session_state(
        self,
        state: dict[str, Any],
        workspace: dict[str, Any],
    ) -> None:
        state.setdefault("model", "longcat-chat")
        state["reason_enabled"] = 1 if state.get("model") == "longcat-reasoner" else 0
        state["search_enabled"] = 0
        state["parent_message_id"] = 0


    def update_session_state(
        self,
        session_id: str,
        message_ids: list[str],
    ) -> None:
        if message_ids and session_id in self._session_state:
            self._session_state[session_id]["parent_message_id"] = message_ids[-1]


def register_longcat_plugin() -> None:
    """注册 LongCat 插件。"""
    PluginRegistry.register(LongCatPlugin())
