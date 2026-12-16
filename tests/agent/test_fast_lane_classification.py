"""Behaviour contracts for the deterministic fast-lane classifier (card t_87d502da).

The predicate must keep every request that plausibly needs tools, external state or
files on the ordinary route; only self-contained text requests take the short path.
"""

from agent.fast_lane import (
    FastLaneConfig, fast_lane_eligible, load_fast_lane_config, needs_tools,
    resolve_fast_runtime,
)


class TestNeedsTools:
    def test_plain_spravka_is_simple(self):
        assert needs_tools("Что такое рефакторинг простыми словами?") is False

    def test_letter_draft_is_simple(self):
        assert needs_tools("Напиши письмо-благодарность поставщику за оперативную поставку.") is False

    def test_translation_is_simple(self):
        assert needs_tools("Переведи на английский: Спасибо за быструю обратную связь.") is False

    def test_short_explanation_is_simple(self):
        assert needs_tools("Объясни, чем отличается TCP от UDP, в трёх предложениях.") is False

    def test_web_lookup_needs_tools(self):
        assert needs_tools("Найди в интернете, сколько стоит подписка на Notion.") is True

    def test_url_needs_tools(self):
        assert needs_tools("Что написано на странице https://example.com/pricing ?") is True

    def test_file_path_needs_tools(self):
        assert needs_tools("Прочитай отчёт /home/hermes/report.md и перескажи.") is True

    def test_execution_needs_tools(self):
        assert needs_tools("Запусти тесты и почини упавшие.") is True

    def test_file_creation_needs_tools(self):
        assert needs_tools("Создай файл plan.md с планом работ.") is True

    def test_sending_needs_tools(self):
        assert needs_tools("Отправь это письмо подрядчику.") is True

    def test_reminder_needs_tools(self):
        assert needs_tools("Напомни мне завтра в 10 про совещание.") is True

    def test_code_block_needs_tools(self):
        assert needs_tools("Объясни, что делает этот код:\n```python\nimport os\n```") is True

    def test_attachment_marker_needs_tools(self):
        assert needs_tools("Перескажи документ. [File attached: report.pdf]") is True

    def test_attachments_flag_needs_tools(self):
        assert needs_tools("Что на фото?", has_attachments=True) is True

    def test_slash_command_needs_tools(self):
        assert needs_tools("/model gpt") is True

    def test_empty_needs_tools(self):
        assert needs_tools("") is True
        assert needs_tools("   \n  ") is True

    def test_non_string_needs_tools(self):
        assert needs_tools([{"type": "text", "text": "hi"}]) is True

    def test_overlong_needs_tools(self):
        assert needs_tools("а" * 700) is True

    def test_multiline_over_cap_needs_tools(self):
        assert needs_tools("\n".join(["строка"] * 20)) is True

    def test_kanban_task_needs_tools(self):
        assert needs_tools("Создай карточку в канбан на подготовку отчёта.") is True


class TestConfig:
    def test_absent_section_is_disabled(self):
        assert load_fast_lane_config({}).enabled is False
        assert load_fast_lane_config(None).enabled is False

    def test_enabled_section(self):
        cfg = load_fast_lane_config({"fast_lane": {"enabled": True, "route_to_profile": True}})
        assert cfg.enabled is True
        assert cfg.profile == "11-fast-answers"
        assert cfg.max_steps == 10

    def test_malformed_values_fall_back_to_defaults(self):
        cfg = load_fast_lane_config({"fast_lane": {"enabled": True, "max_steps": "x",
                                                   "timeout_seconds": None}})
        assert cfg.max_steps == 10
        assert cfg.timeout_seconds == 90.0

    def test_disabled_blocks_eligibility(self):
        assert fast_lane_eligible("Что такое TCP?", config=FastLaneConfig(), ) is False

    def test_internal_turns_never_take_fast_lane(self):
        cfg = FastLaneConfig(enabled=True)
        assert fast_lane_eligible("Что такое TCP?", config=cfg, is_internal=True) is False

    def test_simple_turn_eligible(self):
        cfg = FastLaneConfig(enabled=True)
        assert fast_lane_eligible("Что такое TCP?", config=cfg) is True

    def test_tool_request_not_eligible(self):
        cfg = FastLaneConfig(enabled=True)
        assert fast_lane_eligible("Запусти pytest", config=cfg) is False


class TestRuntimeResolution:
    def _make_profile(self, tmp_path, monkeypatch):
        from pathlib import Path
        home = tmp_path / "hermes"
        prof = home / "profiles" / "fast-p"
        prof.mkdir(parents=True)
        (prof / "config.yaml").write_text(
            "model:\n  api_mode: openai\n  base_url: https://api.test/v1\n"
            "  default: test-model\n  provider: testprov\n"
            "providers:\n  testprov:\n    base_url: https://api.test/v1\n    key_env: TESTPROV_KEY\n",
            encoding="utf-8",
        )
        (prof / ".env").write_text("TESTPROV_KEY=secret123\n", encoding="utf-8")
        import hermes_constants
        monkeypatch.setattr(hermes_constants, "get_default_hermes_root", lambda: home)
        monkeypatch.delenv("TESTPROV_KEY", raising=False)
        return prof

    def test_resolves_model_runtime_and_key_from_profile_env(self, tmp_path, monkeypatch):
        self._make_profile(tmp_path, monkeypatch)
        resolved = resolve_fast_runtime("fast-p")
        assert resolved is not None
        model, runtime = resolved
        assert model == "test-model"
        assert runtime["api_key"] == "secret123"
        assert runtime["base_url"] == "https://api.test/v1"
        assert runtime["provider"] == "testprov"

    def test_missing_profile_returns_none(self, tmp_path, monkeypatch):
        home = tmp_path / "hermes"
        home.mkdir()
        import hermes_constants
        monkeypatch.setattr(hermes_constants, "get_default_hermes_root", lambda: home)
        assert resolve_fast_runtime("nope") is None

    def test_missing_key_returns_none(self, tmp_path, monkeypatch):
        prof = self._make_profile(tmp_path, monkeypatch)
        (prof / ".env").unlink()
        assert resolve_fast_runtime("fast-p") is None
