"""Trigger math for ContextCompressor: the ratio rescale for small windows, the output-reservation
floor and the degenerate-window guard that turn a configured ratio into a token trigger.

Extracted from the ``context_compressor`` facade (AGENTS.md: a facade may only shrink). The public
entry points (``_effective_threshold_percent`` / ``_compute_threshold_tokens`` / ``_coerce_*``)
keep the same names, so existing callers — ``agent/conversation_compression.py``'s feasibility
mirror, ``tui_gateway/session_compression.py`` and the tests — reach them through ContextCompressor's MRO.
"""

from __future__ import annotations

from contextlib import suppress
from typing import Any

from agent.model_metadata import MINIMUM_CONTEXT_LENGTH


# Below this window the threshold is floored (raise-only): at 50% the incompressible
# floor eats the reclaimed headroom and compaction re-fires every 1-2 turns.
_SMALL_CTX_WINDOW_LIMIT = 512_000
_SMALL_CTX_THRESHOLD_PERCENT = 0.75


def coerce_max_tokens(value: Any) -> int | None:
    """Normalize max_tokens to a positive int, or None for "no reservation"."""
    try:
        ivalue = int(value) if value is not None else 0
    except (TypeError, ValueError):
        return None
    return ivalue if ivalue > 0 else None


def coerce_small_ctx_threshold(value: Any) -> float:
    """Normalize ``compression.small_ctx_threshold``: unparsable → 0.75, <= 0 → 0.0 (disabled)."""
    try:
        fvalue = float(value)
    except (TypeError, ValueError):
        return _SMALL_CTX_THRESHOLD_PERCENT
    return fvalue if fvalue > 0 else 0.0


def compressor_max_tokens(agent: Any):
    """``agent.max_tokens``, or the native-Gemini adapter default when unset: generateContent
    still sends maxOutputTokens=65,535 and the threshold is pct×(window − max_tokens), so
    reserving 0 let the provider 400 before compaction fired."""
    if agent.max_tokens is not None:
        return agent.max_tokens
    with suppress(Exception):
        from agent.gemini_native_adapter import (
            GEMINI_DEFAULT_MAX_OUTPUT_TOKENS, is_native_gemini_base_url
        )
        _gemini_provider = str(agent.provider or "").strip().lower() in {
            "gemini", "google", "google-gemini", "google-ai-studio",
        }
        if _gemini_provider or is_native_gemini_base_url(agent.base_url):
            return GEMINI_DEFAULT_MAX_OUTPUT_TOKENS
    return None


class ThresholdMixin:
    """The one place the compaction trigger math lives."""

    # When the MINIMUM_CONTEXT_LENGTH floor binds on a small window, trigger near the top instead.
    _MIN_CTX_TRIGGER_RATIO = 0.85

    @staticmethod
    def _coerce_max_tokens(value: Any) -> int | None:
        """Normalize max_tokens to a positive int, or None for "no reservation"."""
        return coerce_max_tokens(value)

    # Same normalization: a threshold_tokens cap is a positive int, or None for "no cap".
    _coerce_threshold_tokens_cap = _coerce_max_tokens

    @staticmethod
    def _coerce_small_ctx_threshold(value: Any) -> float:
        """Normalize ``compression.small_ctx_threshold``: unparsable → 0.75, <= 0 → 0.0 (disabled)."""
        return coerce_small_ctx_threshold(value)

    @staticmethod
    def _effective_threshold_percent(
        context_length: int, threshold_percent: float, small_ctx_threshold: float | None = None,
    ) -> float:
        """Raise-only small-context threshold floor: models under 512K trigger at >= the floor.

        ``small_ctx_threshold`` is ``compression.small_ctx_threshold``: None keeps the historical
        75% floor, a positive value replaces it, and <= 0 disables the raise entirely. Callers that
        omit it (the auxiliary-feasibility suggestion mirror) keep the default behaviour.
        """
        floor = _SMALL_CTX_THRESHOLD_PERCENT if small_ctx_threshold is None else small_ctx_threshold
        if floor > 0 and context_length and context_length < _SMALL_CTX_WINDOW_LIMIT:
            return max(threshold_percent, floor)
        return threshold_percent

    @staticmethod
    def _effective_input_window(context_length: int, max_tokens: int | None) -> int:
        """Usable input budget: the window minus the output reservation, or the whole window when the reservation
        is unset or leaves nothing."""
        effective_window = context_length - (max_tokens or 0)
        return effective_window if effective_window > 0 else context_length

    @staticmethod
    def _compute_threshold_tokens(
        context_length: int, threshold_percent: float, max_tokens: int | None = None,
    ) -> int:
        """Compute the compaction trigger in tokens from the effective input budget.
        Base is ``(context_length - max_tokens) * threshold_percent`` floored at MINIMUM_CONTEXT_LENGTH;
        when the floor binds it is capped at 85% of the budget so small windows can still fire.

        The base value is ``effective_input_budget * threshold_percent``, floored at
        ``MINIMUM_CONTEXT_LENGTH`` so large-context models don't compress prematurely at 50%. BUT that floor
        degenerates at small windows: for a model whose ``context_length`` is at/below the minimum (e.g. a
        64K local model), ``max(0.5*64000, 64000) == 64000`` makes the threshold equal the ENTIRE window —
        auto-compression can never fire because the provider rejects the request before usage reaches 100%
        (#14690).
        The provider reserves ``max_tokens`` of output space out of the same window, so the usable INPUT
        budget is ``context_length - max_tokens``. With a large ``max_tokens`` (e.g. 65536 on a custom
        provider) the input budget is materially smaller than the raw window, and a threshold based on the
        full window lets the session hit a provider 400 before compaction fires (#43547). The percentage and
        the degenerate-window check below both operate on the effective input budget. ``max_tokens=None``
        (provider default) conservatively assumes no reservation (full window).
        """
        effective_window = ThresholdMixin._effective_input_window(context_length, max_tokens)
        pct_value = int(effective_window * threshold_percent)
        floored = max(pct_value, MINIMUM_CONTEXT_LENGTH)
        # The floor must not consume output headroom: cap at 85% when it is the binding term. Near-minimum windows
        # otherwise trigger at ~98%, and providers that silently clip over-window prompts (ollama) never raise the
        # overflow backstop, so the session wedges. An explicit threshold_percent above 85% is user intent; not capped.
        trigger_cap = int(effective_window * ThresholdMixin._MIN_CTX_TRIGGER_RATIO)
        if effective_window > 0 and floored > pct_value and floored > trigger_cap:
            floored = max(pct_value, trigger_cap)
        # A percentage at/above the window is unreachable; trigger at 85% instead.
        if effective_window > 0 and floored >= effective_window:
            return max(1, min(trigger_cap, effective_window - 1))
        return floored
