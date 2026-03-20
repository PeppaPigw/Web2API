"""
DeepSeek Chat Web2API 插件。

实测协议（2026-03-07）：
  1. fetch_workspace: GET /api/v0/users/current
  2. create_session: POST /api/v0/chat_session/create
  3. stream_completion: POST /api/v0/chat/completion
  4. completion 前需要先通过前端内置 PoW 求解器生成 `X-DS-PoW-Response`
"""

import json
import logging
from collections.abc import AsyncIterator
from typing import Any

from playwright.async_api import BrowserContext, Page

from core.plugin.base import BaseSitePlugin, PluginRegistry, SiteConfig
from core.plugin.helpers import apply_auth_cookies, apply_storage_auth, build_cookie_auth_entry, build_cookie_auth_entries, stream_completion_via_sse

logger = logging.getLogger(__name__)

_DEEPSEEK_TOKEN_JS = r'''
() => {
  const raw = localStorage.getItem('userToken') || '';
  if (!raw) return '';
  try {
    const parsed = JSON.parse(raw);
    if (parsed && typeof parsed === 'object' && typeof parsed.value === 'string') return parsed.value;
  } catch (_) {}
  return raw;
}
'''


_DEEPSEEK_CREATE_CHAT_JS = r'''
async ({ model }) => {
  const raw = localStorage.getItem('userToken') || '';
  let token = raw;
  try {
    const parsed = JSON.parse(raw);
    token = parsed && typeof parsed === 'object' ? (parsed.value || raw) : raw;
  } catch (_) {}
  if (!token) {
    throw new Error('DeepSeek userToken missing');
  }
  const headers = {
    'Authorization': `Bearer ${token}`,
    'Content-Type': 'application/json',
    'Accept': 'application/json',
  };
  const current = await (await fetch('/api/v0/users/current', { headers })).json();
  const created = await (await fetch('/api/v0/chat_session/create', {
    method: 'POST',
    headers,
    body: JSON.stringify({ character_id: null }),
  })).json();
  return { current, created, token };
}
'''

_DEEPSEEK_POW_JS = r'''
async ({ targetPath, token }) => {
  if (!window.__ds_req) {
    window.webpackChunk_deepseek_chat.push([[Math.random()], {}, (req) => { window.__ds_req = req; }]);
  }
  const req = window.__ds_req;
  const challengeModule = req(42587);
  const solverModule = req(87109);
  const resp = await fetch('/api/v0/chat/create_pow_challenge', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify({ target_path: targetPath }),
  });
  const payload = await resp.json();
  const biz = (payload.data || {}).biz_data || payload.biz_data || {};
  const rawChallenge = biz.challenge;
  if (!rawChallenge) {
    throw new Error('pow challenge missing: ' + JSON.stringify(payload));
  }
  const challenge = {
    ...rawChallenge,
    expireAt: rawChallenge.expireAt ?? rawChallenge.expire_at,
    expireAfter: rawChallenge.expireAfter ?? rawChallenge.expire_after,
  };
  const solved = await solverModule.gx(challenge, { info(){}, error(){}, withError(error, meta){ return { error: String(error), meta } } });
  const [headerName, headerValue] = challengeModule.Bx(
    solved.challengeResponse || solved,
    targetPath,
    btoa,
  );
  return { [headerName]: headerValue };
}
'''


class DeepSeekPlugin(BaseSitePlugin):
    """DeepSeek Chat Web2API 插件。auth 需含 userToken / ds_session_id。"""

    type_name = "deepseek"

    site = SiteConfig(
        start_url="https://chat.deepseek.com",
        api_base="https://chat.deepseek.com",
        cookie_name="ds_session_id",
        cookie_domain=".deepseek.com",
        auth_keys=["ds_session_id", "userToken", "session_key", "sessionKey"],
    )

    def model_mapping(self) -> dict[str, str] | None:
        return {
            "deepseek-chat": "deepseek-chat",
            "deepseek-v3": "deepseek-chat",
            "deepseek-r1": "deepseek-reasoner",
            "deepseek-reasoner": "deepseek-reasoner",
        }

    def model_catalog(self) -> list[dict[str, Any]]:
        return [
            {"id": "deepseek-chat", "provider_model_id": "deepseek-chat", "capabilities": {"thinking": False, "web_search": True}},
            {"id": "deepseek-v3", "provider_model_id": "deepseek-chat", "capabilities": {"thinking": False, "web_search": True}},
            {"id": "deepseek-r1", "provider_model_id": "deepseek-reasoner", "capabilities": {"thinking": True, "web_search": True}},
            {"id": "deepseek-reasoner", "provider_model_id": "deepseek-reasoner", "capabilities": {"thinking": True, "web_search": True}},
        ]

    def build_auth_cookies(self, auth: dict[str, Any]) -> list[dict[str, Any]]:
        cookies = build_cookie_auth_entries(auth, self.site.cookie_name, self.site.auth_keys, self.site.cookie_domain)
        value = str(auth.get('ds_session_id') or auth.get('userToken') or auth.get('session_key') or auth.get('sessionKey') or '').strip()
        if value:
            cookies.append(build_cookie_auth_entry('ds_session_id', value, 'chat.deepseek.com'))
        for name in ('HWWAFSESTIME', 'HWWAFSESID', 'smidV2', '.thumbcache_6b2e5483f9d858d7c661c5e276b6a6ae'):
            value = str(auth.get(name) or '').strip()
            if value:
                cookies.append(build_cookie_auth_entry(name, value, 'chat.deepseek.com'))
        return cookies

    async def fetch_workspace(self, context: BrowserContext) -> dict[str, Any] | None:
        resp = await context.request.get(
            f"{self.api_base}/api/v0/users/current",
            headers={"Accept": "application/json"},
            timeout=15000,
        )
        if resp.status != 200:
            await resp.dispose()
            return None
        data = await resp.json()
        await resp.dispose()
        user = (data.get("biz_data") or {}).get("user") or {}
        user_id = user.get("id") or user.get("email") or "default"
        return {"user_id": str(user_id)}

    async def apply_auth(
        self,
        context: BrowserContext,
        page: Page,
        auth: dict[str, Any],
        *,
        reload: bool = True,
        **kwargs: Any,
    ) -> None:
        cookies = self.build_auth_cookies(auth)
        if cookies:
            await apply_auth_cookies(context, page, cookies, reload=False)
        local_storage, session_storage = self.build_auth_storage(auth)
        await apply_storage_auth(page, local_storage, session_storage)

    async def create_session(
        self,
        context: BrowserContext,
        workspace: dict[str, Any],
    ) -> str | None:
        resp = await context.request.post(
            f"{self.api_base}/api/v0/chat_session/create",
            data=json.dumps({"character_id": None}),
            headers={"Content-Type": "application/json"},
            timeout=15000,
        )
        if resp.status not in (200, 201):
            text = (await resp.text())[:500]
            await resp.dispose()
            logger.warning("[deepseek] 创建会话失败 %s: %s", resp.status, text)
            return None
        data = await resp.json()
        await resp.dispose()
        biz = data.get("biz_data") or {}
        return biz.get("id")

    async def create_conversation(
        self,
        context: BrowserContext,
        page: Page,
        **kwargs: Any,
    ) -> str | None:
        payload = await page.evaluate(_DEEPSEEK_CREATE_CHAT_JS, {'model': kwargs.get('model') or 'deepseek-chat'})
        current = payload.get('current') or {}
        created = payload.get('created') or {}
        token = payload.get('token') or ''
        current_biz = (current.get('data') or {}).get('biz_data') or current.get('biz_data') or {}
        user_info = current_biz.get('user') or current_biz
        created_biz = (created.get('data') or {}).get('biz_data') or created.get('biz_data') or {}
        conv_id = created_biz.get('id')
        if not conv_id:
            logger.warning('[deepseek] create_conversation payload missing id: %s', created)
            return None
        state: dict[str, Any] = {
            'workspace': {'user_id': str(user_info.get('id') or user_info.get('email') or 'default')},
            'auth_token': token,
        }
        for key in ('timezone', 'model', 'thinking', 'web_search'):
            if kwargs.get(key) is not None:
                state[key] = kwargs[key]
        self.init_session_state(state, state['workspace'])
        self._session_state[conv_id] = state
        return conv_id

    async def stream_completion(
        self,
        context: BrowserContext,
        page: Page,
        session_id: str,
        message: str,
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        state = self._session_state.get(session_id)
        if not state:
            raise RuntimeError(f'未知会话 ID: {session_id}')
        for key in ('model', 'timezone', 'thinking', 'web_search'):
            if kwargs.get(key) is not None:
                state[key] = kwargs[key]

        body = self.build_completion_body(message, session_id, state)
        token = state.get('auth_token') or await page.evaluate(_DEEPSEEK_TOKEN_JS)
        headers = await page.evaluate(_DEEPSEEK_POW_JS, {'targetPath': '/api/v0/chat/completion', 'token': token})
        if token:
            headers['Authorization'] = f'Bearer {token}'
        async for text in stream_completion_via_sse(
            context,
            page,
            f'{self.api_base}/api/v0/chat/completion',
            json.dumps(body),
            self.parse_sse_event,
            kwargs.get('request_id', ''),
            chat_page_url=self.build_chat_page_url(session_id, state),
            on_http_error=self.on_http_error,
            is_terminal_event=self.is_terminal_sse_event,
            collect_message_id=[],
            extra_headers=headers,
        ):
            yield text

    def build_completion_url(self, session_id: str, state: dict[str, Any]) -> str:
        return f"{self.api_base}/api/v0/chat/completion"

    def build_completion_body(
        self,
        message: str,
        session_id: str,
        state: dict[str, Any],
    ) -> dict[str, Any]:
        parent_id = state.get("parent_message_id", 0)
        model = state.get("model", "deepseek-chat")
        thinking = state.get("thinking")
        if thinking is None:
            thinking = model in ("deepseek-reasoner", "deepseek-r1")
        search_enabled = state.get("web_search")
        if search_enabled is None:
            search_enabled = state.get("search_enabled", True)
        body = {
            "chat_session_id": session_id,
            "prompt": message,
            "ref_file_ids": [],
            "thinking_enabled": bool(thinking),
            "search_enabled": bool(search_enabled),
            "preempt": False,
        }
        if parent_id not in (None, 0, ""):
            body["parent_message_id"] = parent_id
        return body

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
            if isinstance(obj.get('response_message_id'), int):
                message_id = str(obj['response_message_id'])
            response = obj.get('v') if isinstance(obj.get('v'), dict) else None
            if isinstance(response, dict):
                nested = response.get('response') or {}
                mid = nested.get('message_id')
                if mid is not None:
                    message_id = str(mid)
            patch_path = obj.get('p')
            patch_value = obj.get('v')
            if patch_path == 'response/content' and obj.get('o') == 'APPEND' and isinstance(patch_value, str):
                texts.append(patch_value)
            elif isinstance(patch_value, str) and patch_path is None and len(obj) == 1:
                texts.append(patch_value)
            elif obj.get('code') and obj.get('msg'):
                error_message = f"{obj.get('code')}: {obj.get('msg')}"
        except (json.JSONDecodeError, TypeError):
            pass
        return (texts, message_id, error_message)

    def is_terminal_sse_event(self, payload: str) -> bool:
        return payload.strip() == "[DONE]"

    def build_chat_page_url(
        self,
        session_id: str,
        state: dict[str, Any],
    ) -> str | None:
        return f"{self.site.start_url}/a/chat/s/{session_id}"

    def init_session_state(
        self,
        state: dict[str, Any],
        workspace: dict[str, Any],
    ) -> None:
        state.setdefault("model", "deepseek-chat")
        state["parent_message_id"] = 0
        state["search_enabled"] = True

    def update_session_state(
        self,
        session_id: str,
        message_ids: list[str],
    ) -> None:
        if message_ids and session_id in self._session_state:
            self._session_state[session_id]["parent_message_id"] = message_ids[-1]


def register_deepseek_plugin() -> None:
    PluginRegistry.register(DeepSeekPlugin())
