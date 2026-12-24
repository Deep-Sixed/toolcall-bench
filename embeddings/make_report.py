#!/usr/bin/env python3
"""Build comparison.md from the per-model JSON files written by embed_bench.py."""
import json
import sys
from pathlib import Path

ORDER = ["all-MiniLM-L6-v2", "bge-small-en-v1.5", "nomic-embed-text-v1.5",
         "bge-m3", "Qwen3-Embedding-0.6B"]


def main(results_dir):
    d = Path(results_dir)
    runs = [json.loads((d / f"{m}.json").read_text()) for m in ORDER if (d / f"{m}.json").exists()]
    sets = list(runs[0]["datasets"])
    v = runs[0]["versions"]
    out = []
    w = out.append
    w("# Embedding comparison: RTX 3060 Ti, 8 GB\n")
    w(f"GPU: {runs[0]['gpu']}. Intel Core i7-4930K, Ubuntu. PyTorch {v['torch']} (CUDA {v['cuda']}), "
      f"transformers {v['transformers']}, sentence-transformers {v['sentence_transformers']}, "
      f"Python {v['python']}.\n")
    for r in runs:
        rv = r["versions"]
        if (rv["transformers"], rv["sentence_transformers"]) != (v["transformers"], v["sentence_transformers"]):
            w(f"Exception: {r['model']} ran with transformers {rv['transformers']} and sentence-transformers "
              f"{rv['sentence_transformers']} (PyTorch {rv['torch']}), because its custom model code does not "
              "load under transformers 5.x.\n")
    w("All models ran in float16 through sentence-transformers, batch size 32, input capped at 512 tokens "
      "(256 for all-MiniLM-L6-v2, its trained limit). Retrieval is exact cosine search over the full corpus. "
      "Each model used its documented query/document prompts. Single run per model. "
      "Two production llama-servers stayed loaded on the GPU (about 2 GB VRAM) during the run.\n")
    w("Datasets are the BEIR test splits: " + ", ".join(
        f"{s} ({runs[0]['datasets'][s]['docs']:,} docs, {runs[0]['datasets'][s]['queries']} queries)" for s in sets) + ".\n")

    w("## Retrieval quality (native dimensions)\n")
    hdr = "| Model | Dims | " + " | ".join(f"{s} nDCG@10 | {s} R@100" for s in sets) + " | Mean nDCG@10 |"
    w(hdr)
    w("|---|---:|" + "---:|---:|" * len(sets) + "---:|")
    rows = []
    for r in runs:
        nd = str(r["native_dims"])
        vals = [r["datasets"][s]["metrics"][nd] for s in sets]
        mean = sum(x["ndcg@10"] for x in vals) / len(vals)
        rows.append((mean, r, vals))
    for mean, r, vals in sorted(rows, key=lambda t: -t[0]):
        cells = " | ".join(f"{x['ndcg@10']:.4f} | {x['recall@100']:.4f}" for x in vals)
        w(f"| [{r['model']}]({r['model']}.json) | {r['native_dims']} | {cells} | **{mean:.4f}** |")
    w("")

    mrl = [r for r in runs if len(r["datasets"][sets[0]]["metrics"]) > 1]
    if mrl:
        w("## Matryoshka truncation (same embeddings, first N dims, renormalized)\n")
        w("| Model | Dims | " + " | ".join(f"{s} nDCG@10" for s in sets) + " | Mean |")
        w("|---|---:|" + "---:|" * len(sets) + "---:|")
        for r in mrl:
            for dim in sorted(r["datasets"][sets[0]]["metrics"], key=int, reverse=True):
                vals = [r["datasets"][s]["metrics"][dim]["ndcg@10"] for s in sets]
                w(f"| {r['model']} | {dim} | " + " | ".join(f"{x:.4f}" for x in vals)
                  + f" | {sum(vals)/len(vals):.4f} |")
        w("")

    w("## Speed and memory\n")
    w("| Model | Weights VRAM | Peak VRAM | " + " | ".join(f"{s} docs/s" for s in sets)
      + " | Query p50 ms | Query p95 ms |")
    w("|---|---:|---:|" + "---:|" * len(sets) + "---:|---:|")
    for r in runs:
        s0 = r["datasets"][sets[0]]["single_query_latency_ms"]
        w(f"| {r['model']} | {r['weights_vram_mib']} MiB | {r['peak_vram_mib']} MiB | "
          + " | ".join(f"{r['datasets'][s]['corpus_docs_per_second']:,.0f}" for s in sets)
          + f" | {s0['p50']:.1f} | {s0['p95']:.1f} |")
    w("")
    w(f"Query latency is one query per call ({sets[0]}, first 200 test queries), GPU-synchronized, after warm-up. "
      "VRAM is what PyTorch allocated for this process, not counting the CUDA context. "
      "`load_seconds` in each JSON includes the first-time download for most models, so it is not compared here.\n")

    w("## Models\n")
    w("| Model | Repository | Revision | Query prompt | Document prompt |")
    w("|---|---|---|---|---|")
    for r in runs:
        qp = json.dumps(r["query_prompt"]) if r["query_prompt"] else "none"
        dp = json.dumps(r["doc_prompt"]) if r["doc_prompt"] else "none"
        w(f"| {r['model']} | [{r['repo']}](https://huggingface.co/{r['repo']}) | `{(r['revision'] or '?')[:10]}` | `{qp}` | `{dp}` |")
    w("")
    return "\n".join(out)


if __name__ == "__main__":
    text = main(sys.argv[1])
    (Path(sys.argv[1]) / "comparison.md").write_text(text)
    print(text)
