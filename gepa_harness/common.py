"""Общие компоненты каркаса GEPA-прогона по библиотеке навыков (стенд на t480s).

Модель: letovo deepseek-v4-flash (решение владельца 22.12), OpenAI-совместимый
endpoint https://llm.letovo.site/openai/chat/completions (путь БЕЗ /v1 — SDK-
совместимый; /v1/models на провайдере отключён, 403 passthrough). Ключ —
LETOVO_LLM_API_KEY из окружения или /home/hermes/.hermes/.env. Все вызовы
считаются через Usage (потокобезопасно).
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request

MODEL_URL = os.environ.get(
    "GEPA_MODEL_URL", "https://llm.letovo.site/openai/chat/completions")
MODEL_NAME = os.environ.get("GEPA_MODEL", "deepseek-v4-flash")
KEY_FILE = os.environ.get("GEPA_KEY_FILE", "")
KEY_ENV = "LETOVO_LLM_API_KEY"
HERMES_ENV_FILE = "/home/hermes/.hermes/.env"

EVAL_MAX_TOKENS = 2048     # оценка (карточка: >=256; reasoning-модель съедает
                           # 256/1024 целиком — EMPTY-LENGTH на живых пробах 22.12)
REFLECT_MAX_TOKENS = 2048  # рефлексия (карточка: >=1024)
JUDGE_MAX_TOKENS = 1024    # судья тоже reasoning: 256 не вывозит VERDICT
GEN_MAX_TOKENS = 8192      # reasoning-модель: бюджет с запасом (урок EMPTY-LENGTH)

MAX_SEED_CHARS = 2500      # ограничение длины изолированной копии инструкции
CAND_LEN_FACTOR = 1.2      # кандидат не длиннее 1.2x исходной копии


def _key() -> str:
    k = os.environ.get(KEY_ENV, "").strip()
    if k:
        return k
    if KEY_FILE:
        return open(KEY_FILE).read().strip()
    with open(HERMES_ENV_FILE, encoding="utf-8") as f:
        for line in f:
            if line.startswith(KEY_ENV + "="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise RuntimeError(f"{KEY_ENV} not found in env or {HERMES_ENV_FILE}")


class Usage:
    """Потокобезопасный учёт запросов/токенов процесса."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.requests = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.judge_calls = 0

    def add(self, usage: dict, kind: str = "") -> None:
        with self._lock:
            self.requests += 1
            if kind == "judge":
                self.judge_calls += 1
            self.prompt_tokens += int(usage.get("prompt_tokens", 0))
            self.completion_tokens += int(usage.get("completion_tokens", 0))

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "requests": self.requests,
                "prompt_tokens": self.prompt_tokens,
                "completion_tokens": self.completion_tokens,
                "total_tokens": self.prompt_tokens + self.completion_tokens,
                "judge_calls": self.judge_calls,
            }


USAGE = Usage()


def call_model(messages: list[dict], max_tokens: int, *, kind: str = "",
               timeout: float = 240.0, retries: int = 4) -> str:
    """Один вызов chat/completions. Пустой content при finish_reason=length —
    явная ошибка EMPTY-LENGTH (дефект лимита), а не оценка 0 (урок 21.12).
    429/5xx — пауза (Retry-After или экспоненциальная) и продолжение."""
    body = json.dumps({
        "model": MODEL_NAME,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": 0.7,
    }).encode()
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                MODEL_URL, data=body,
                headers={"Content-Type": "application/json",
                         "Authorization": f"Bearer {_key()}"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode())
            choice = data["choices"][0]
            content = (choice.get("message") or {}).get("content") or ""
            finish = choice.get("finish_reason")
            USAGE.add(data.get("usage") or {}, kind)
            if not content.strip() and finish == "length":
                # reasoning съел бюджет: эскалация max_tokens (x2, до 8192),
                # это ошибка запроса, а не оценка 0 (урок 21.12)
                if max_tokens < 8192:
                    max_tokens *= 2
                    continue
                raise RuntimeError(
                    f"EMPTY-LENGTH request error: max_tokens={max_tokens} съеден reasoning, "
                    f"finish_reason={finish}, usage={data.get('usage')}")
            return content
        except urllib.error.HTTPError as exc:
            last_err = exc
            if exc.code in (429, 500, 502, 503, 504) and attempt < retries - 1:
                ra = exc.headers.get("Retry-After") if exc.headers else None
                try:
                    delay = float(ra) if ra else 0.0
                except ValueError:
                    delay = 0.0
                time.sleep(delay if delay > 0 else 15 * (attempt + 1))
                continue
            if attempt < retries - 1:
                time.sleep(2 * (attempt + 1))
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            last_err = exc
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"model call failed after {retries} retries: {last_err}")


def task_lm(messages: list[dict]) -> str:
    """task_lm для GEPA: оценка ответа навыка (max_tokens >= 256)."""
    return call_model(messages, EVAL_MAX_TOKENS, kind="task")


def reflection_lm(prompt: str) -> str:
    """reflection_lm для GEPA (max_tokens >= 1024)."""
    return call_model([{"role": "user", "content": prompt}], REFLECT_MAX_TOKENS,
                      kind="reflect", timeout=600)


# ---------- SKILL.md ----------

_FM_RE = re.compile(r"\A(---\r?\n.*?\r?\n---\r?\n)", re.DOTALL)


def split_skill(text: str) -> tuple[str, str]:
    """(frontmatter байт-в-байт, тело). Без frontmatter — ('', весь текст)."""
    m = _FM_RE.match(text)
    if not m:
        return "", text
    return m.group(1), text[m.end():]


def read_skill(path: str) -> dict:
    raw = open(path, encoding="utf-8").read()
    fm, body = split_skill(raw)
    return {"raw": raw, "frontmatter": fm, "body": body}


def isolate_body(body: str, limit: int = MAX_SEED_CHARS) -> str:
    """Изолированная копия инструкции с ограничением длины: режем по границе
    строки/заголовка, добавляя маркер усечения. Кандидат оптимизирует эту копию."""
    if len(body) <= limit:
        return body
    cut = body.rfind("\n## ", 0, limit)
    if cut < limit // 2:
        cut = body.rfind("\n", 0, limit)
    if cut <= 0:
        cut = limit
    return body[:cut].rstrip() + "\n\n[...разделы усечены для оптимизации...]\n"


HEAD_RE = re.compile(r"^#{1,6}\s.*$", re.MULTILINE)
LINK_PATH_RE = re.compile(r"(?:references|scripts|assets|templates)/[\w./-]+")


def guard_candidate(original_body: str, seed: str, candidate: str,
                    task_strings: list[str]) -> list[str]:
    """Алгоритмические guard'ы кандидата (требования владельца 22.12).
    Возвращает список нарушений (пусто = кандидат проходит)."""
    v: list[str] = []
    if not candidate.strip():
        return ["candidate empty"]
    if len(candidate) > CAND_LEN_FACTOR * len(seed) + 1:
        v.append(f"length {len(candidate)} > {CAND_LEN_FACTOR}x seed {len(seed)}")
    orig_heads = HEAD_RE.findall(seed)
    cand_heads = HEAD_RE.findall(candidate)
    if orig_heads != cand_heads:
        v.append("section headings changed")
    for link in set(LINK_PATH_RE.findall(seed)):
        if link not in candidate:
            v.append(f"reference link dropped: {link}")
    norm = re.sub(r"\s+", " ", candidate.lower())
    for s in task_strings:
        s_n = re.sub(r"\s+", " ", s.lower()).strip()
        if len(s_n) >= 12 and s_n in norm:
            v.append(f"task string leaked into candidate: {s_n[:60]!r}")
    return v


# ---------- метрики ----------

def _norm(s: str) -> str:
    return re.sub(r"[Ёё]", "е", (s or "").lower().strip().rstrip(".!? "))


def check_contains_all(resp: str, spec: list[str]) -> bool:
    r = _norm(resp)
    return all(_norm(x) in r for x in spec)


def check_contains_any(resp: str, spec: list[str]) -> bool:
    r = _norm(resp)
    return any(_norm(x) in r for x in spec)


def check_regex(resp: str, spec: str) -> bool:
    try:
        return re.search(spec, resp or "", re.IGNORECASE | re.MULTILINE) is not None
    except re.error:
        return False


JUDGE_PROMPT = """Ты — строгий судья качества ответа. Оцени ответ ТОЛЬКО по критерию.
Критерий приёмки ответа: {rubric}

Вопрос пользователя: {q}
Ответ ассистента: {a}

Если ответ полностью удовлетворяет критерию — последней строкой выведи ровно:
VERDICT: PASS
Иначе последней строкой выведи ровно:
VERDICT: FAIL"""


def judge_rubric(rubric: str, q: str, a: str) -> tuple[bool, str]:
    out = call_model([{"role": "user", "content": JUDGE_PROMPT.format(
        rubric=rubric, q=q, a=(a or "")[:4000])}], JUDGE_MAX_TOKENS, kind="judge")
    m = re.findall(r"VERDICT:\s*(PASS|FAIL)", out.upper())
    return (m[-1] == "PASS" if m else False), out[-200:]


def evaluate_task(task: dict, response: str) -> tuple[float, str]:
    """Метрика задачи: программная (contains/regex) или LLM-судья (rubric)."""
    ch = task["checker"]
    t = ch["type"]
    if t == "contains_all":
        ok = check_contains_all(response, ch["spec"])
        fb = "" if ok else f"Ответ должен содержать все: {ch['spec']}"
    elif t == "contains_any":
        ok = check_contains_any(response, ch["spec"])
        fb = "" if ok else f"Ответ должен содержать хотя бы одно из: {ch['spec']}"
    elif t == "regex":
        ok = check_regex(response, ch["spec"])
        fb = "" if ok else f"Ответ должен соответствовать regex: {ch['spec']}"
    elif t == "rubric":
        ok, detail = judge_rubric(ch["spec"], task["input"], response)
        fb = "" if ok else f"Рубрика не выполнена: {ch['spec']}"
    else:
        raise ValueError(f"unknown checker type {t}")
    return (1.0 if ok else 0.0), fb


# ---------- датасеты ----------

_SKILL_ROOTS = ("/home/hermes/.hermes/shared-skills/",
                "/home/hermes/gepa-library-harness/skills/")


def skill_id(skill_dir: str) -> str:
    sid = skill_dir.rstrip("/") + "/"
    for root in _SKILL_ROOTS:
        if sid.startswith(root):
            sid = sid[len(root):]
            break
    return sid.strip("/").replace("/", "__")


def load_dataset(path: str) -> dict:
    return json.load(open(path, encoding="utf-8"))


def task_strings(ds: dict) -> list[str]:
    """Строки задач (входы + ожидаемые подстроки) — для guard'а утечки."""
    out: list[str] = []
    for t in ds["train"] + ds["holdout"]:
        out.append(t["input"])
        if t["checker"]["type"] in ("contains_all", "contains_any"):
            out.extend(t["checker"]["spec"])
    return out
