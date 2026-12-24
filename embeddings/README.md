# Embedding Bench

A small companion benchmark for embedding models. Embedding models do not make tool calls, so they are not scored by the main tool-call suite. This one measures what matters for retrieval instead:

- **Quality:** nDCG@10, Recall@100 and MRR@10 on the BEIR test splits of SciFact and NFCorpus, using exact cosine search over the full corpus.
- **Matryoshka truncation:** for models trained for it (Nomic Embed v1.5, Qwen3-Embedding), the same embeddings are also scored at 512 and 256 dimensions.
- **Speed:** corpus encode throughput (docs/s, batch 32) and single-query latency (p50/p95 over 200 queries).
- **Memory:** VRAM for weights and peak VRAM during the run.

All models run in float16 through `sentence-transformers` with input capped at 512 tokens, and each uses its documented query and document prompts. The prompts, revisions and library versions are recorded in each model's JSON.

## Run

Needs Python 3.10+ and a CUDA GPU.

```sh
python -m venv .venv
.venv/bin/pip install torch "sentence-transformers>=5" "transformers>=4.51" einops
.venv/bin/python embeddings/embed_bench.py --data data --out results
.venv/bin/python embeddings/make_report.py results
```

Use `--model` and `--dataset` (repeatable) to run a subset. `--vram-fraction` (default 0.6) caps this process's share of GPU memory so it can run next to other GPU services. Datasets download from the BEIR mirror on first use.

## Results

- [RTX 3060 Ti, 8 GB, 2026-12-07](../published-results/2026-12-07-embeddings-rtx-3060-ti/comparison.md): all-MiniLM-L6-v2, BGE-small-en-v1.5, Nomic Embed Text v1.5, BGE-M3 (dense), Qwen3-Embedding-0.6B
