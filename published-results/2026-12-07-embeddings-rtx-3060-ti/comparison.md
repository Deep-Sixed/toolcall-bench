# Embedding comparison: RTX 3060 Ti, 8 GB

GPU: NVIDIA GeForce RTX 3060 Ti. Intel Core i7-4930K, Ubuntu. PyTorch 2.15.0+cu132 (CUDA 13.2), transformers 5.26.0, sentence-transformers 6.3.0, Python 3.12.3.

Exception: nomic-embed-text-v1.5 ran with transformers 4.57.6 and sentence-transformers 5.1.2 (PyTorch 2.15.0+cu132), because its custom model code does not load under transformers 5.x.

All models ran in float16 through sentence-transformers, batch size 32, input capped at 512 tokens (256 for all-MiniLM-L6-v2, its trained limit). Retrieval is exact cosine search over the full corpus. Each model used its documented query/document prompts. Single run per model. Two production llama-servers stayed loaded on the GPU (about 2 GB VRAM) during the run.

Datasets are the BEIR test splits: scifact (5,183 docs, 300 queries), nfcorpus (3,633 docs, 323 queries).

## Retrieval quality (native dimensions)

| Model | Dims | scifact nDCG@10 | scifact R@100 | nfcorpus nDCG@10 | nfcorpus R@100 | Mean nDCG@10 |
|---|---:|---:|---:|---:|---:|---:|
| [bge-small-en-v1.5](bge-small-en-v1.5.json) | 384 | 0.7128 | 0.9417 | 0.3438 | 0.3110 | **0.5283** |
| [Qwen3-Embedding-0.6B](Qwen3-Embedding-0.6B.json) | 1024 | 0.6998 | 0.9533 | 0.3562 | 0.3279 | **0.5280** |
| [nomic-embed-text-v1.5](nomic-embed-text-v1.5.json) | 768 | 0.7032 | 0.9283 | 0.3472 | 0.2978 | **0.5252** |
| [all-MiniLM-L6-v2](all-MiniLM-L6-v2.json) | 384 | 0.6463 | 0.9250 | 0.3167 | 0.3114 | **0.4815** |
| [bge-m3](bge-m3.json) | 1024 | 0.6415 | 0.9037 | 0.3177 | 0.2838 | **0.4796** |

## Matryoshka truncation (same embeddings, first N dims, renormalized)

| Model | Dims | scifact nDCG@10 | nfcorpus nDCG@10 | Mean |
|---|---:|---:|---:|---:|
| nomic-embed-text-v1.5 | 768 | 0.7032 | 0.3472 | 0.5252 |
| nomic-embed-text-v1.5 | 512 | 0.7007 | 0.3340 | 0.5173 |
| nomic-embed-text-v1.5 | 256 | 0.6831 | 0.3250 | 0.5040 |
| Qwen3-Embedding-0.6B | 1024 | 0.6998 | 0.3562 | 0.5280 |
| Qwen3-Embedding-0.6B | 512 | 0.6909 | 0.3455 | 0.5182 |
| Qwen3-Embedding-0.6B | 256 | 0.6655 | 0.3296 | 0.4975 |

## Speed and memory

| Model | Weights VRAM | Peak VRAM | scifact docs/s | nfcorpus docs/s | Query p50 ms | Query p95 ms |
|---|---:|---:|---:|---:|---:|---:|
| all-MiniLM-L6-v2 | 44 MiB | 118 MiB | 1,410 | 1,197 | 8.0 | 12.1 |
| bge-small-en-v1.5 | 110 MiB | 263 MiB | 639 | 589 | 16.1 | 18.1 |
| nomic-embed-text-v1.5 | 265 MiB | 771 MiB | 198 | 186 | 24.6 | 27.2 |
| bge-m3 | 1083 MiB | 1476 MiB | 102 | 97 | 29.6 | 35.1 |
| Qwen3-Embedding-0.6B | 1136 MiB | 1610 MiB | 46 | 42 | 59.6 | 68.9 |

Query latency is one query per call (scifact, first 200 test queries), GPU-synchronized, after warm-up. VRAM is what PyTorch allocated for this process, not counting the CUDA context. `load_seconds` in each JSON includes the first-time download for most models, so it is not compared here.

## Models

| Model | Repository | Revision | Query prompt | Document prompt |
|---|---|---|---|---|
| all-MiniLM-L6-v2 | [sentence-transformers/all-MiniLM-L6-v2](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2) | `1110a243fd` | `none` | `none` |
| bge-small-en-v1.5 | [BAAI/bge-small-en-v1.5](https://huggingface.co/BAAI/bge-small-en-v1.5) | `5c38ec7c40` | `{"prompt": "Represent this sentence for searching relevant passages: "}` | `none` |
| nomic-embed-text-v1.5 | [nomic-ai/nomic-embed-text-v1.5](https://huggingface.co/nomic-ai/nomic-embed-text-v1.5) | `e9b6763023` | `{"prompt": "search_query: "}` | `{"prompt": "search_document: "}` |
| bge-m3 | [BAAI/bge-m3](https://huggingface.co/BAAI/bge-m3) | `5617a9f61b` | `none` | `none` |
| Qwen3-Embedding-0.6B | [Qwen/Qwen3-Embedding-0.6B](https://huggingface.co/Qwen/Qwen3-Embedding-0.6B) | `97b0c614be` | `{"prompt_name": "query"}` | `none` |

## Notes

- **Quality is close at the top.** BGE-small, Qwen3-Embedding-0.6B and Nomic v1.5 are within 0.003 mean nDCG@10 of each other. Qwen3 wins NFCorpus and has the best SciFact recall@100; BGE-small wins SciFact at a fraction of the size.
- **Speed differs by ~30x.** all-MiniLM-L6-v2 encodes about 1,400 docs/s; Qwen3-Embedding-0.6B about 46 docs/s. For bulk indexing on this GPU, BGE-small gives the best quality per second.
- **BGE-M3 is scored in dense mode only.** Its sparse and multi-vector (ColBERT) outputs, and its multilingual strength, are not measured by these two English datasets.
- **Qwen3 used its default `query` instruction** from the model's sentence-transformers config. Task-specific instructions may score higher.
- **Matryoshka:** halving dimensions costs about 0.008 to 0.010 mean nDCG@10 for both Nomic and Qwen3; quartering costs 0.02 to 0.03.
- **Sanity check:** all-MiniLM-L6-v2 and BGE-small scores match their published MTEB values for these datasets to within about 0.01.
- Production stayed healthy: both llama-servers returned 200 on every 5-second health check during the run, and total GPU memory peaked at 4,168 MiB of 8,192.
- Dataset zips from the BEIR mirror: `scifact.zip` SHA-256 `536e1444…0165`, `nfcorpus.zip` SHA-256 `efe5be03…1b0b`.

Reproduce with [embeddings/embed_bench.py](../../embeddings/embed_bench.py); see [embeddings/README.md](../../embeddings/README.md).
