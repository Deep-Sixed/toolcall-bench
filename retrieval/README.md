# Retrieval Bench

Compares keyword search, embedding search and hybrids on **your own** documents and questions, so you can pick a
retrieval method for a memory or search feature from evidence instead of public leaderboards. The companion
[Embedding Bench](../embeddings/README.md) scores models on public BEIR sets; this one scores whole retrieval
setups (chunking, model, dimensions, context window, fusion) on a corpus you supply.

What it compares:

- **SQLite FTS5** keyword search, with all query words required (`and`) or any word (`or`), ranked by bm25.
- **Vector search** with any `sentence-transformers` embedding model, at its full width or truncated to fewer
  dimensions (Matryoshka), over chunks or over long windows of consecutive chunks.
- **BGE-M3's three outputs** from one model: dense vectors, sparse lexical weights (searched as an inverted
  matrix), and multi-vector (ColBERT-style) late-interaction scores, used to rescore the union of other
  retrievers' candidates with any weighting of the three.
- **Hybrids**: reciprocal rank fusion of any retrievers, with optional weights.

What it measures: nDCG@10, MRR@10, Hit@1/5, Recall@5/10/20, whether the exact answering passage is retrieved
(Evidence@k), whether the current decision outranks a superseded one, per-query latency, indexing throughput,
RAM, VRAM and storage. Paired bootstrap confidence intervals say which differences are real.

SQLite is the only store. Search is exact, so a result reflects the model and chunking, not an approximate index.

## Quick start (CPU, no downloads)

```sh
python -m pip install numpy scipy pytest
python retrieval/make_synthetic.py
python retrieval/rbench.py retrieval/configs/synthetic-cpu.json all
python retrieval/make_report.py retrieval/results/synthetic-cpu
python -m pytest retrieval
```

The synthetic corpus describes an invented project (56 documents, 24 questions). `synthetic-cpu.json` uses a
built-in feature-hashing encoder so the whole pipeline runs anywhere; it is a smoke test, not a baseline.

## Real models (GPU)

```sh
python -m venv .venv
.venv/bin/pip install numpy scipy torch "sentence-transformers>=5" "transformers>=4.51" huggingface_hub
.venv/bin/python retrieval/rbench.py retrieval/configs/synthetic-gpu.json all
```

`synthetic-gpu.json` is the configuration used for the published results below: FTS5, BGE-small-en-v1.5 (384 d),
Qwen3-Embedding-0.6B at 1024 and 512 dimensions, with a task-specific instruction, and over 24,000-character
windows at 8,192 tokens, BGE-M3 (dense, sparse, multi-vector, and dense and sparse over the same long windows),
plus hybrids. `vram_fraction` caps the process's share of GPU memory so it can run next
to other GPU services.

## Your own data

Put three files somewhere and point a config at them. Paths resolve against the config file.

**Corpus**, either documents (`corpus.docs`), which the harness chunks:

```json
{"doc_id": "adr-007", "text": "Status: accepted. ...", "title": "ADR 007: ...", "timestamp": "2026-04-03", "source": "adr"}
```

or chunks you made yourself (`corpus.chunks`), used as they are:

```json
{"chunk_id": "adr-007#0", "doc_id": "adr-007", "header": "adr | ADR 007: ... | 2026-04-03", "body": "Status: accepted. ..."}
```

**Questions** (`questions`): graded relevance per document (2 answers it, 1 supports it), and optionally the
answering passage, as chunk ids (`evidence`) or as substrings that survive re-chunking (`evidence_text`), and
`current`/`superseded` document lists for questions about decisions that were later reversed:

```json
{"qid": "S014", "category": "superseded_decision", "query": "Where are thumbnails stored?",
 "relevant": {"adr-007": 2, "adr-001": 1}, "evidence_text": ["cache/thumbs/"],
 "current": ["adr-007"], "superseded": ["adr-001"]}
```

**Judgments** (`judgments`, optional): grades for documents the retrievers found that the question author had
not graded. See [pooling](METHODOLOGY.md#5-pooling-and-judgments).

### Configuration

| Key | Meaning |
|---|---|
| `chunking` | `max_chars` (default 1200), `overlap_chars` (0), `header` (prefix each chunk with source, title and date), `max_chars_by_source` (per-source override) |
| `fts5.tokenize` | FTS5 tokenizer, default `unicode61` |
| `models.<name>` | `backend` (`sentence-transformers`, `bge-m3` or `hashing`), `repo`, `revision`, `max_seq`, `batch`, `batch_window`, `dtype`, `query_prompt`, `document_prompt`, `tokenizer_kwargs`, `trust_remote_code` |
| `windows.<name>` | `max_chars` of a long window; windows never cross documents |
| `retrievers[]` | `fts5`: `query` `and`/`or`. `vector`: `model`, `dims`, `window`, `max_seq`, `query_prompt`. `sparse` (bge-m3 only): `model`, `window`, `max_seq`. `multivector` (bge-m3 only): `model`, `candidates` (retrievers whose top `depth` are rescored), `depth`, `weights` (`dense`, `sparse`, `colbert`). `hybrid`: `members`, `rrf_k`, `weights` |
| `eval` | `k` (10), `bootstrap` resamples, `references` for paired comparisons, `pool_depth` |
| `top_n` | results kept per retriever (100) |
| `device`, `vram_fraction` | `auto`/`cuda`/`cpu`; fraction of GPU memory this process may use |

Vector retrievers that share a model, window and `max_seq` share one index; a smaller `dims` truncates it. A
`bge-m3` index holds dense vectors and sparse weights together, so `embed` runs once for both. Multi-vector
rescoring encodes the candidates at query time rather than storing one vector per token; `multivector`
retrievers that share candidates and depth share that encoding.

### Commands

```sh
rbench.py CONFIG chunk         # chunk the corpus into work_dir/chunks.sqlite
rbench.py CONFIG index-fts     # build the FTS5 index
rbench.py CONFIG embed [NAME]  # encode every vector index, or only one retriever's or model's
rbench.py CONFIG search        # run every retriever on every question
rbench.py CONFIG pool [-k 3]   # list unjudged documents in any retriever's top k
pool_view.py CONFIG            # print them for judging
rbench.py CONFIG eval          # metrics -> results_dir/results.json, per_query.jsonl
make_report.py RESULTS_DIR     # results_dir/RESULTS.md
```

`all` runs chunk, index-fts, embed, search and eval.

## Published results

- [Project-history retrieval on RTX 3060 Ti, 8 GB, 2026-12-07](../published-results/2026-12-07-retrieval-rtx-3060-ti/comparison.md):
  FTS5, BGE-small-en-v1.5, Qwen3-Embedding-0.6B (1024 d, 512 d, long windows), BGE-M3 (dense, sparse,
  multi-vector, 8,192-token windows) and hybrids on a private corpus of
  about 48,000 chunks of engineering conversations, issues and design documents, with 150 hand-checked
  questions. Only aggregate results are published; the corpus and questions are private.

See [METHODOLOGY.md](METHODOLOGY.md) for how to build a corpus and questions that give trustworthy results.
