from app.config import Settings


def test_ai_pipelines_can_use_independent_providers(monkeypatch):
    monkeypatch.setenv("PREPROCESS_AI_PROVIDER", "deepseek")
    monkeypatch.delenv("PREPROCESS_AI_BASE_URL", raising=False)
    monkeypatch.delenv("PREPROCESS_AI_MODEL", raising=False)
    monkeypatch.setenv("PREPROCESS_AI_API_KEY", "preprocess-secret")
    monkeypatch.setenv("PLAYBACK_AI_PROVIDER", "openai")
    monkeypatch.delenv("PLAYBACK_AI_BASE_URL", raising=False)
    monkeypatch.delenv("PLAYBACK_AI_MODEL", raising=False)
    monkeypatch.setenv("PLAYBACK_AI_API_KEY", "playback-secret")

    configured = Settings.from_env()

    assert configured.preprocess_ai.provider == "deepseek"
    assert configured.preprocess_ai.base_url == "https://api.deepseek.com/v1"
    assert configured.preprocess_ai.model == "deepseek-v4-flash"
    assert configured.preprocess_ai.api_key == "preprocess-secret"
    assert configured.playback_ai.provider == "openai"
    assert configured.playback_ai.base_url == "https://api.openai.com/v1"
    assert configured.playback_ai.model == "gpt-4.1-mini"
    assert configured.playback_ai.api_key == "playback-secret"


def test_minimax_uses_official_openai_compatible_defaults(monkeypatch):
    monkeypatch.setenv("PLAYBACK_AI_PROVIDER", "minimax")
    monkeypatch.delenv("PLAYBACK_AI_BASE_URL", raising=False)
    monkeypatch.delenv("PLAYBACK_AI_MODEL", raising=False)

    configured = Settings.from_env()

    assert configured.playback_ai.base_url == "https://api.minimaxi.com/v1"
    assert configured.playback_ai.model == "MiniMax-M2.7"
    assert configured.playback_ai.api_key == ""
