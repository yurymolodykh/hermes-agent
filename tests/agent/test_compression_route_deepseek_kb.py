"""Compression on a ``deepseek-kb`` main session routes to ``letovo``/``deepseek-v4-flash``.

Owner decision (21.12.2026): when ``auxiliary.compression.provider`` is not set explicitly (the
compression task resolves to "auto") and the live main runtime of the session is a ``deepseek-kb``
route, the compression client resolves as ``letovo``/``deepseek-v4-flash`` (with reasoning) instead
of staying on deepseek-kb, whose compression endpoint emits no reasoning tokens. Halogen compresses
itself and is untouched; every other task is untouched; ``reasoning_effort`` is never changed.
"""

import pytest

import agent.auxiliary_client as aux


def _runtime(provider):
    return {"provider": provider, "model": "deepseek-v4-flash-local"}


# Table: live main provider -> expected (provider, model) for auto compression.
@pytest.mark.parametrize(
    "live_provider,expected",
    [
        ("deepseek-kb", ("letovo", "deepseek-v4-flash")),
        ("custom:deepseek-kb", ("letovo", "deepseek-v4-flash")),
        ("DEEPSEEK-KB", ("letovo", "deepseek-v4-flash")),
        ("halogen", ("auto", None)),
        ("letovo", ("auto", None)),
        ("openrouter", ("auto", None)),
        ("", ("auto", None)),
        (None, ("auto", None)),
    ],
    ids=[
        "deepseek-kb", "custom-deepseek-kb", "case-insensitive",
        "halogen-untouched", "letovo-untouched", "other-untouched",
        "empty-provider", "no-runtime",
    ],
)
def test_compression_route_table(live_provider, expected):
    resolved = aux.resolve_compression_deepseek_route("auto", None, main_runtime=_runtime(live_provider))
    assert resolved == expected


def test_rule_reads_live_context_when_main_runtime_omitted():
    """When no ``main_runtime`` arg is passed, ``_RUNTIME_MAIN_CONTEXT`` is consulted."""
    with aux.scoped_runtime_main(_runtime("deepseek-kb")):
        assert aux.resolve_compression_deepseek_route(
            "auto", None, main_runtime=None
        ) == ("letovo", "deepseek-v4-flash")
    # Outside the scope the same call stays auto.
    assert aux.resolve_compression_deepseek_route("auto", None, main_runtime=None) == ("auto", None)


def test_explicit_configured_compression_provider_beats_rule(monkeypatch):
    """An explicitly configured ``auxiliary.compression.provider`` (e.g. halogen) is authoritative."""
    monkeypatch.setattr(
        aux, "_resolve_task_provider_model",
        lambda task: ("halogen", "halogen-qwen3.8-flash-next", None, None, None),
    )
    seen = {}

    def _fake_resolve(provider, model=None, **kwargs):
        seen.update({"provider": provider, "model": model})
        return ("fake-client", model)

    monkeypatch.setattr(aux, "resolve_provider_client", _fake_resolve)
    client, model = aux.get_text_auxiliary_client("compression", main_runtime=_runtime("deepseek-kb"))
    # The rule must NOT override the explicit halogen provider even on a deepseek-kb main.
    assert (client, model) == ("fake-client", "halogen-qwen3.8-flash-next")
    assert seen == {"provider": "halogen", "model": "halogen-qwen3.8-flash-next"}


def test_auto_compression_on_deepseek_kb_routes_to_letovo_in_public_api(monkeypatch):
    """get_text_auxiliary_client: auto compression on deepseek-kb resolves the letovo client."""
    monkeypatch.setattr(
        aux, "_resolve_task_provider_model",
        lambda task: ("auto", None, None, None, None),
    )
    seen = {}

    def _fake_resolve(provider, model=None, **kwargs):
        seen.update({"provider": provider, "model": model})
        return ("fake-client", model)

    monkeypatch.setattr(aux, "resolve_provider_client", _fake_resolve)
    _, _model = aux.get_text_auxiliary_client("compression", main_runtime=_runtime("deepseek-kb"))
    assert _model == "deepseek-v4-flash"
    assert seen == {"provider": "letovo", "model": "deepseek-v4-flash"}


def test_auto_compression_on_halogen_not_routed_to_letovo(monkeypatch):
    """Halogen compresses itself: auto compression on a halogen main stays auto (no letovo)."""
    monkeypatch.setattr(
        aux, "_resolve_task_provider_model",
        lambda task: ("auto", None, None, None, None),
    )
    seen = {}

    def _fake_resolve(provider, model=None, **kwargs):
        seen.update({"provider": provider, "model": model})
        return ("fake-client", model)

    monkeypatch.setattr(aux, "resolve_provider_client", _fake_resolve)
    aux.get_text_auxiliary_client("compression", main_runtime=_runtime("halogen"))
    assert seen == {"provider": "auto", "model": None}


def test_title_generation_unaffected_on_deepseek_kb(monkeypatch):
    """The rule is compression-only: title_generation on deepseek-kb keeps its auto route."""
    monkeypatch.setattr(
        aux, "_resolve_task_provider_model",
        lambda task: ("auto", None, None, None, None),
    )
    seen = {}

    def _fake_resolve(provider, model=None, **kwargs):
        seen.update({"provider": provider, "model": model})
        return ("fake-client", model)

    monkeypatch.setattr(aux, "resolve_provider_client", _fake_resolve)
    aux.get_text_auxiliary_client("title_generation", main_runtime=_runtime("deepseek-kb"))
    assert seen == {"provider": "auto", "model": None}


def test_reasoning_effort_survives_on_the_letovo_route(monkeypatch):
    """The routed compression request still carries reasoning from auxiliary.compression.reasoning_effort."""
    monkeypatch.setattr(
        aux, "_get_auxiliary_task_config",
        lambda task: {"reasoning_effort": "medium"},
    )
    kwargs = aux._build_call_kwargs(
        provider="letovo",
        model="deepseek-v4-flash",
        messages=[{"role": "user", "content": "hello"}],
        extra_body=aux._get_task_extra_body("compression"),
        task="compression",
    )
    # The routed compression request must still carry the configured reasoning effort on the wire
    # (medium here), not be suppressed. The rule never downgrades reasoning to none.
    assert kwargs["extra_body"]["reasoning"] == {"enabled": True, "effort": "medium"}
