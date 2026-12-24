# Retrieval comparison: project-history memory, RTX 3060 Ti, 8 GB

This benchmark asks which retrieval method a local assistant's long-term memory should use.

- **Corpus.** About 48,000 chunks (2,475 documents) of one person's engineering history: assistant
  conversations, coding-agent sessions, issues, pull requests, design records and repository documents.
- **Questions.** 150 hand-checked questions in eight categories, with graded relevance and the exact chunks
  that hold each answer.
- **What is published.** The corpus and questions are private, so only aggregate numbers are here. Every
  table is in [RESULTS.md](RESULTS.md), and the machine-readable aggregates are in [results.json](results.json).
- **Harness.** The runner, metrics and methodology are public in [retrieval/](../../retrieval/).

## Setup

- **Hardware and software.**
  - RTX 3060 Ti 8 GB and an Intel Core i7-4930K (no AVX2), Ubuntu.
  - PyTorch 2.15.0+cu132, transformers 5.26.0, sentence-transformers 6.3.0, SQLite 3.45.1.
  - Two production llama-servers stayed loaded on the GPU throughout. Benchmark processes were capped at
    55% of VRAM.
- **Encoding.** Models run in float16. Chunks are capped at 512 tokens. The long-window retrievers embed
  windows of consecutive chunks from one document, up to 24,000 characters and 8,192 tokens.
- **Search.** Every search is exact (no approximate index). FTS5 uses `unicode61` and bm25.
- **Hybrids.** Hybrids use reciprocal rank fusion (k = 60) of two top-100 lists.
- **BGE-M3 multi-vector rescoring.**
  - Rescoring takes the union of the BGE-M3 dense and sparse top 100 and rescores it with the model card's
    weights: 0.4 dense, 0.2 sparse and 0.4 ColBERT.
  - No multi-vector index is stored, so the candidates' multi-vector representations are encoded at query
    time.
- **Relevance.**
  - Authored ground truth.
  - Plus 1,576 blind judgments of every unjudged document that any retriever placed in its top 3.
  - The same judgments are applied to every retriever, and all three models were judged together.
- **Statistics.** Differences are tested with a paired bootstrap over questions (10,000 resamples, 95%
  interval).

## Headline

| Retriever | nDCG@10 | Hit@1 | Evidence@10 | Query p50 |
|---|---:|---:|---:|---:|
| BGE-M3 dense + sparse + multi-vector (`m3_all`) | **0.818** | 0.713 | 0.860 | 2.2 s + 1.9 s candidate encoding (see Cost) |
| BGE-M3 multi-vector alone (`m3_colbert_rerank`) | 0.816 | 0.727 | 0.840 | same |
| BGE-small + FTS5 OR (`hybrid_bge384+or`) | 0.809 | 0.700 | 0.827 | 349 ms |
| BGE-M3 dense + FTS5 OR (`hybrid_m3_dense1024+or`) | 0.809 | 0.680 | 0.853 | 350 ms |
| BGE-M3 dense + sparse (`m3_dense+sparse`) | 0.802 | 0.687 | 0.847 | same as `m3_all` |
| Qwen3 task prompt + FTS5 OR | 0.787 | 0.660 | 0.800 | 417 ms |
| BGE-M3 dense | 0.753 | 0.633 | 0.787 | 38 ms |
| BGE-M3 sparse | 0.741 | 0.633 | 0.727 | 25 ms |
| BGE-small | 0.735 | 0.613 | 0.767 | 24 ms |
| FTS5, OR of terms | 0.712 | 0.553 | 0.707 | 323 ms |
| Qwen3-Embedding-0.6B, 1024 d | 0.710 | 0.547 | 0.700 | 86 ms |
| BGE-M3 sparse, 8,192-token windows | 0.623 | 0.507 | 0.707 | 22 ms |
| Qwen3, 8,192-token windows | 0.617 | 0.447 | 0.667 | 80 ms |
| BGE-M3 dense, 8,192-token windows | 0.560 | 0.380 | 0.653 | 32 ms |
| FTS5, every term required | 0.009 | 0.013 | 0.013 | 4 ms |

The top six are a statistical tie. For example, `m3_all` minus `hybrid_bge384+or` is +0.009 [-0.018, +0.037],
and the BGE-M3 dense + FTS5 hybrid minus `hybrid_bge384+or` is 0.000 [-0.020, +0.019].

## Model reviews

### SQLite FTS5

- **The all-terms query is unusable.** The query builder in the application's code quotes every term and
  requires all of them (implicit AND). That application has no retrieval in operation yet; this tests the
  design. It returns nothing for 98% of these natural-language questions. Any
  hybrid built on it is the vector leg alone.
- **The OR query is a real baseline.** Joining the same terms with OR and ranking by bm25 scores 0.712.
  - That is level with Qwen3 and BGE-small alone; neither difference is significant.
  - It is the best retriever of all on exact-identifier questions (hybrid_exact 0.830).
  - It is weak on paraphrase (0.528).
- **It is cheap to index.** The index builds in 4 s and adds 23 MiB.
- **But its queries are slow.** At 323 ms p50, OR queries over common terms are the slowest non-rescoring
  leg here. Every FTS5 hybrid inherits that cost.

### BGE-small-en-v1.5 (384 d)

- **Alone, it is roughly level with Qwen3 at 1024 d and with FTS5 OR.** It scores 0.735 at 24 ms per query,
  indexes in 85 s, and needs 65 MiB of weights and 95 MiB of vectors.
- **Fused with FTS5 OR, it reaches the top tier.** The hybrid scores 0.809, +0.074 [+0.044, +0.106] over
  BGE-small alone.
  - It has the best MRR of any retriever (0.952).
  - It is the cheapest top-tier option by a wide margin.
- **Weak spots:** paraphrase questions and choosing the current decision over a superseded one (0.444).

### Qwen3-Embedding-0.6B

- **1024 d (0.710).** No better than BGE-small or FTS5 OR on this corpus, despite 17 times the weights.
  - It indexes slowly: 1,245 s, 39 chunks/s.
  - Its strong showing on public benchmarks did not carry over here.
- **512 d (Matryoshka truncation, 0.701).** Within noise of 1024 d: -0.009 [-0.025, +0.007].
- **Task-specific instruction (0.718).** Replacing the web-search instruction with one written for project
  history changed little: +0.008 [-0.008, +0.024].
- **Hybrids with FTS5 OR (0.781-0.787).** These help a lot, but stay below the top tier.
- **8,192-token windows (0.617).** Significantly worse than its own 512-token chunks: -0.093 [-0.131, -0.056].

### BAAI/bge-m3

- **Dense, 1024 d (0.753).** The best single dense model here.
  - Significantly better than Qwen3 1024 d: +0.043 [+0.003, +0.081].
  - Not significantly better than BGE-small: +0.018 [-0.013, +0.047].
  - This reverses the [public BEIR result](../2026-12-07-embeddings-rtx-3060-ti/comparison.md), where BGE-M3
    dense was the weakest of five models. Results on standard datasets did not predict results on this
    corpus.
- **Sparse lexical weights (0.741).** A usable replacement for FTS5.
  - Level with FTS5 OR (+0.030 [-0.015, +0.075]) at 25 ms instead of 323 ms.
  - Comes from the same forward pass as the dense vector.
  - Weak on paraphrase (0.444), like FTS5.
- **Multi-vector (ColBERT) rescoring (0.816 alone, 0.818 combined with dense and sparse).**
  - The highest scores in the benchmark, and the highest Hit@1 (0.727).
  - Adds +0.084 [+0.052, +0.117] over BGE-small alone, and reaches the hybrid tier without FTS5.
  - Dense + sparse rescoring without ColBERT scores 0.802.
- **8,192-token windows (dense 0.560, sparse 0.623).**
  - Like Qwen3, much worse than 512-token chunks. Dense is -0.175 against BGE-small.
  - A whole document embedded as one vector loses the specific passage a question asks about. For every
    model, long windows scored lower than the same model's chunks in every one of the eight categories,
    long-context questions included.
- **Hybrid with FTS5 OR.** Fusing with FTS5 gains little over BGE-M3's own sparse weights:
  - dense + FTS5 OR: 0.809;
  - all three outputs + FTS5 OR: 0.817.
  The dense + FTS5 hybrid has the best current-over-superseded ordering (0.667).

## Cost

| | BGE-small | Qwen3-0.6B | BGE-M3 |
|---|---:|---:|---:|
| Weights in VRAM | 65 MiB | 1,136 MiB | 1,085 MiB |
| Index time, 48,485 chunks | 85 s | 1,245 s | 544 s |
| Stored index (float32, SQLite) | 95 MiB | 213 MiB | 328 MiB (dense + 6.0 M sparse terms) |
| Query p50, single retriever | 24 ms | 86 ms | 25-38 ms dense or sparse |

- **A stored multi-vector index is large.** For this corpus it would be about 36 GB at float16, so it was not
  built.
- **The alternative costs per query.** Re-encoding the 100-200 candidates of each query cost 1.9 s p50 on the
  GPU.
- **Scoring was CPU-bound.**
  - Multi-vector scoring ran in float32 numpy on a CPU without AVX2 and took about 2.1 s per query.
  - The same scoring takes about 33 ms for 200 candidates on this GPU, and about 0.1 s on a recent CPU.
  - So the rescoring latencies in the table overstate a tuned deployment, but candidate encoding remains.

## BGE-small served by llama.cpp

BGE-small was also run through a llama.cpp `llama-server` and compared with the PyTorch results above.

- **Server settings.** It was a long-running server on the same GPU, independent of this benchmark: llama.cpp
  v1.0.0, `bge-small-en-v1.5` GGUF in float16, `--embeddings --pooling cls`, 512-token context and batch.
- **Test traffic.** It received only embedding and tokenize requests, one at a time: all 150 questions and all
  48,485 chunks, built exactly as the PyTorch run built them.

| | Result |
|---|---|
| Cosine to PyTorch embeddings (both L2-normalized in float32) | mean 0.99999; at least 0.999997 for 99% of chunks; minimum 0.965 |
| Normalization and pooling | both L2-normalized, both CLS pooling |
| Identical token ids | 150/150 queries, 1,993/2,000 sampled chunks |
| Same top-1 chunk | 149/150 questions |
| Mean top-10 chunk overlap | 0.990 |
| nDCG@10, end to end | 0.7341 against 0.7349; difference -0.0007 [-0.0022, +0.0006] |
| nDCG@10 fused with FTS5 OR | 0.8092 against 0.8089 |
| Query encoding p50 / p95 | 6.0 / 8.1 ms (HTTP round trip) against 14.1 / 14.6 ms (PyTorch, in-process) |

- **Tokenization differs only for some non-Latin scripts.** llama.cpp's WordPiece tokenizer splits Hangul and
  some Devanagari characters differently from the Hugging Face tokenizer. All 20 chunks with the lowest cosine
  contain such text. English text and code tokenize identically.
- **`llama-server` does not truncate.**
  - It rejects any input over its 512-token batch with an error. That was 10.3% of this corpus's chunks, which
    PyTorch truncates silently.
  - A client must truncate to 512 tokens (or chunk smaller). Sent as truncated token ids, those chunks match
    PyTorch (minimum cosine 0.999994).
- **The server's existing workload was unaffected.** Both servers on the GPU stayed healthy throughout and
  were not restarted.

The BGE-small results in this report therefore apply to a llama.cpp deployment, given client-side truncation.

## Recommendation

Nothing has been selected or deployed. These are the indications for whoever chooses:

1. **The cheapest top-tier option is BGE-small + FTS5 OR.**
   - It is statistically tied with the best, though not identical: 0.809 against BGE-M3's 0.818.
   - It uses 65 MiB of weights and indexes in under 2 minutes.
   - It can be served by llama.cpp with the same results (see below).
   - Its FTS5 leg should be made faster: OR queries take 323 ms.
   - Or that leg could be replaced by BGE-M3 sparse weights, if BGE-M3 is adopted.
2. **The best single model is BGE-M3**, if 1 GB of VRAM is available.
   - Dense + sparse from one pass, fused, gives top-tier quality with no FTS5 index.
   - Multi-vector rescoring adds a little more but needs GPU scoring and either about 2 s per query of
     candidate encoding or a very large index. That is not worth it at this corpus size unless latency does
     not matter.
3. **Do not embed long windows.** For every model, 512-token chunks beat 8,192-token windows by a wide,
   significant margin.
4. **Never require every query term in FTS5** for natural-language questions.
5. **Qwen3-Embedding-0.6B is not recommended for this corpus.** It is the slowest to index, and alone it
   is no better than BGE-small.

One corpus and one author's questions: confirm on your own data before relying on these differences.
