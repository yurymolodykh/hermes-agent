import json
import gepa

calls = {"task": 0, "reflection": 0}
def task(messages):
    calls["task"] += 1
    return "OK"
def reflection(prompt):
    calls["reflection"] += 1
    return "```\nAlways answer OK.\n```"
data = [{"input": "say OK", "answer": "OK", "additional_context": {}}]
result = gepa.optimize(seed_candidate={"system_prompt": "Reply OK"}, trainset=data, valset=data, task_lm=task, reflection_lm=reflection, max_metric_calls=2, display_progress_bar=False)
print(json.dumps({"best_candidate": result.best_candidate, "calls": calls, "model_network_calls": 0}))
