"""Tinfoil catalog ids and the hosted-model goal command."""

from remote_dev_ctrl.hosted_goal import _parse_args
from remote_dev_ctrl.server.agent_registry import build_agent_command
from remote_dev_ctrl.server.inference import (
    classify_tinfoil_model,
    matches_llm_provider,
    source_for_model,
    wire_model_id,
)
from remote_dev_ctrl.server.model_catalog import rank_models
from remote_dev_ctrl.server.llm_providers import add_provider


def test_tinfoil_chat_model_is_prefixed_and_tagged():
    classified = classify_tinfoil_model({
        "modelName": "glm-5-3",
        "name": "GLM-5.3",
        "type": "chat",
        "toolCalling": True,
        "endpoint": "/v1/chat/completions",
        "endpoints": ["/v1/chat/completions"],
        "contextWindowTokens": 1_048_576,
        "multimodal": False,
        "chatConfig": {"reasoningConfig": {"supportsEffort": True}},
        "pricing": {"inputTokenPricePer1M": 1.8, "outputTokenPricePer1M": 5.75},
    })
    assert classified is not None
    assert classified["id"] == "tinfoil/glm-5-3"
    assert classified["provider"] == "tinfoil"
    assert classified["has_tools"] is True
    assert classified["has_reasoning"] is True
    assert "private" in classified["tags"]
    assert source_for_model(classified["id"]) == "tinfoil"
    assert wire_model_id(classified["id"]) == "glm-5-3"


def test_orchestrator_prompt_names_the_model_for_this_turn():
    from remote_dev_ctrl.server.intent import OrchestratorContext, build_system_prompt

    prompt = build_system_prompt(
        OrchestratorContext(),
        model="tinfoil/deepseek-v4-1-flash",
        provider="tinfoil",
    )
    assert "tinfoil/deepseek-v4-1-flash" in prompt
    assert "on `tinfoil`" in prompt
    assert "model_fast" in prompt


def test_a_pin_from_another_host_is_ignored():
    from remote_dev_ctrl.server.inference import pin_on_provider, same_provider_models

    assert pin_on_provider("google/gemini-2.5-flash", "tinfoil") == ""
    assert pin_on_provider("tinfoil/glm-5-3", "tinfoil") == "tinfoil/glm-5-3"
    catalog = [
        {"id": "tinfoil/glm-5-3", "source": "tinfoil"},
        {"id": "google/gemini-2.5-flash", "provider": "google"},
    ]
    assert same_provider_models("tinfoil/deepseek-v4-1-flash", catalog, "tinfoil") == ["tinfoil/glm-5-3"]


def test_custom_provider_ids_round_trip_and_stay_in_their_catalog():
    assert source_for_model("groq::llama-3.3-70b") == "groq"
    assert wire_model_id("groq::llama-3.3-70b") == "llama-3.3-70b"
    row = {"id": "groq::llama-3.3-70b", "source": "groq", "provider": "groq"}
    assert matches_llm_provider(row, "groq")
    assert not matches_llm_provider(row, "cloud")


def test_auto_router_buys_strength_inside_a_budget():
    models = [
        {"id": "cheap", "has_tools": True, "has_reasoning": False, "prompt_cost": 0.1 / 1_000_000, "completion_cost": 0.2 / 1_000_000, "context_length": 8000},
        {"id": "mid", "has_tools": True, "has_reasoning": True, "prompt_cost": 1 / 1_000_000, "completion_cost": 3 / 1_000_000, "context_length": 128000},
        {"id": "frontier", "has_tools": True, "has_reasoning": True, "prompt_cost": 15 / 1_000_000, "completion_cost": 60 / 1_000_000, "context_length": 200000},
    ]
    assert rank_models(models, "trivial")[0]["id"] == "cheap"
    assert rank_models(models, "reasoning")[0]["id"] == "mid"


def test_custom_provider_rejects_a_plain_http_host():
    try:
        add_provider("Example", "http://example.com/v1", "EXAMPLE_API_KEY")
    except ValueError as exc:
        assert "https" in str(exc)
    else:
        raise AssertionError("http provider was accepted")


def test_provider_scope_keeps_tinfoil_out_of_openrouter():
    rows = [
        {"id": "anthropic/claude", "provider": "anthropic"},
        {"id": "tinfoil/glm-5-3", "provider": "tinfoil", "source": "tinfoil"},
        {"id": "ollama/qwen", "provider": "ollama"},
        {"id": "~anthropic/claude", "provider": "~anthropic"},
    ]
    assert [row["id"] for row in rows if matches_llm_provider(row, "tinfoil")] == ["tinfoil/glm-5-3"]
    assert "tinfoil/glm-5-3" not in [row["id"] for row in rows if matches_llm_provider(row, "cloud")]
    assert "~anthropic/claude" in [row["id"] for row in rows if matches_llm_provider(row, "cloud")]


def test_non_chat_tinfoil_records_are_skipped():
    assert classify_tinfoil_model({
        "modelName": "whisper-large-v3-turbo",
        "type": "audio",
        "toolCalling": False,
        "endpoint": "/v1/audio/transcriptions",
    }) is None


def test_hosted_goal_command_names_the_model_and_not_a_secret():
    command = build_agent_command("hosted", "Fix the login bug", model="tinfoil/glm-5-3")
    assert "remote_dev_ctrl.hosted_goal" in command
    assert "tinfoil/glm-5-3" in command
    assert "Fix the login bug" in command
    assert "TINFOIL_API_KEY" not in command
    assert "sk-" not in command
    assert "--output" in command


def test_hosted_goal_parses_prompt_without_reading_a_key():
    args = _parse_args(["--prompt", "Add a test", "--model", "tinfoil/glm-5-3", "--output", "out.txt"])
    assert args.prompt == "Add a test"
    assert args.model == "tinfoil/glm-5-3"
    assert args.output == "out.txt"
