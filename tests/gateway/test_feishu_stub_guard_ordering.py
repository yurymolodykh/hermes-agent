"""The lark_oapi stub guard must consult sys.modules BEFORE find_spec.

``importlib.util.find_spec("lark_oapi")`` raises ``ValueError`` when the name
is already in ``sys.modules`` as a stub without a real ModuleSpec — exactly
what a sibling test module's MagicMock stub is ("lark_oapi.__spec__ is not
set"). The old guard called ``find_spec`` first, so the second feishu test
module imported into one shared pytest process died at collection with that
ValueError instead of reusing the stub. The guard must short-circuit on
sys.modules. Regression for the feishu collection failures (t_8ffec39b).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

_GATEWAY_TESTS = Path(__file__).resolve().parent

# The exact names the feishu test modules stub together.
_STUBBED = (
    "lark_oapi",
    "lark_oapi.api.im.v1",
    "lark_oapi.event",
    "lark_oapi.event.callback_type",
)


@pytest.mark.parametrize(
    "module_file",
    [
        "test_feishu_approval_buttons.py",
        "test_feishu_card_action_gateway_authz.py",
        "test_feishu_clarify_choice_cards.py",
        "test_approval_card_request_binding.py",
    ],
)
def test_module_import_survives_specless_lark_stub(module_file: str) -> None:
    """Re-importing a feishu test module with a sibling's stub already in
    sys.modules must succeed: the guard must not call find_spec on the stub."""
    saved = {name: sys.modules.get(name) for name in _STUBBED}
    stub = MagicMock()
    for name in _STUBBED:
        sys.modules[name] = stub
    try:
        # Test premise: find_spec genuinely explodes on a specless stub —
        # this is the CPython behaviour the guard ordering protects against.
        with pytest.raises(ValueError):
            importlib.util.find_spec("lark_oapi")

        spec = importlib.util.spec_from_file_location(
            f"_stub_guard_probe_{module_file[:-3]}", _GATEWAY_TESTS / module_file
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)  # must not raise
    finally:
        for name, value in saved.items():
            if value is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = value
