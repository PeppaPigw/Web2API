from core.api.routes import _model_entries, _normalize_request_for_type
from core.api.schemas import OpenAIChatRequest, OpenAIMessage, Web2APIOptions
from core.plugin.base import PluginRegistry
from core.plugin.deepseek import register_deepseek_plugin
from core.plugin.glm import register_glm_plugin
from core.plugin.kimi import register_kimi_plugin
from core.plugin.longcat import register_longcat_plugin
from core.plugin.yuanbao import register_yuanbao_plugin


def setup_module() -> None:
    PluginRegistry._plugins = {}
    register_deepseek_plugin()
    register_yuanbao_plugin()
    register_kimi_plugin()
    register_glm_plugin()
    register_longcat_plugin()


def test_normalize_request_for_unified_route_with_prefixed_model() -> None:
    req = OpenAIChatRequest(
        model="glm:glm-5",
        messages=[OpenAIMessage(role="user", content="hi")],
    )
    type_name, normalized = _normalize_request_for_type(req, explicit_type=None)
    assert type_name == "glm"
    assert normalized.model == "glm-5"
    assert normalized.web2api is not None
    assert normalized.web2api.provider == "glm"


def test_normalize_request_prefers_explicit_provider() -> None:
    req = OpenAIChatRequest(
        model="glm-5",
        messages=[OpenAIMessage(role="user", content="hi")],
        web2api=Web2APIOptions(provider="glm", thinking=True, web_search=False),
    )
    type_name, normalized = _normalize_request_for_type(req, explicit_type=None)
    assert type_name == "glm"
    assert normalized.model == "glm-5"
    assert normalized.web2api is not None
    assert normalized.web2api.thinking is True
    assert normalized.web2api.web_search is False


def test_model_entries_include_prefixed_ids_and_capabilities() -> None:
    data = _model_entries("deepseek", prefixed=True)
    ids = {item["id"] for item in data}
    assert "deepseek:deepseek-chat" in ids
    reasoner = next(item for item in data if item["id"] == "deepseek:deepseek-reasoner")
    assert reasoner["web2api"]["provider"] == "deepseek"
    assert reasoner["web2api"]["thinking"] is True
