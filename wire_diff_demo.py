#!/usr/bin/env python3
"""Criterion-2 evidence: build the ACTUAL outgoing request body via Hermes' own
transport code for the deepseek-kb worker route, in three agent states:
  A) normal (agent.reasoning_effort: low -> reasoning_config enabled/low)
  B) one-shot reasoning-off continuation (_ephemeral_reasoning_off consumed)
  C) reasoning-level-rejected state (reasoning_config dropped -> None)
and diff the bodies. The provider extra_body (chat_template_kwargs) comes from
request_overrides exactly as worker_route forwards it (t_fc227530 fix).
"""
import json, sys
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent/.worktrees/t_d3f6b6f9")
from agent.transports.chat_completions import ChatCompletionsTransport

KB_EXTRA_BODY = {"chat_template_kwargs": {"thinking": True, "enable_thinking": True,
                                          "reasoning_effort": "medium"}}
MSGS = [{"role": "user", "content": "ping"}]
TOOLS = [{"type": "function", "function": {"name": "terminal", "description": "run",
        "parameters": {"type": "object", "properties": {"command": {"type": "string"}}}}}]

def build(reasoning_config):
    t = ChatCompletionsTransport()
    return t.build_kwargs(
        model="deepseek-v4-flash-local", messages=[dict(m) for m in MSGS],
        tools=[dict(x) for x in TOOLS], base_url="https://api.nti.kts.tech/v1",
        timeout=600, max_tokens=None, ephemeral_max_output_tokens=None,
        max_tokens_param_fn=lambda n: {"max_tokens": n},
        reasoning_config=reasoning_config,
        request_overrides={"extra_body": dict(KB_EXTRA_BODY)},
        session_id="probe", cache_scope_id=None, ollama_num_ctx=None,
        provider_preferences=None, openrouter_min_coding_score=None,
        supports_reasoning=False,  # api.nti.kts.tech: not openrouter/nous/lmstudio/ollama, no profile
        provider_name="custom", model_lower="deepseek-v4-flash-local",
        is_openrouter=False, is_kimi=False, is_tokenhub=False,
        profile_endpoint=False, endpoint_reasoning=None, qwen_session_metadata=None,
    )

states = {
    "A_normal_reasoning_low": {"enabled": True, "effort": "low"},
    "B_ephemeral_reasoning_off": {"enabled": False, "effort": "none"},
    "C_reasoning_config_none": None,
}
bodies = {}
for name, cfg in states.items():
    kw = build(cfg)
    bodies[name] = {k: v for k, v in kw.items() if k not in ("messages", "tools")}
print(json.dumps(bodies, ensure_ascii=False, indent=1))
keys = list(bodies)
same = bodies[keys[0]] == bodies[keys[1]] == bodies[keys[2]]
print("IDENTICAL ACROSS ALL THREE STATES (minus messages/tools):", same)
print("extra_body in every state:", bodies[keys[0]].get("extra_body"))
print("top-level reasoning_effort present:", any("reasoning_effort" in b for b in bodies.values()))
