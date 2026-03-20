"""
OpenAI 兼容路由：/{type}/v1/chat/completions、/{type}/v1/models，以及统一 /v1/...。
依赖注入 ChatHandler（由 app 组装）。
支持 ReAct：解析 Thought/Action/Action Input 格式并转为 OpenAI tool_calls，由 Cursor 执行。
"""

import json
import logging
import re
import time
import uuid as uuid_mod
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from core.api.chat_handler import ChatHandler
from core.plugin.base import PluginRegistry
from core.api.function_call import build_tool_calls_response
from core.api.conv_parser import extract_session_id_marker, strip_session_id_suffix
from core.api.react import (
    format_react_final_answer_content,
    format_react_prompt,
    parse_react_output,
    react_output_to_tool_calls,
)
from core.api.react_stream_parser import ReactStreamParser
from core.api.schemas import OpenAIChatRequest, extract_user_content

logger = logging.getLogger(__name__)


def get_chat_handler(request: Request) -> ChatHandler:
    """从 app state 取出 ChatHandler。"""
    handler = getattr(request.app.state, "chat_handler", None)
    if handler is None:
        raise HTTPException(status_code=503, detail="服务未就绪")
    return handler


def _model_catalog_for_type(type_name: str) -> list[dict[str, Any]]:
    plugin = PluginRegistry.get(type_name)
    if plugin is None:
        raise HTTPException(status_code=404, detail=f"未注册的 type: {type_name}")
    try:
        catalog = plugin.model_catalog()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    if not catalog:
        raise HTTPException(status_code=500, detail="model_mapping is not implemented")
    return catalog


def _model_entries(type_name: str, *, prefixed: bool) -> list[dict[str, Any]]:
    now = int(time.time())
    data: list[dict[str, Any]] = []
    for item in _model_catalog_for_type(type_name):
        local_id = str(item.get("id") or "").strip()
        if not local_id:
            continue
        model_id = f"{type_name}:{local_id}" if prefixed else local_id
        capabilities = item.get("capabilities") or {}
        entry = {
            "id": model_id,
            "object": "model",
            "created": now,
            "owned_by": type_name,
            "web2api": {
                "provider": type_name,
                "local_model": local_id,
                "provider_model_id": item.get("provider_model_id") or local_id,
                "thinking": capabilities.get("thinking"),
                "web_search": capabilities.get("web_search"),
            },
        }
        data.append(entry)
    return data


def _normalize_request_for_type(
    req: OpenAIChatRequest,
    *,
    explicit_type: str | None,
) -> tuple[str, OpenAIChatRequest]:
    prefixed_provider: str | None = None
    local_model = (req.model or "").strip()
    if ":" in local_model:
        prefixed_provider, local_model = local_model.split(":", 1)
        prefixed_provider = prefixed_provider.strip() or None
        local_model = local_model.strip()

    options = req.web2api.model_copy(deep=True) if req.web2api is not None else None
    option_provider = (options.provider or "").strip() if options else ""

    if explicit_type is not None:
        resolved_type = explicit_type
        if option_provider and option_provider != explicit_type:
            raise HTTPException(
                status_code=400,
                detail=f"web2api.provider={option_provider!r} 与路径 type={explicit_type!r} 不一致",
            )
        if prefixed_provider and prefixed_provider != explicit_type:
            raise HTTPException(
                status_code=400,
                detail=f"model 前缀 provider={prefixed_provider!r} 与路径 type={explicit_type!r} 不一致",
            )
    else:
        resolved_type = option_provider or prefixed_provider or ""
        if not resolved_type:
            raise HTTPException(
                status_code=400,
                detail="统一 /v1/chat/completions 需提供 web2api.provider 或带前缀的 model（如 glm:glm-5）",
            )

    if not local_model:
        catalog = _model_catalog_for_type(resolved_type)
        local_model = str(catalog[0].get("id") or "").strip()

    normalized = req.model_copy(deep=True)
    normalized.model = local_model
    if normalized.web2api is None:
        from core.api.schemas import Web2APIOptions

        normalized.web2api = Web2APIOptions(provider=resolved_type)
    else:
        normalized.web2api.provider = resolved_type
    return resolved_type, normalized


async def _handle_chat_completions(
    type_name: str,
    req: OpenAIChatRequest,
    handler: ChatHandler,
) -> Any:
    if not req.messages:
        raise HTTPException(
            status_code=400,
            detail="messages 不能为空",
        )

    has_tools = bool(req.tools)
    react_prompt_prefix = format_react_prompt(req.tools or []) if has_tools else ""
    content = extract_user_content(
        req.messages,
        has_tools=has_tools,
        react_prompt_prefix=react_prompt_prefix,
    )
    if not content.strip():
        raise HTTPException(
            status_code=400,
            detail="messages 中需至少有一条带 content 的 user 消息",
        )

    chat_id = f"chatcmpl-{uuid_mod.uuid4().hex[:24]}"
    created = int(time.time())
    model = req.model

    if req.stream:

        async def sse_stream() -> AsyncIterator[str]:
            try:
                parser = ReactStreamParser(
                    chat_id=chat_id,
                    model=model,
                    created=created,
                    has_tools=has_tools,
                )
                async for chunk in handler.stream_completion(type_name, req):
                    for sse in parser.feed(chunk):
                        yield sse
                for sse in parser.finish():
                    yield sse
            except ValueError as e:
                logger.warning("chat 请求参数错误: %s", e)
                err_sse = f"data: {json.dumps({'error': {'message': str(e), 'type': 'invalid_request_error'}}, ensure_ascii=False)}\n\n"
                yield err_sse
            except Exception as e:
                logger.exception("流式 chat 失败")
                err_sse = f"data: {json.dumps({'error': {'message': str(e), 'type': 'server_error'}}, ensure_ascii=False)}\n\n"
                yield err_sse

        return StreamingResponse(
            sse_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    full: list[str] = []
    try:
        async for chunk in handler.stream_completion(type_name, req):
            full.append(chunk)
    except Exception as e:
        logger.exception("chat/completions 失败")
        raise HTTPException(status_code=500, detail=str(e)) from e

    reply = "".join(full)
    tool_calls_list: list[dict[str, Any]] = []
    if has_tools:
        content_for_parse = strip_session_id_suffix(reply)
        parsed = parse_react_output(content_for_parse)
        tool_calls_list = react_output_to_tool_calls(parsed) if parsed else []
    if tool_calls_list:
        session_id_content = extract_session_id_marker(reply)
        thought_ns = ""
        if "Thought" in content_for_parse:
            m = re.search(
                r"Thought[:：]\s*(.+?)(?=\s*Action[:：]|$)",
                content_for_parse,
                re.DOTALL | re.I,
            )
            thought_ns = (m.group(1) or "").strip() if m else ""
        text_content = (
            f"<think>{thought_ns}</think>\n{session_id_content}".strip()
            if thought_ns
            else session_id_content
        )
        return build_tool_calls_response(
            tool_calls_list,
            chat_id,
            model,
            created,
            text_content=text_content,
        )

    content_reply = format_react_final_answer_content(reply) if has_tools else reply
    return {
        "id": chat_id,
        "object": "chat.completion",
        "created": created,
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content_reply},
                "finish_reason": "stop",
            }
        ],
    }


def create_router() -> APIRouter:
    """创建 v1 兼容路由，路径为 /{type}/v1/... 与统一 /v1/..."""
    router = APIRouter()

    @router.get("/v1/models")
    def list_all_models() -> dict[str, Any]:
        data: list[dict[str, Any]] = []
        for type_name in PluginRegistry.all_types():
            try:
                data.extend(_model_entries(type_name, prefixed=True))
            except HTTPException:
                continue
        return {"object": "list", "data": data}

    @router.get("/{type}/v1/models")
    def list_models(type: str) -> dict[str, Any]:
        return {"object": "list", "data": _model_entries(type, prefixed=False)}

    @router.post("/v1/chat/completions")
    async def unified_chat_completions(
        req: OpenAIChatRequest,
        handler: ChatHandler = Depends(get_chat_handler),
    ) -> Any:
        type_name, normalized = _normalize_request_for_type(req, explicit_type=None)
        return await _handle_chat_completions(type_name, normalized, handler)

    @router.post("/{type}/v1/chat/completions")
    async def chat_completions(
        type: str,
        req: OpenAIChatRequest,
        handler: ChatHandler = Depends(get_chat_handler),
    ) -> Any:
        type_name, normalized = _normalize_request_for_type(req, explicit_type=type)
        return await _handle_chat_completions(type_name, normalized, handler)

    return router
