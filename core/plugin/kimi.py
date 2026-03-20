"""
Kimi (Moonshot AI) Chat Web2API 插件。

实测协议（2026-03-07）：
  1. create_conversation: POST /api/chat 需带 Authorization: Bearer <access_token>
  2. stream_completion: 通过前端 common bundle 注入的 connect transport 调用
     `kimi.chat.v1.ChatService.chat`
  3. 新站点域名为 https://www.kimi.com
  4. 推荐认证：`auth.local_storage.access_token` / `auth.local_storage.refresh_token`
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from typing import Any

from playwright.async_api import BrowserContext, Page

from core.plugin.base import BaseSitePlugin, PluginRegistry, SiteConfig

logger = logging.getLogger(__name__)

_KIMI_CREATE_CHAT_JS = r'''
async ({ name }) => {
  const token = localStorage.getItem('access_token') || '';
  const response = await fetch('/api/chat', {
    method: 'POST',
    headers: {
      'content-type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify({ name, is_example: false }),
  });
  if (!response.ok) {
    throw new Error(await response.text());
  }
  return await response.json();
}
'''

_KIMI_STREAM_JS = r'''
async ({ bindingName, chatId, parentId, prompt, thinking, webSearch }) => {
  const send = globalThis[bindingName];
  try {
    const mod = await import('https://statics.moonshot.cn/kimi-web-seo/assets/common-B6OQMJm1.js');
    let provided = null;
    const fakeApp = { provide(_key, value) { provided = value; } };
    mod.iz(fakeApp, { value: navigator.language || 'zh-CN' });

    const tools = [];
    if (webSearch) {
      tools.push({
        $typeName: 'kimi.gateway.chat.v1.Tool',
        type: 1,
        metadata: {
          case: 'search',
          value: { $typeName: 'kimi.gateway.chat.v1.Tool.Search', force: false },
        },
        name: '',
      });
    }

    const req = {
      chatId,
      kimiplusId: '',
      scenario: 9,
      tools,
      message: {
        id: '',
        parentId: parentId || '',
        childrenMessageIds: [],
        role: 2,
        blocks: [
          {
            id: '',
            messageId: '',
            content: {
              case: 'text',
              value: { content: prompt },
            },
          },
        ],
        scenario: 9,
        labels: [],
      },
      options: {
        thinking: !!thinking,
      },
    };

    async function* input() {
      yield req;
    }

    const res = await provided.kimi.stream(
      mod.fi.method.chat,
      undefined,
      undefined,
      new Headers(),
      input(),
      undefined,
    );

    for await (const item of res.message) {
      await send(JSON.stringify(item, (_, value) => typeof value === 'bigint' ? value.toString() : value));
    }
  } catch (error) {
    const msg = error && error.message ? error.message : String(error);
    await send('__error__:' + msg);
  }
  await send('__done__');
}
'''


class KimiPlugin(BaseSitePlugin):
    """Kimi Chat Web2API 插件。优先使用 localStorage access_token。"""

    type_name = 'kimi'

    site = SiteConfig(
        start_url='https://www.kimi.com',
        api_base='https://www.kimi.com',
        cookie_name='kimi-auth',
        cookie_domain='.kimi.com',
        auth_keys=['kimi-auth', 'access_token', 'accessToken', 'token'],
    )

    def model_mapping(self) -> dict[str, str] | None:
        return {
            'kimi': 'kimi',
            'kimi-k2': 'kimi',
            'kimi-k1.5': 'kimi-k1.5-long',
            'kimi-k1-5': 'kimi-k1.5-long',
            'kimi-thinking': 'kimi',
        }

    def model_catalog(self) -> list[dict[str, Any]]:
        return [
            {'id': 'kimi', 'provider_model_id': 'kimi', 'capabilities': {'thinking': False, 'web_search': False}},
            {'id': 'kimi-k2', 'provider_model_id': 'kimi', 'capabilities': {'thinking': False, 'web_search': False}},
            {'id': 'kimi-k1.5', 'provider_model_id': 'kimi-k1.5-long', 'capabilities': {'thinking': False, 'web_search': False}},
            {'id': 'kimi-thinking', 'provider_model_id': 'kimi', 'capabilities': {'thinking': True, 'web_search': False}},
        ]

    def build_auth_cookies(self, auth: dict[str, Any]) -> list[dict[str, Any]]:
        token = str(auth.get('kimi-auth') or '').strip()
        if not token:
            return []
        return super().build_auth_cookies(auth)

    def build_auth_storage(
        self,
        auth: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        local_storage = auth.get('local_storage') if isinstance(auth.get('local_storage'), dict) else {}
        access_token = str(auth.get('access_token') or auth.get('token') or '').strip()
        refresh_token = str(auth.get('refresh_token') or '').strip()
        if access_token and 'access_token' not in local_storage:
            local_storage = {**local_storage, 'access_token': access_token}
        if refresh_token and 'refresh_token' not in local_storage:
            local_storage = {**local_storage, 'refresh_token': refresh_token}
        session_storage = auth.get('session_storage') if isinstance(auth.get('session_storage'), dict) else None
        return (local_storage or None, session_storage)

    async def fetch_workspace(self, context: BrowserContext) -> dict[str, Any] | None:
        return {}

    async def create_session(
        self,
        context: BrowserContext,
        workspace: dict[str, Any],
    ) -> str | None:
        return None

    async def create_conversation(
        self,
        context: BrowserContext,
        page: Page,
        **kwargs: Any,
    ) -> str | None:
        data = await page.evaluate(_KIMI_CREATE_CHAT_JS, {'name': 'Web2API'})
        chat_id = data.get('id') if isinstance(data, dict) else None
        if not chat_id:
            return None
        state: dict[str, Any] = {'workspace': {}}
        for key in ('timezone', 'model', 'thinking', 'web_search'):
            if kwargs.get(key) is not None:
                state[key] = kwargs[key]
        self.init_session_state(state, state['workspace'])
        self._session_state[chat_id] = state
        return chat_id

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

        binding_name = 'sendChunk_' + (kwargs.get('request_id') or 'kimi')
        queue: asyncio.Queue[str] = asyncio.Queue()
        cdp = await context.new_cdp_session(page)

        def on_binding_called(event: dict[str, Any]) -> None:
            if event.get('name') == binding_name:
                payload = event.get('payload', '')
                queue.put_nowait(payload if isinstance(payload, str) else str(payload))

        cdp.on('Runtime.bindingCalled', on_binding_called)
        await cdp.send('Runtime.addBinding', {'name': binding_name})
        try:
            eval_task = asyncio.create_task(
                page.evaluate(
                    _KIMI_STREAM_JS,
                    {
                        'bindingName': binding_name,
                        'chatId': session_id,
                        'parentId': state.get('parent_message_id') or '',
                        'prompt': message,
                        'thinking': bool(state.get('thinking', state.get('model') == 'kimi-thinking')),
                        'webSearch': bool(state.get('web_search', False)),
                    },
                )
            )
            while True:
                item = await queue.get()
                if item == '__done__':
                    break
                if item.startswith('__error__:'):
                    raise RuntimeError(item[10:])
                obj = json.loads(item)
                event = obj.get('event') or {}
                case = event.get('case')
                value = event.get('value') or {}
                if case == 'message' and value.get('role') == 3 and value.get('id'):
                    state['parent_message_id'] = value['id']
                if case == 'block':
                    content = value.get('content') or {}
                    if content.get('case') == 'text':
                        block_value = content.get('value') or {}
                        text = block_value.get('content') or ''
                        if text:
                            yield text
            await eval_task
        finally:
            try:
                await cdp.detach()
            except Exception:
                pass

    def build_completion_url(self, session_id: str, state: dict[str, Any]) -> str:
        return f'{self.api_base}/apiv2/kimi.gateway.chat.v1.ChatService/Chat'

    def build_completion_body(
        self,
        message: str,
        session_id: str,
        state: dict[str, Any],
    ) -> dict[str, Any]:
        return {}

    def parse_sse_event(
        self,
        payload: str,
    ) -> tuple[list[str], str | None, str | None]:
        return ([], None, None)

    def build_chat_page_url(
        self,
        session_id: str,
        state: dict[str, Any],
    ) -> str | None:
        return f'{self.site.start_url}/chat/{session_id}'

    def init_session_state(
        self,
        state: dict[str, Any],
        workspace: dict[str, Any],
    ) -> None:
        state.setdefault('model', 'kimi')
        state.setdefault('thinking', state.get('model') == 'kimi-thinking')
        state.setdefault('web_search', False)
        state.setdefault('parent_message_id', '')


def register_kimi_plugin() -> None:
    PluginRegistry.register(KimiPlugin())
