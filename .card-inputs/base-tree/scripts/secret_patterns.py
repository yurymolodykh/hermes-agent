#!/usr/bin/env python3
"""ЕДИНЫЙ источник набора признаков секретов для обеих проверок утечки.

Почему отдельный модуль: предкоммитная проверка (scripts/secret_scan.py) и
проверка доставки (durable/delivery/check_deliverable.py) живут в разных деревьях
и долго держали по собственной копии одного и того же узкого набора. Из-за этого
расширение в одном файле не подхватывалось другим, и боевые формы (sk-proj-,
sk-ant-, hf_, glpat-, OPENSSH) проходили насквозь. Теперь набор объявлен ОДИН раз
здесь, а оба механизма импортируют его и тест проверяет, что набор действительно
один (не разошёлся с копией).

Формат значений: (тип, строка-регвыражения) — компиляция у потребителя, чтобы файл
был чистым источником данных и его можно было сравнивать посимвольно.

Правила набора (должны сохраняться при расширении):
  * только высоко-специфичные признаки, чтобы не блокировать чистый код
    (нет голых password=... по шаблону ключ=значение);
  * границы по минимальной длине случайной части, чтобы не ловить обычные слова;
  * значения реальных ключей сюда НИКОГДА — только вымышленные строки той же формы
    в scripts/secret_scan_testdata/samples.txt.
"""
from __future__ import annotations

# (тип, строка-регвыражения). Единственное место, где объявлен набор признаков.
SECRET_PATTERNS: list[tuple[str, str]] = [
    ("aws-access-key", r"AKIA[0-9A-Z]{16}"),
    ("github-pat", r"ghp_[0-9A-Za-z]{36}"),
    # OpenAI project keys: sk-proj- + 20+ случайных символов.
    ("openai-api-key", r"\bsk-proj-[A-Za-z0-9]{20,}"),
    # Anthropic: sk-ant- + необязательный api<N>N- + 20+ случайных символов.
    ("anthropic-api-key", r"\bsk-ant-(?:api[0-9]{2}-)?[A-Za-z0-9]{20,}"),
    # OpenRouter: sk-or-v1- + 20+ случайных символов.
    ("openrouter-api-key", r"\bsk-or-v1-[A-Za-z0-9]{20,}"),
    # Stripe live: sk_live_ (реальная форма) и sk-live- (историческая/вариант).
    ("stripe-secret-key", r"\bsk_live_[A-Za-z0-9]{16,}"),
    ("stripe-live-key", r"\bsk-live-[A-Za-z0-9]{16,}"),
    # Обобщённый OpenAI/провайдерский sk- (префикс + 20+ случайных символов).
    ("provider-api-key", r"\bsk-[A-Za-z0-9]{20,}"),
    # Hugging Face: hf_ + 30+ случайных символов.
    ("huggingface-token", r"\bhf_[A-Za-z0-9]{30,}"),
    # GitLab personal access token: glpat- + 15+ случайных символов.
    ("gitlab-pat", r"\bglpat-[A-Za-z0-9]{15,}"),
    # Spark/прочие shpat_-токены: shpat_ + 20+ случайных символов.
    ("spark-pat", r"\bshpat_[A-Za-z0-9]{20,}"),
    ("slack-token", r"xox[baprs]-[A-Za-z0-9-]{10,}"),
    ("private-key-block", r"-{5}BEGIN(?: [A-Z0-9 ]+)? PRIVATE KEY-{5}"),
    # OpenSSH-формат приватных ключей (отдельно от PEM PRIVATE KEY).
    ("openssh-private-key", r"-{5}BEGIN OPENSSH PRIVATE KEY-{5}"),
    ("jwt", r"\beyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{5,}"),
    ("conn-string-with-credentials",
     r"(?:mysql|postgres|postgresql|mongodb|redis|amqp|sftp)://[^\s/'\":]+:[^\s/'\"@]+@"),
    ("google-api-key", r"\bAIza[0-9A-Za-z_-]{35}"),
]
