"""
YuanBao (腾讯元宝) 插件。

API 流程：
  1. fetch_workspace: GET /api/info/general → 不需要 workspace，直接返回固定 agentId
  2. create_session: POST /api/user/agent/conversation/create {agentId}
     → 返回 {id: "<conv_uuid>"}
  3. build_completion_url: POST /api/chat/<conv_id>
  4. build_completion_body: {model, prompt, agentId, chatModelId, ...}
  5. parse_sse_event: data: {"type":"text","msg":"..."}  |  data: {"type":"meta",...}

SSE 结束标志：data: [DONE]
认证 Cookie：hy_token + hy_user

模型映射（chatModelId）：
  - "hunyuan"   → "hunyuan_gpt_175B_0404"
  - "deepseek"  → "deep_seek_v3"
  - "deepseek-r1" → "deep_seek"
"""

import json
import logging
from typing import Any

from playwright.async_api import BrowserContext

from core.plugin.base import BaseSitePlugin, PluginRegistry, SiteConfig
from core.plugin.helpers import build_cookie_auth_entries, build_cookie_auth_entry

logger = logging.getLogger(__name__)

# 默认使用的 agentId（腾讯元宝通用助手）
_DEFAULT_AGENT_ID = "naQivTmsDa"

# 模型 ID 映射：OpenAI-style name → yuanbao chatModelId
_MODEL_MAP: dict[str, str] = {
    "hunyuan": "hunyuan_gpt_175B_0404",
    "hunyuan-t1": "hunyuan_t1",
    "deepseek": "deep_seek_v3",
    "deepseek-v3": "deep_seek_v3",
    "deepseek-r1": "deep_seek",
}
# 反查：chatModelId → model key
_CHAT_MODEL_ID_MAP = {v: k for k, v in _MODEL_MAP.items()}


class YuanBaoPlugin(BaseSitePlugin):
    """腾讯元宝 Web2API 插件。auth 需含 hy_token（及可选 hy_user）。"""

    type_name = "yuanbao"

    site = SiteConfig(
        start_url="https://yuanbao.tencent.com",
        api_base="https://yuanbao.tencent.com",
        cookie_name="hy_token",
        cookie_domain=".yuanbao.tencent.com",
        auth_keys=["hy_token", "token"],
    )

    def model_mapping(self) -> dict[str, str] | None:
        return {
            "hunyuan": "hunyuan_gpt_175B_0404",
            "hunyuan-t1": "hunyuan_t1",
            "deepseek": "deep_seek_v3",
            "deepseek-v3": "deep_seek_v3",
            "deepseek-r1": "deep_seek",
        }

    def model_catalog(self) -> list[dict[str, Any]]:
        return [
            {
                "id": "hunyuan",
                "provider_model_id": "hunyuan_gpt_175B_0404",
                "capabilities": {"thinking": True, "web_search": False},
            },
            {
                "id": "hunyuan-t1",
                "provider_model_id": "hunyuan_t1",
                "capabilities": {"thinking": True, "web_search": False},
            },
            {
                "id": "deepseek",
                "provider_model_id": "deep_seek_v3",
                "capabilities": {"thinking": False, "web_search": False},
            },
            {
                "id": "deepseek-v3",
                "provider_model_id": "deep_seek_v3",
                "capabilities": {"thinking": False, "web_search": False},
            },
            {
                "id": "deepseek-r1",
                "provider_model_id": "deep_seek",
                "capabilities": {"thinking": True, "web_search": False},
            },
        ]

    def build_auth_cookies(self, auth: dict[str, Any]) -> list[dict[str, Any]]:
        cookies = build_cookie_auth_entries(
            auth,
            self.site.cookie_name,
            self.site.auth_keys,
            self.site.cookie_domain,
        )
        hy_user = str(auth.get("hy_user") or auth.get("user") or "").strip()
        if hy_user:
            cookies.append(build_cookie_auth_entry("hy_user", hy_user, '.tencent.com'))
        hy_source = str(auth.get("hy_source") or 'web').strip()
        if hy_source:
            cookies.append(build_cookie_auth_entry("hy_source", hy_source, '.tencent.com'))
        return cookies

    # ---- 5 个必须实现的 hook ----

    async def fetch_workspace(self, context: BrowserContext) -> dict[str, Any] | None:
        """YuanBao 不需要 workspace，只需返回一个包含 agentId 的 dict。"""
        return {"agent_id": _DEFAULT_AGENT_ID}

    async def create_session(
        self,
        context: BrowserContext,
        workspace: dict[str, Any],
    ) -> str | None:
        agent_id = workspace.get("agent_id", _DEFAULT_AGENT_ID)
        url = f"{self.api_base}/api/user/agent/conversation/create"
        resp = await context.request.post(
            url,
            data=json.dumps({"agentId": agent_id}),
            headers={
                "Content-Type": "application/json",
                "x-agentid": agent_id,
                "x-source": "web",
                "x-platform": "mac",
            },
            timeout=15000,
        )
        if resp.status not in (200, 201):
            text = (await resp.text())[:500]
            await resp.dispose()
            logger.warning("[yuanbao] 创建会话失败 %s: %s", resp.status, text)
            return None
        data = await resp.json()
        await resp.dispose()
        conv_id = data.get("id")
        return conv_id

    def build_completion_url(self, session_id: str, state: dict[str, Any]) -> str:
        return f"{self.api_base}/api/chat/{session_id}"

    def build_completion_body(
        self,
        message: str,
        session_id: str,
        state: dict[str, Any],
    ) -> dict[str, Any]:
        agent_id = state.get("workspace", {}).get("agent_id", _DEFAULT_AGENT_ID)
        # 从 state 中取 OpenAI-style model 名，映射到 chatModelId
        model_key = state.get("model", "deepseek")
        chat_model_id = _MODEL_MAP.get(model_key, "deep_seek_v3")
        return {
            "model": "gpt_175B_0404",
            "prompt": message,
            "plugin": "",
            "displayPrompt": message,
            "displayPromptType": 1,
            "agentId": agent_id,
            "isTemporary": False,
            "projectId": "",
            "chatModelId": chat_model_id,
            "supportFunctions": ["closeInternetSearch"],
            "docOpenid": "",
            "options": {
                "imageIntention": {
                    "needIntentionModel": True,
                    "backendUpdateFlag": 2,
                    "intentionStatus": True,
                }
            },
            "multimedia": [],
            "supportHint": 1,
            "chatModelExtInfo": json.dumps(
                {
                    "modelId": chat_model_id,
                    "subModelId": "",
                    "supportFunctions": {"internetSearch": "closeInternetSearch"},
                }
            ),
            "applicationIdList": [],
            "version": "v2",
            "extReportParams": None,
            "isAtomInput": False,
            "offsetOfHour": 8,
            "offsetOfMinute": 0,
        }

    def parse_sse_event(
        self,
        payload: str,
    ) -> tuple[list[str], str | None, str | None]:
        texts: list[str] = []
        message_id: str | None = None
        error_message: str | None = None
        try:
            # [DONE], [plugin: ...], [MSGINDEX:...], [TRACEID:...] — 跳过
            if payload.startswith("["):
                return (texts, message_id, error_message)
            obj = json.loads(payload)
            if not isinstance(obj, dict):
                return (texts, message_id, error_message)
            kind = obj.get("type")
            if kind == "text":
                msg = obj.get("msg", "")
                if msg:
                    texts.append(msg)
            elif kind == "meta":
                message_id = obj.get("messageId")
            elif kind == "error":
                error_message = obj.get("msg") or "Unknown error"
        except (json.JSONDecodeError, TypeError):
            pass
        return (texts, message_id, error_message)

    def is_terminal_sse_event(self, payload: str) -> bool:
        """元宝以 [DONE] 结束流。"""
        return payload.strip() == "[DONE]"

    def build_chat_page_url(
        self,
        session_id: str,
        state: dict[str, Any],
    ) -> str | None:
        agent_id = state.get("workspace", {}).get("agent_id", _DEFAULT_AGENT_ID)
        return f"{self.site.start_url}/chat/{agent_id}/{session_id}"

    def init_session_state(
        self,
        state: dict[str, Any],
        workspace: dict[str, Any],
    ) -> None:
        # 默认模型（若上层未指定）
        state.setdefault("model", "deepseek")

    def update_session_state(
        self,
        session_id: str,
        message_ids: list[str],
    ) -> None:
        # 元宝 message_id 格式：<conv_id>_<index>，不需要 parent_uuid，跳过
        pass


def register_yuanbao_plugin() -> None:
    """注册 YuanBao 插件到全局 Registry。"""
    PluginRegistry.register(YuanBaoPlugin())
