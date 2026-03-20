from core.plugin.deepseek import DeepSeekPlugin
from core.plugin.glm import GLMPlugin
from core.plugin.kimi import KimiPlugin
from core.plugin.longcat import LongCatPlugin
from core.plugin.minimax import MiniMaxPlugin


def test_deepseek_payload_matches_live_capture() -> None:
    plugin = DeepSeekPlugin()
    state = {"model": "deepseek-chat", "parent_message_id": 4, "search_enabled": True}
    body = plugin.build_completion_body("hello", "conv-1", state)
    assert body == {
        "chat_session_id": "conv-1",
        "parent_message_id": 4,
        "prompt": "hello",
        "ref_file_ids": [],
        "thinking_enabled": False,
        "search_enabled": True,
        "preempt": False,
    }

    state["model"] = "deepseek-reasoner"
    assert plugin.build_completion_body("hello", "conv-1", state)["thinking_enabled"] is True

    state2 = {}
    plugin.init_session_state(state2, {})
    assert state2["parent_message_id"] == 0
    assert state2["search_enabled"] is True


def test_longcat_payload_matches_live_capture() -> None:
    plugin = LongCatPlugin()
    state = {}
    plugin.init_session_state(state, {})
    assert plugin.site.cookie_name == "passport_token_key"
    assert plugin.build_completion_url("conv-2", state) == "https://longcat.chat/api/v1/chat-completion-V2"
    assert plugin.build_completion_body("hello", "conv-2", state) == {
        "conversationId": "conv-2",
        "content": "hello",
        "agentId": "1",
        "files": [],
        "creationParam": {},
        "reasonEnabled": 0,
        "searchEnabled": 0,
        "parentMessageId": 0,
        "location": [],
    }

    state["model"] = "longcat-reasoner"
    plugin.init_session_state(state, {})
    state["parent_message_id"] = 2
    body = plugin.build_completion_body("hello", "conv-2", state)
    assert body["reasonEnabled"] == 1
    assert body["parentMessageId"] == 2


def test_kimi_defaults_match_current_site() -> None:
    plugin = KimiPlugin()
    assert plugin.site.start_url == "https://www.kimi.com"
    assert plugin.site.api_base == "https://www.kimi.com"
    assert plugin.site.cookie_name == "kimi-auth"
    assert "access_token" in plugin.site.auth_keys


def test_glm_mapping_includes_live_models() -> None:
    mapping = GLMPlugin().model_mapping() or {}
    assert mapping["glm-4-flash"] == "glm-4-flash"
    assert "glm-4-plus" in mapping



def test_minimax_defaults_match_new_domain() -> None:
    plugin = MiniMaxPlugin()
    assert plugin.site.start_url == "https://agent.minimaxi.com"
    assert plugin.site.api_base == "https://agent.minimaxi.com"
    assert plugin.site.cookie_domain == "agent.minimaxi.com"
    assert plugin.model_mapping()["minimax-m2.5"] == "minimax-m2.5"
