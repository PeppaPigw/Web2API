"""
MiniMax (agent.minimaxi.com) Chat Web2API 插件。

实测协议（2026-03-07）：
  1. 页面内置 axios 实例会自动补 query / yy / x-timestamp / x-signature
  2. 发消息：POST /matrix/api/v1/chat/send_msg
  3. 查询结果：POST /matrix/api/v1/chat/get_chat_detail
  4. chat_id 缺省 / null 时，服务端会创建新会话并返回新的 chat_id
"""

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any

from playwright.async_api import BrowserContext, Page

from core.plugin.base import BaseSitePlugin, PluginRegistry, SiteConfig
from core.plugin.helpers import apply_auth_cookies, apply_storage_auth, build_cookie_auth_entries

logger = logging.getLogger(__name__)

_MINIMAX_SEND_AND_POLL_JS = r'''
async ({ bindingName, chatId, prompt, modelName, modelType, thinking }) => {
  const send = globalThis[bindingName];
  try {
    if (!window.__mm_req) {
      window.webpackChunk_N_E.push([[Math.random()], {}, (req) => { window.__mm_req = req; }]);
    }
    const req = window.__mm_req;
    const api = req(33993).ZP;
    const body = {
      msg_type: 1,
      text: prompt,
      chat_type: 2,
      attachments: [],
      selected_mcp_tools: [],
      sub_agent_ids: thinking ? [340123961561243,340123961561244,340123961561245,355305220752206,365281926365256] : [],
      model_option: {
        display_name: modelName,
        model_type: modelType,
      },
    };
    if (chatId !== undefined) {
      body.chat_id = chatId;
    }
    const sendRes = await api.post('/matrix/api/v1/chat/send_msg', body);
    const result = sendRes.data || sendRes;
    const realChatId = result.chat_id;
    const userMsgId = result.msg_id || 0;
    let emitted = '';
    for (let round = 0; round < 240; round += 1) {
      const detailRes = await api.post('/matrix/api/v1/chat/get_chat_detail', { chat_id: realChatId });
      const detail = detailRes.data || detailRes;
      const messages = detail.messages || [];
      const assistantMessages = messages.filter((msg) => msg.msg_type === 2 && Number(msg.msg_id) > Number(userMsgId));
      const assistant = assistantMessages.length ? assistantMessages[assistantMessages.length - 1] : null;
      const content = assistant && assistant.msg_content ? String(assistant.msg_content) : '';
      if (content && content.length > emitted.length) {
        await send(content.slice(emitted.length));
        emitted = content;
      }
      const finished = messages.some((msg) => msg.msg_type === 3 && Number(msg.msg_id) > Number(userMsgId));
      if (finished && assistant) {
        await send('__meta__:' + JSON.stringify({ chatId: realChatId, userMsgId, assistantMsgId: assistant.msg_id || null }));
        break;
      }
      await new Promise((resolve) => setTimeout(resolve, 500));
    }
  } catch (error) {
    const msg = error && error.message ? error.message : String(error);
    await send('__error__:' + msg);
  }
  await send('__done__');
}
'''


class MiniMaxPlugin(BaseSitePlugin):
    """MiniMax Chat Web2API 插件。"""

    type_name = 'minimax'

    site = SiteConfig(
        start_url='https://agent.minimaxi.com',
        api_base='https://agent.minimaxi.com',
        cookie_name='_token',
        cookie_domain='agent.minimaxi.com',
        auth_keys=['_token', 'token', 'session'],
    )

    def model_mapping(self) -> dict[str, str] | None:
        return {
            'minimax-m2.5': 'minimax-m2.5',
            'minimax': 'minimax-m2.5',
            'abab7-chat': 'abab7-chat',
            'abab6.5s-chat': 'abab6.5s-chat',
            'abab6.5-chat': 'abab6.5-chat',
        }

    def model_catalog(self) -> list[dict[str, Any]]:
        return [
            {'id': 'minimax-m2.5', 'provider_model_id': 'minimax-m2.5', 'capabilities': {'thinking': True, 'web_search': False}},
            {'id': 'abab7-chat', 'provider_model_id': 'abab7-chat', 'capabilities': {'thinking': False, 'web_search': False}},
            {'id': 'abab6.5s-chat', 'provider_model_id': 'abab6.5s-chat', 'capabilities': {'thinking': False, 'web_search': False}},
            {'id': 'abab6.5-chat', 'provider_model_id': 'abab6.5-chat', 'capabilities': {'thinking': False, 'web_search': False}},
        ]

    async def apply_auth(
        self,
        context: BrowserContext,
        page: Page,
        auth: dict[str, Any],
        *,
        reload: bool = True,
        **kwargs: Any,
    ) -> None:
        cookies = build_cookie_auth_entries(auth, self.site.cookie_name, self.site.auth_keys, self.site.cookie_domain)
        if cookies:
            await apply_auth_cookies(context, page, cookies, reload=False)
        local_storage = auth.get('local_storage') if isinstance(auth.get('local_storage'), dict) else None
        session_storage = auth.get('session_storage') if isinstance(auth.get('session_storage'), dict) else None
        await apply_storage_auth(page, local_storage, session_storage)

    async def fetch_workspace(self, context: BrowserContext) -> dict[str, Any] | None:
        return {}

    async def create_session(self, context: BrowserContext, workspace: dict[str, Any]) -> str | None:
        return None

    async def create_conversation(
        self,
        context: BrowserContext,
        page: Page,
        **kwargs: Any,
    ) -> str | None:
        session_id = f'minimax-{uuid.uuid4().hex}'
        state: dict[str, Any] = {'workspace': {}, 'remote_chat_id': None}
        for key in ('timezone', 'model', 'thinking', 'web_search'):
            if kwargs.get(key) is not None:
                state[key] = kwargs[key]
        self.init_session_state(state, state['workspace'])
        self._session_state[session_id] = state
        return session_id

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

        model = state.get('model', 'minimax-m2.5')
        thinking = state.get('thinking')
        if thinking is None:
            thinking = model == 'minimax-m2.5'
        model_name = 'MiniMax-M2.5' if model == 'minimax-m2.5' else model
        model_type = 501 if model == 'minimax-m2.5' else 0

        binding_name = 'sendChunk_' + (kwargs.get('request_id') or 'minimax')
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
                    _MINIMAX_SEND_AND_POLL_JS,
                    {
                        'bindingName': binding_name,
                        'chatId': state.get('remote_chat_id'),
                        'prompt': message,
                        'modelName': model_name,
                        'modelType': model_type,
                        'thinking': bool(thinking),
                    },
                )
            )
            while True:
                item = await queue.get()
                if item == '__done__':
                    break
                if item.startswith('__error__:'):
                    raise RuntimeError(item[10:])
                if item.startswith('__meta__:'):
                    try:
                        meta = json.loads(item[9:])
                    except json.JSONDecodeError:
                        meta = {}
                    if meta.get('chatId') is not None:
                        state['remote_chat_id'] = int(meta['chatId'])
                    continue
                yield item
            await eval_task
        finally:
            try:
                await cdp.detach()
            except Exception:
                pass

    def build_completion_url(self, session_id: str, state: dict[str, Any]) -> str:
        return f'{self.api_base}/matrix/api/v1/chat/send_msg'

    def build_completion_body(self, message: str, session_id: str, state: dict[str, Any]) -> dict[str, Any]:
        return {}

    def parse_sse_event(self, payload: str) -> tuple[list[str], str | None, str | None]:
        return ([], None, None)

    def build_chat_page_url(self, session_id: str, state: dict[str, Any]) -> str | None:
        remote_id = state.get('remote_chat_id')
        if remote_id:
            return f'{self.site.start_url}/chat?id={remote_id}'
        return f'{self.site.start_url}/chat'

    def init_session_state(self, state: dict[str, Any], workspace: dict[str, Any]) -> None:
        state.setdefault('model', 'minimax-m2.5')
        state.setdefault('thinking', state.get('model') == 'minimax-m2.5')
        state.setdefault('web_search', False)
        state.setdefault('remote_chat_id', None)


def register_minimax_plugin() -> None:
    PluginRegistry.register(MiniMaxPlugin())
