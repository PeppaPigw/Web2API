"""
Zhipu GLM (chat.z.ai / Zhipu AI) Chat Web2API 插件。

实测协议（2026-03-07）：
  1. create_conversation: POST /api/v1/chats/new  body={"chat": {"model": "glm-5"}}
  2. stream_completion: POST /api/v2/chat/completions?{urlParams}&signature_timestamp={ts}
     需要请求头：Authorization / X-FE-Version / X-Signature / Accept-Language
  3. 签名由页面前端模块计算：
     - 查询串由前端函数生成
     - X-Signature = sign(sortedPayload, prompt, timestamp)
  4. SSE 数据格式：
     data: {"type":"chat:completion","data":{"delta_content":"...","phase":"thinking"|"answer"}}
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from typing import Any

from playwright.async_api import BrowserContext, Page

from core.plugin.base import BaseSitePlugin, PluginRegistry, SiteConfig

logger = logging.getLogger(__name__)

_GLM_SIGNER_JS = r'''
async ({ prompt, sessionId, model, parentMessageId, thinking, webSearch, timezone }) => {
  const findChunk = (name) => performance.getEntriesByType('resource')
    .map((entry) => entry.name)
    .find((url) => url.includes(name) && url.endsWith('.js'));
  const sigChunk = findChunk('CAm9rDEa.js');
  if (!sigChunk) throw new Error('GLM signature chunk not found');
  const mod = await import(sigChunk);
  const auth = await (await fetch('/api/v1/auths/')).json();
  const info = mod.b0();
  const sig = mod.b1(info.sortedPayload, prompt.trim(), info.timestamp);
  const feVersionUrl = performance.getEntriesByType('resource')
    .map((entry) => entry.name)
    .find((url) => url.includes('/prod-fe-') && url.includes('/_app/immutable/entry/app.'));
  const feVersionMatch = feVersionUrl && feVersionUrl.match(/prod-fe-[^/]+/);
  const now = new Date();
  const pad = (n) => String(n).padStart(2, '0');
  const localTime = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())} ${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())}`;
  const weekday = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'][now.getDay()];
  const body = {
    stream: true,
    model,
    messages: [{ role: 'user', content: prompt }],
    signature_prompt: prompt,
    params: {},
    extra: {},
    features: {
      image_generation: false,
      web_search: !!webSearch,
      auto_web_search: false,
      preview_mode: true,
      flags: [],
      enable_thinking: !!thinking,
    },
    variables: {
      '{{USER_NAME}}': auth.name || 'User',
      '{{USER_LOCATION}}': 'Unknown',
      '{{CURRENT_DATETIME}}': localTime,
      '{{CURRENT_DATE}}': localTime.slice(0, 10),
      '{{CURRENT_TIME}}': localTime.slice(11),
      '{{CURRENT_WEEKDAY}}': weekday,
      '{{CURRENT_TIMEZONE}}': timezone || Intl.DateTimeFormat().resolvedOptions().timeZone || 'Asia/Shanghai',
      '{{USER_LANGUAGE}}': navigator.language || 'zh-CN',
    },
    chat_id: sessionId,
    id: crypto.randomUUID(),
    current_user_message_id: crypto.randomUUID(),
    background_tasks: {
      title_generation: true,
      tags_generation: true,
    },
  };
  if (parentMessageId) {
    body.current_user_message_parent_id = parentMessageId;
  }
  return {
    query: `${info.urlParams}&signature_timestamp=${sig.timestamp}`,
    body: JSON.stringify(body),
    headers: {
      Authorization: `Bearer ${auth.token}`,
      'Accept-Language': navigator.language || 'zh-CN',
      'X-FE-Version': feVersionMatch ? feVersionMatch[0] : 'prod-fe-1.0.252',
      'X-Signature': sig.signature,
    },
  };
}
'''

_GLM_STREAM_JS = r'''
async ({ bindingName, query, headers, body }) => {
  const send = globalThis[bindingName];
  try {
    const response = await fetch('/api/v2/chat/completions?' + query, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        ...(headers || {}),
      },
      body,
    });
    if (!response.ok) {
      await send('__error__:' + await response.text());
      await send('__done__');
      return;
    }
    if (!response.body) {
      await send('__error__:No response body');
      await send('__done__');
      return;
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value);
      const parts = buffer.split('\n\n');
      buffer = parts.pop() || '';
      for (const part of parts) {
        for (const line of part.split('\n')) {
          const trimmed = line.trim();
          if (!trimmed.startsWith('data:')) continue;
          const payload = trimmed.slice(5).trim();
          if (!payload || payload === '[DONE]') continue;
          const obj = JSON.parse(payload);
          const data = obj.data || {};
          if (data.delta_content && data.phase === 'answer') {
            await send(data.delta_content);
          }
        }
      }
    }
  } catch (error) {
    const msg = error && error.message ? error.message : String(error);
    await send('__error__:' + msg);
  }
  await send('__done__');
}
'''

_GLM_CREATE_CHAT_JS = r'''
async ({ model }) => {
  const auth = await (await fetch('/api/v1/auths/')).json();
  const response = await fetch('/api/v1/chats/new', {
    method: 'POST',
    headers: {
      Authorization: `Bearer ${auth.token}`,
      'Content-Type': 'application/json',
      'Accept-Language': navigator.language || 'zh-CN',
    },
    body: JSON.stringify({ chat: model ? { model } : {} }),
  });
  if (!response.ok) {
    throw new Error(await response.text());
  }
  const data = await response.json();
  return {
    id: data.id,
    user_id: auth.id || '',
    user_name: auth.name || '',
  };
}
'''


class GLMPlugin(BaseSitePlugin):
    type_name = 'glm'

    site = SiteConfig(
        start_url='https://chat.z.ai',
        api_base='https://chat.z.ai',
        cookie_name='token',
        cookie_domain='chat.z.ai',
        auth_keys=['token', 'session_token'],
    )

    def model_mapping(self) -> dict[str, str] | None:
        return {
            'glm-4-plus': 'glm-5',
            'glm-5': 'glm-5',
            'glm-4.7': 'glm-4.7',
            'glm-4.6v': 'glm-4.6v',
            'glm-4.6': 'GLM-4-6-API-V1',
            'glm-4.5-air': '0727-106B-API',
            'glm-4-flash': 'glm-4-flash',
        }

    def model_catalog(self) -> list[dict[str, Any]]:
        return [
            {'id': 'glm-5', 'provider_model_id': 'glm-5', 'capabilities': {'thinking': True, 'web_search': True}},
            {'id': 'glm-4.7', 'provider_model_id': 'glm-4.7', 'capabilities': {'thinking': True, 'web_search': True}},
            {'id': 'glm-4.6v', 'provider_model_id': 'glm-4.6v', 'capabilities': {'thinking': True, 'web_search': False}},
            {'id': 'glm-4.6', 'provider_model_id': 'GLM-4-6-API-V1', 'capabilities': {'thinking': True, 'web_search': True}},
            {'id': 'glm-4.5-air', 'provider_model_id': '0727-106B-API', 'capabilities': {'thinking': True, 'web_search': False}},
            {'id': 'glm-4-flash', 'provider_model_id': 'glm-4-flash', 'capabilities': {'thinking': False, 'web_search': False}},
        ]

    def build_auth_cookies(self, auth: dict[str, Any]) -> list[dict[str, Any]]:
        token = str(auth.get('token') or '').strip()
        if not token:
            return []
        return super().build_auth_cookies(auth)

    def build_auth_storage(
        self,
        auth: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        local_storage = auth.get('local_storage') if isinstance(auth.get('local_storage'), dict) else {}
        token = str(auth.get('token') or auth.get('session_token') or '').strip()
        if token and 'token' not in local_storage:
            local_storage = {**local_storage, 'token': token}
        session_storage = auth.get('session_storage') if isinstance(auth.get('session_storage'), dict) else None
        return (local_storage or None, session_storage)

    async def fetch_workspace(self, context: BrowserContext) -> dict[str, Any] | None:
        return {}

    async def create_session(self, context: BrowserContext, workspace: dict[str, Any]) -> str | None:
        return None

    async def create_conversation(self, context: BrowserContext, page: Page, **kwargs: Any) -> str | None:
        model = kwargs.get('model') or 'glm-5'
        provider_model = self.model_mapping().get(model, model)
        data = await page.evaluate(_GLM_CREATE_CHAT_JS, {'model': provider_model})
        conv_id = data.get('id') if isinstance(data, dict) else None
        if not conv_id:
            return None
        state: dict[str, Any] = {'workspace': {'user_id': str((data or {}).get('user_id') or ''), 'user_name': str((data or {}).get('user_name') or '')}}
        for key in ('timezone', 'model', 'thinking', 'web_search'):
            if kwargs.get(key) is not None:
                state[key] = kwargs[key]
        self.init_session_state(state, state['workspace'])
        self._session_state[conv_id] = state
        return conv_id

    async def stream_completion(self, context: BrowserContext, page: Page, session_id: str, message: str, **kwargs: Any) -> AsyncIterator[str]:
        state = self._session_state.get(session_id)
        if not state:
            raise RuntimeError(f'未知会话 ID: {session_id}')
        for key in ('model', 'timezone', 'thinking', 'web_search'):
            if kwargs.get(key) is not None:
                state[key] = kwargs[key]

        model = state.get('model', 'glm-5')
        provider_model = self.model_mapping().get(model, model)
        thinking = state.get('thinking')
        if thinking is None:
            thinking = True
        web_search = state.get('web_search')
        if web_search is None:
            web_search = provider_model in {'glm-5', 'glm-4.7', 'GLM-4-6-API-V1'}

        prepared = await page.evaluate(
            _GLM_SIGNER_JS,
            {
                'prompt': message,
                'sessionId': session_id,
                'model': provider_model,
                'parentMessageId': state.get('parent_message_id'),
                'thinking': bool(thinking),
                'webSearch': bool(web_search),
                'timezone': state.get('timezone') or 'Asia/Shanghai',
            },
        )
        binding_name = 'sendChunk_' + (kwargs.get('request_id') or 'glm')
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
                    _GLM_STREAM_JS,
                    {
                        'bindingName': binding_name,
                        'query': prepared['query'],
                        'headers': prepared.get('headers') or {},
                        'body': prepared.get('body') or '{}',
                    },
                )
            )
            while True:
                item = await queue.get()
                if item == '__done__':
                    break
                if item.startswith('__error__:'):
                    raise RuntimeError(item[10:])
                logger.info('[glm] answer-chunk=%r', item[:120])
                yield item
            await eval_task
        finally:
            try:
                await cdp.detach()
            except Exception:
                pass

        state['parent_message_id'] = json.loads(prepared.get('body') or '{}').get('current_user_message_id')

    def build_completion_url(self, session_id: str, state: dict[str, Any]) -> str:
        return f'{self.api_base}/api/v2/chat/completions'

    def build_completion_body(self, message: str, session_id: str, state: dict[str, Any]) -> dict[str, Any]:
        return {}

    def parse_sse_event(self, payload: str) -> tuple[list[str], str | None, str | None]:
        return ([], None, None)

    def is_terminal_sse_event(self, payload: str) -> bool:
        return payload.strip() == '[DONE]'

    def build_chat_page_url(self, session_id: str, state: dict[str, Any]) -> str | None:
        return f'{self.site.start_url}/c/{session_id}'

    def init_session_state(self, state: dict[str, Any], workspace: dict[str, Any]) -> None:
        state.setdefault('model', 'glm-5')
        state.setdefault('thinking', True)
        state.setdefault('web_search', True)
        state.setdefault('parent_message_id', None)


def register_glm_plugin() -> None:
    PluginRegistry.register(GLMPlugin())
