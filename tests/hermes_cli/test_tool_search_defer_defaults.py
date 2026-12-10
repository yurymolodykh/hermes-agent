"""Curated defer list and the additive ``defer_extra`` layer.

Pins two user-visible properties of ``tools.tool_search``:

1. the shipped default set is *measured*: every entry is a cold tool (below 0.1 % of
   the 233 094 tool calls recorded across all profiles on 10.11-10.12.2026), and the
   hot tools stay eager — deferring ``clarify`` alone collapsed structured-clarify use
   from 18/18 to 7/18 in the A/B;
2. ``defer_extra`` is additive: a profile extends the resolved set instead of freezing
   a copy of it, so every future addition to the shared list reaches that profile too.

Behaviour is asserted at the public seams (``DEFAULT_CONFIG``, ``ToolSearchConfig``)
so refactors that keep the behaviour keep the tests.
"""

from hermes_cli.config_defaults import DEFAULT_CONFIG
from tools.tool_search import ToolSearchConfig, is_deferrable_tool_name

CURATED = frozenset(DEFAULT_CONFIG["tools"]["tool_search"]["defer"])

# Cold by measurement: <0.1 % of 233 094 recorded calls.
COLD = (
    "text_to_speech", "manage_connections", "memory", "skill_manage", "skills_list",
    "delegate_task", "ap_verified_fact", "upgreat_graph", "kanban_attach",
    "kanban_attach_url", "kanban_attachments", "kanban_heartbeat", "kanban_link",
    "kanban_request_changes", "kanban_request_review", "kanban_schedule",
    "kanban_unblock", "manage_catalog", "read_terminal", "session_search",
)

# Hot by measurement: deferring these costs a round-trip on nearly every turn.
HOT = (
    "terminal", "execute_code", "read_file", "patch", "write_file", "search_files",
    "kanban_show", "kanban_list", "kanban_comment", "kanban_create", "kanban_complete",
    "kanban_block", "web_search", "browser_exec", "skill_view", "web_extract",
    "vision_analyze", "clarify", "tool_search", "tool_describe", "tool_call",
)


def test_curated_default_contains_every_cold_tool():
    missing = [name for name in COLD if name not in CURATED]
    assert not missing, f"cold tools missing from the curated default: {missing}"


def test_curated_default_keeps_hot_tools_eager():
    deferred_hot = [name for name in HOT if name in CURATED]
    assert not deferred_hot, f"hot tools must stay eager: {deferred_hot}"


def test_cold_core_tool_is_deferrable_once_named():
    # Both are core tools; naming them is what makes them eligible.
    cfg = ToolSearchConfig.from_raw({})
    assert is_deferrable_tool_name("text_to_speech", cfg.effective_defer_tools)
    assert is_deferrable_tool_name("manage_connections", cfg.effective_defer_tools)


def test_absent_defer_inherits_curated_default():
    assert ToolSearchConfig.from_raw({}).effective_defer_tools == CURATED


def test_defer_extra_is_unioned_with_the_curated_default():
    cfg = ToolSearchConfig.from_raw({"defer_extra": ["browser_exec", "todo_list"]})
    assert cfg.effective_defer_tools == CURATED | {"browser_exec", "todo_list"}


def test_defer_extra_does_not_resurrect_an_explicit_empty_list():
    cfg = ToolSearchConfig.from_raw({"defer": [], "defer_extra": ["vision_analyze"]})
    assert cfg.effective_defer_tools == frozenset({"vision_analyze"})


def test_defer_extra_is_unioned_with_an_explicit_replacement():
    cfg = ToolSearchConfig.from_raw({"defer": ["todo_list"], "defer_extra": ["vision_analyze"]})
    assert cfg.effective_defer_tools == frozenset({"todo_list", "vision_analyze"})


def test_scalar_defer_extra_is_ignored_not_fatal():
    cfg = ToolSearchConfig.from_raw({"defer_extra": "vision_analyze"})
    assert cfg.effective_defer_tools == CURATED
