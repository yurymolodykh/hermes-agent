# Supply-chain record — UpGreat Memory 0.2.3

## Runtime dependencies

Плагин не содержит vendored Python-пакетов и не выполняет сетевых запросов. Используются зависимости из проверенного Hermes venv:

- Python 3.11.15
- numpy 2.4.3
- onnxruntime 1.27.0
- tokenizers 0.23.1

## Local model

- Repository: https://huggingface.co/qdrant/paraphrase-multilingual-MiniLM-L12-v2-onnx-Q
- Declared license: Apache-2.0
- Upstream base: `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`
- Architecture: BERT, 384 dimensions, 12 layers, maximum 512 positions
- Runtime network access: none; artifacts must already exist under the active profile.

Verified files:

```text
model_optimized.onnx
SHA-256 634d0f66c29dc934c8fa72b8a4fe91dd4d420a22f1d82a241058d4316e659a99

tokenizer.json
SHA-256 fa685fc160bbdbab64058d4fc91b60e62d207e8dc60b9af5c002c5ab946ded00
```

Model card checked: 2026-09-12.

## Admission decision

- No executable install scripts.
- No subprocess, socket, HTTP client or external telemetry code in the plugin.
- No vendored Mnemosyne/FastEmbed dependency tree.
- Data paths are profile-local.
- Model-facing writes are candidates only; state-changing review operations are operator-only.
