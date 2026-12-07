#!/usr/bin/env python3
"""Embedding-model benchmark: retrieval quality on BEIR datasets plus speed and VRAM.

For each model and dataset it encodes the full corpus and the test queries, ranks
documents by exact cosine similarity, and scores nDCG@10, Recall@100 and MRR@10
against the BEIR qrels. It also measures corpus throughput, single-query latency
and peak VRAM. Models that support Matryoshka truncation are also scored at
smaller dimensions from the same embeddings.

Usage:
  python embed_bench.py --data DIR --out DIR [--model KEY ...] [--dataset NAME ...]
"""
import argparse
import json
import math
import os
import platform
import statistics
import sys
import time
import zipfile
import urllib.request
from pathlib import Path

import numpy as np
import torch

BEIR_URL = "https://public.ukp.informatik.tu-darmstadt.de/thakur/BEIR/datasets/{name}.zip"
DATASETS = ["scifact", "nfcorpus"]
MAX_SEQ = 512  # common cap so long-context models are compared on equal input
BATCH = 32
LATENCY_QUERIES = 200
SEED = 42

MODELS = {
    "all-MiniLM-L6-v2": dict(
        repo="sentence-transformers/all-MiniLM-L6-v2", dims=384,
        query={}, doc={}, max_seq=256, mrl=[]),
    "bge-small-en-v1.5": dict(
        repo="BAAI/bge-small-en-v1.5", dims=384,
        query={"prompt": "Represent this sentence for searching relevant passages: "},
        doc={}, mrl=[]),
    "nomic-embed-text-v1.5": dict(
        repo="nomic-ai/nomic-embed-text-v1.5", dims=768, trust_remote_code=True,
        query={"prompt": "search_query: "}, doc={"prompt": "search_document: "},
        mrl=[512, 256]),
    "bge-m3": dict(
        repo="BAAI/bge-m3", dims=1024, query={}, doc={}, mrl=[]),
    "Qwen3-Embedding-0.6B": dict(
        repo="Qwen/Qwen3-Embedding-0.6B", dims=1024,
        query={"prompt_name": "query"}, doc={}, mrl=[512, 256],
        tokenizer_kwargs={"padding_side": "left"}),
}


def fetch_dataset(name, data_dir):
    root = Path(data_dir) / name
    if not (root / "corpus.jsonl").exists():
        Path(data_dir).mkdir(parents=True, exist_ok=True)
        zpath = Path(data_dir) / f"{name}.zip"
        urllib.request.urlretrieve(BEIR_URL.format(name=name), zpath)
        with zipfile.ZipFile(zpath) as z:
            z.extractall(data_dir)
    corpus = {}
    with open(root / "corpus.jsonl", encoding="utf-8") as f:
        for line in f:
            d = json.loads(line)
            corpus[d["_id"]] = (d.get("title", "") + " " + d["text"]).strip()
    qrels = {}
    with open(root / "qrels" / "test.tsv", encoding="utf-8") as f:
        next(f)
        for line in f:
            qid, did, score = line.rstrip("\n").split("\t")
            if int(score) > 0:
                qrels.setdefault(qid, {})[did] = int(score)
    queries = {}
    with open(root / "queries.jsonl", encoding="utf-8") as f:
        for line in f:
            d = json.loads(line)
            if d["_id"] in qrels:
                queries[d["_id"]] = d["text"]
    return corpus, queries, qrels


def score(q_emb, d_emb, qids, dids, qrels, k_ndcg=10, k_recall=100):
    q = torch.nn.functional.normalize(torch.from_numpy(q_emb).float().cuda(), dim=1)
    d = torch.nn.functional.normalize(torch.from_numpy(d_emb).float().cuda(), dim=1)
    top = torch.topk(q @ d.T, k=k_recall, dim=1).indices.cpu().numpy()
    ndcgs, recalls, mrrs = [], [], []
    for i, qid in enumerate(qids):
        rel = qrels[qid]
        ranked = [dids[j] for j in top[i]]
        dcg = sum(rel.get(did, 0) / math.log2(r + 2) for r, did in enumerate(ranked[:k_ndcg]))
        ideal = sorted(rel.values(), reverse=True)[:k_ndcg]
        idcg = sum(g / math.log2(r + 2) for r, g in enumerate(ideal))
        ndcgs.append(dcg / idcg if idcg else 0.0)
        recalls.append(len(set(ranked) & set(rel)) / len(rel))
        rr = 0.0
        for r, did in enumerate(ranked[:10]):
            if did in rel:
                rr = 1.0 / (r + 1)
                break
        mrrs.append(rr)
    return {
        "ndcg@10": round(float(np.mean(ndcgs)), 4),
        "recall@100": round(float(np.mean(recalls)), 4),
        "mrr@10": round(float(np.mean(mrrs)), 4),
    }


def run_model(key, cfg, datasets, data_dir):
    from sentence_transformers import SentenceTransformer
    import transformers
    import sentence_transformers

    torch.manual_seed(SEED)
    torch.cuda.empty_cache()
    torch.cuda.reset_peak_memory_stats()
    t0 = time.perf_counter()
    kwargs = dict(device="cuda", trust_remote_code=cfg.get("trust_remote_code", False),
                  model_kwargs={"torch_dtype": torch.float16})
    if cfg.get("tokenizer_kwargs"):
        kwargs["tokenizer_kwargs"] = cfg["tokenizer_kwargs"]
    model = SentenceTransformer(cfg["repo"], **kwargs)
    model.max_seq_length = min(cfg.get("max_seq", MAX_SEQ), MAX_SEQ)
    load_s = time.perf_counter() - t0
    weights_mib = torch.cuda.memory_allocated() / 2**20

    try:
        from huggingface_hub import HfApi
        revision = HfApi().model_info(cfg["repo"]).sha
    except Exception:
        revision = None

    enc = dict(batch_size=BATCH, convert_to_numpy=True, normalize_embeddings=True,
               show_progress_bar=False)
    # warm-up
    model.encode(["warm up"] * 8, **enc, **cfg["query"])
    model.encode(["warm up"] * 8, **enc, **cfg["doc"])

    result = {
        "model": key, "repo": cfg["repo"], "revision": revision,
        "native_dims": cfg["dims"], "max_seq_length": model.max_seq_length,
        "dtype": "float16", "batch_size": BATCH,
        "query_prompt": cfg["query"], "doc_prompt": cfg["doc"],
        "load_seconds": round(load_s, 2), "weights_vram_mib": round(weights_mib),
        "versions": {"torch": torch.__version__, "cuda": torch.version.cuda,
                     "transformers": transformers.__version__,
                     "sentence_transformers": sentence_transformers.__version__,
                     "python": platform.python_version()},
        "datasets": {},
    }

    for name in datasets:
        corpus, queries, qrels = fetch_dataset(name, data_dir)
        dids, docs = list(corpus), list(corpus.values())
        qids, qtexts = list(queries), list(queries.values())

        torch.cuda.synchronize(); t = time.perf_counter()
        d_emb = model.encode(docs, **enc, **cfg["doc"])
        torch.cuda.synchronize(); doc_s = time.perf_counter() - t

        torch.cuda.synchronize(); t = time.perf_counter()
        q_emb = model.encode(qtexts, **enc, **cfg["query"])
        torch.cuda.synchronize(); qbatch_s = time.perf_counter() - t

        lat = []
        for text in qtexts[:LATENCY_QUERIES]:
            torch.cuda.synchronize(); t = time.perf_counter()
            model.encode([text], **enc, **cfg["query"])
            torch.cuda.synchronize(); lat.append((time.perf_counter() - t) * 1000)
        lat.sort()

        assert d_emb.shape[1] == cfg["dims"], (d_emb.shape, cfg["dims"])
        ds = {
            "docs": len(docs), "queries": len(qids),
            "metrics": {str(cfg["dims"]): score(q_emb, d_emb, qids, dids, qrels)},
            "corpus_encode_seconds": round(doc_s, 2),
            "corpus_docs_per_second": round(len(docs) / doc_s, 1),
            "query_batch_per_second": round(len(qids) / qbatch_s, 1),
            "single_query_latency_ms": {
                "n": len(lat), "p50": round(statistics.median(lat), 2),
                "p95": round(lat[int(0.95 * (len(lat) - 1))], 2)},
        }
        for dim in cfg["mrl"]:
            ds["metrics"][str(dim)] = score(q_emb[:, :dim], d_emb[:, :dim], qids, dids, qrels)
        result["datasets"][name] = ds
        print(json.dumps({"model": key, "dataset": name, **ds["metrics"][str(cfg["dims"])],
                          "docs_per_s": ds["corpus_docs_per_second"]}), flush=True)

    result["peak_vram_mib"] = round(torch.cuda.max_memory_allocated() / 2**20)
    del model
    torch.cuda.empty_cache()
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--model", action="append", choices=list(MODELS))
    ap.add_argument("--dataset", action="append", choices=DATASETS)
    ap.add_argument("--vram-fraction", type=float, default=0.6,
                    help="cap this process's share of GPU memory (protects other GPU users)")
    a = ap.parse_args()
    torch.cuda.set_per_process_memory_fraction(a.vram_fraction)
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    for key in a.model or list(MODELS):
        res = run_model(key, MODELS[key], a.dataset or DATASETS, a.data)
        res["gpu"] = torch.cuda.get_device_name(0)
        (out / f"{key}.json").write_text(json.dumps(res, indent=2) + "\n")


if __name__ == "__main__":
    sys.exit(main())
