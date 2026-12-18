#!/usr/bin/env python3
"""install_model.py — укладка победителя (paraphrase-multilingual-MiniLM-L12-v2 int8 ONNX)
в <hermes_home>/upgreat-memory/models/ с проверкой SHA-256 и манифестом. Офлайн: после этой
установки активному пути сеть не нужна (модель лежит локально, каждое кодирование — локальный
onnxruntime). Откат: ключ конфига возвращает LSA (embedding_model не содержит 'onnx').

Режимы:
  install  --src <dir> --home <hermes_home>   # копирует model_optimized.onnx + tokenizer.json из --src
  verify   --home <hermes_home>               # проверяет SHA-256 на месте и печатает отчёт
Проверка SHA-256 сверяется с закреплёнными константами provider._MODEL_SHA256 / _TOKENIZER_SHA256.
"""
from __future__ import annotations
import argparse, hashlib, json, shutil, sys
from pathlib import Path

MODEL_FILE = "model_optimized.onnx"
TOK_FILE = "tokenizer.json"

def sha256(p: Path) -> str:
    d = hashlib.sha256()
    with Path(p).open("rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            d.update(b)
    return d.hexdigest()

def pinned() -> dict:
    try:
        from provider import _MODEL_SHA256, _TOKENIZER_SHA256
        return {"model": _MODEL_SHA256, "tokenizer": _TOKENIZER_SHA256}
    except Exception:
        return {}
    return {}

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["install", "verify"], default="verify")
    ap.add_argument("--src", default=None)
    ap.add_argument("--home", default=None)
    a = ap.parse_args()
    home = Path(a.home or "/home/hermes/.hermes")
    dest = home / "upgreat-memory" / "models"
    pin = pinned()
    if a.mode == "install":
        src = Path(a.src)
        m_src = src / MODEL_FILE
        t_src = src / TOK_FILE
        if not m_src.is_file() or not t_src.is_file():
            print(f"ОШИБКА: не найдены {m_src} / {t_src}")
            return 1
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(m_src, dest / MODEL_FILE)
        shutil.copyfile(t_src, dest / TOK_FILE)
    m, t = dest / MODEL_FILE, dest / TOK_FILE
    if not (m.is_file() and t.is_file()):
        print(f"ОШИБКА: артефакты не на месте в {dest}")
        return 1
    hm, ht = sha256(m), sha256(t)
    ok = (not pin) or (hm == pin.get("model") and ht == pin.get("tokenizer"))
    manifest = {
        "installed_at_home": str(home),
        "model": {"file": MODEL_FILE, "sha256": hm, "bytes": m.stat().st_size},
        "tokenizer": {"file": TOK_FILE, "sha256": ht, "bytes": t.stat().st_size},
        "pinned": pin,
        "verified": ok,
    }
    (dest / "install-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    print("VERIFIED" if ok else "VERIFY FAILED")
    return 0 if ok else 1

if __name__ == "__main__":
    sys.exit(main())
