#!/usr/bin/env python3
"""Retrieval benchmark: SQLite FTS5 keyword search, embedding vector search and hybrids, on your own corpus.

Everything is driven by one JSON config (see configs/). Every retriever searches the same chunks, and SQLite is
the only store: chunks and the FTS5 index live in chunks.sqlite, each embedding index lives in its own SQLite file
as float32 BLOBs, and vector search is exact (brute-force cosine), so ranking quality is not confounded by an
approximate index.

  rbench.py CONFIG chunk          split corpus documents into chunks (or load pre-chunked input)
  rbench.py CONFIG index-fts      build the FTS5 index
  rbench.py CONFIG embed [NAME]   encode chunks (or long windows) for every vector retriever, or only NAME
  rbench.py CONFIG search         run every retriever on every question
  rbench.py CONFIG pool [-k 3]    list unjudged documents in any retriever's top k, for relevance judging
  rbench.py CONFIG eval           metrics, per-category tables and bootstrap CIs -> results.json
  rbench.py CONFIG all            chunk, index-fts, embed, search, eval

Relative paths in the config resolve against the config file's directory.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import re
import sqlite3
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path

import numpy as np

try:
    import resource
except ImportError:          # Windows
    resource = None


def rss_mib() -> float:
    if resource is None:
        return 0.0
    r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return r / 2**20 if sys.platform == "darwin" else r / 1024


# ------------------------------------------------------------------ configuration


class Config:
    def __init__(self, path: str):
        self.path = Path(path).resolve()
        self.raw = json.loads(self.path.read_text())
        base = self.path.parent
        r = self.raw
        rel = lambda p: (base / p).resolve() if p else None
        self.name = r.get("name", self.path.stem)
        corpus = r["corpus"]
        self.docs = rel(corpus.get("docs"))
        self.prechunked = rel(corpus.get("chunks"))
        self.questions = rel(r["questions"])
        self.judgments = rel(r.get("judgments"))
        self.work = rel(r.get("work_dir", f"work/{self.name}"))
        self.results = rel(r.get("results_dir", f"results/{self.name}"))
        self.chunking = {"max_chars": 1200, "overlap_chars": 0, "header": True, **r.get("chunking", {})}
        self.models = r.get("models", {})
        self.windows = r.get("windows", {})
        self.retrievers = r["retrievers"]
        self.top_n = int(r.get("top_n", 100))
        ev = r.get("eval", {})
        self.k = int(ev.get("k", 10))
        self.bootstrap = int(ev.get("bootstrap", 10000))
        self.references = ev.get("references", [])
        self.pool_depth = int(ev.get("pool_depth", 3))
        self.device = r.get("device", "auto")
        self.vram_fraction = r.get("vram_fraction")
        names = [x["name"] for x in self.retrievers]
        if len(set(names)) != len(names):
            raise SystemExit("retriever names must be unique")
        for x in self.retrievers:
            if x["type"] == "vector" and x["model"] not in self.models:
                raise SystemExit(f"retriever {x['name']}: unknown model {x['model']}")
            if x.get("window") and x["window"] not in self.windows:
                raise SystemExit(f"retriever {x['name']}: unknown window {x['window']}")
            if x["type"] == "hybrid":
                for m in x["members"]:
                    if m not in names:
                        raise SystemExit(f"hybrid {x['name']}: unknown member {m}")

    @property
    def chunk_db(self) -> Path:
        return self.work / "chunks.sqlite"

    @property
    def runs(self) -> Path:
        return self.work / "runs"

    def retriever(self, name):
        return next(x for x in self.retrievers if x["name"] == name)

    def index_key(self, ret) -> str:
        """Vector retrievers that share a model, window and max_seq share one index (dims are truncated at search)."""
        m = self.models[ret["model"]]
        seq = ret.get("max_seq", m.get("max_seq", 512))
        return f"{ret['model']}__{ret.get('window') or 'chunk'}__{seq}"


# ------------------------------------------------------------------ chunking


def split_text(text: str, max_chars: int, overlap: int) -> list[str]:
    """Pack paragraphs (then sentences, then hard cuts) into pieces of at most max_chars."""
    text = text.strip()
    if len(text) <= max_chars:
        return [text] if text else []
    units = []
    for para in re.split(r"\n\s*\n", text):
        para = para.strip()
        if not para:
            continue
        if len(para) <= max_chars:
            units.append(para)
            continue
        for sent in re.split(r"(?<=[.!?])\s+", para):
            while len(sent) > max_chars:
                units.append(sent[:max_chars])
                sent = sent[max_chars:]
            if sent:
                units.append(sent)
    pieces, cur = [], ""
    for u in units:
        if cur and len(cur) + 2 + len(u) > max_chars:
            pieces.append(cur)
            cur = (cur[-overlap:] + "\n\n" if overlap else "") + u
            if len(cur) > max_chars:
                cur = u
        else:
            cur = f"{cur}\n\n{u}" if cur else u
    if cur:
        pieces.append(cur)
    return pieces


def doc_header(d: dict) -> str:
    parts = [d.get("source"), d.get("title"), d.get("timestamp")]
    return " | ".join(str(p) for p in parts if p)


def make_chunks(cfg: Config) -> list[dict]:
    if cfg.prechunked:
        chunks = [json.loads(l) for l in open(cfg.prechunked) if l.strip()]
        for c in chunks:
            c.setdefault("header", "")
            c.setdefault("doc_id", c["chunk_id"].split("#", 1)[0])
        return chunks
    ch = cfg.chunking
    out = []
    for l in open(cfg.docs):
        if not l.strip():
            continue
        d = json.loads(l)
        header = doc_header(d) if ch["header"] else ""
        max_chars = ch.get("max_chars_by_source", {}).get(d.get("source"), ch["max_chars"])
        for i, body in enumerate(split_text(d["text"], max_chars, ch["overlap_chars"])):
            out.append({"chunk_id": f"{d['doc_id']}#{i}", "doc_id": d["doc_id"], "header": header, "body": body,
                        "source": d.get("source", ""), "timestamp": d.get("timestamp", "")})
    return out


def text_of(c) -> str:
    return (c["header"] + "\n" + c["body"]) if c["header"] else c["body"]


def cmd_chunk(cfg, a):
    cfg.work.mkdir(parents=True, exist_ok=True)
    chunks = make_chunks(cfg)
    db = cfg.chunk_db
    db.unlink(missing_ok=True)
    c = sqlite3.connect(db)
    c.execute("""CREATE TABLE chunks (rowid INTEGER PRIMARY KEY, chunk_id TEXT UNIQUE, doc_id TEXT, source TEXT,
                 header TEXT, body TEXT, timestamp TEXT)""")
    c.executemany("INSERT INTO chunks VALUES (?,?,?,?,?,?,?)",
                  [(i + 1, x["chunk_id"], x["doc_id"], x.get("source", ""), x["header"], x["body"], x.get("timestamp", ""))
                   for i, x in enumerate(chunks)])
    c.commit()
    c.close()
    lens = [len(x["body"]) for x in chunks]
    out = {"documents": len({x["doc_id"] for x in chunks}), "chunks": len(chunks),
           "chars_mean": round(statistics.mean(lens)) if lens else 0, "chars_max": max(lens, default=0),
           "chunking": None if cfg.prechunked else cfg.chunking}
    (cfg.work / "chunks.json").write_text(json.dumps(out, indent=2))
    print(json.dumps(out))


def load_chunks(cfg):
    c = sqlite3.connect(f"file:{cfg.chunk_db}?mode=ro", uri=True)
    rows = c.execute("SELECT rowid, chunk_id, doc_id, header, body FROM chunks ORDER BY rowid").fetchall()
    return [{"rowid": r[0], "chunk_id": r[1], "doc_id": r[2], "header": r[3], "body": r[4]} for r in rows]


# ------------------------------------------------------------------ FTS5


def fts_terms(q: str) -> list[str]:
    return ['"' + t.replace('"', '""') + '"' for t in re.findall(r"\w+", q, flags=re.UNICODE)]


def fts_match(q: str, mode: str) -> str:
    """'and': every word quoted, implicit AND (a common production default). 'or': any word, ranked by bm25."""
    terms = fts_terms(q)
    return (" OR " if mode == "or" else " ").join(terms)


def cmd_index_fts(cfg, a):
    chunks = load_chunks(cfg)
    c = sqlite3.connect(cfg.chunk_db)
    c.execute("DROP TABLE IF EXISTS chunks_fts")
    c.execute("VACUUM")
    base = cfg.chunk_db.stat().st_size
    tok = cfg.raw.get("fts5", {}).get("tokenize", "unicode61")
    t = time.perf_counter()
    c.execute(f"CREATE VIRTUAL TABLE chunks_fts USING fts5(text, content='', contentless_delete=1, tokenize='{tok}')")
    c.executemany("INSERT INTO chunks_fts (rowid, text) VALUES (?, ?)", [(x["rowid"], text_of(x)) for x in chunks])
    c.commit()
    build_s = time.perf_counter() - t
    c.execute("VACUUM")
    c.close()
    size = cfg.chunk_db.stat().st_size
    out = {"chunks": len(chunks), "tokenize": tok, "fts_build_seconds": round(build_s, 3),
           "chunks_per_second": round(len(chunks) / max(build_s, 1e-9), 1),
           "db_bytes_without_fts": base, "fts_index_bytes": size - base, "peak_rss_mib": round(rss_mib()),
           "sqlite_version": sqlite3.sqlite_version}
    (cfg.work / "fts_index.json").write_text(json.dumps(out, indent=2))
    print(json.dumps(out))


# ------------------------------------------------------------------ embedding backends


class HashingEncoder:
    """Deterministic bag-of-words feature hashing. No downloads, CPU only: for tests and smoke runs, not a
    serious baseline."""

    def __init__(self, dims=256, **_):
        self.dims = int(dims)
        self.max_seq_length = None

    def encode(self, texts, prompt=None, batch_size=None):
        V = np.zeros((len(texts), self.dims), dtype=np.float32)
        for i, t in enumerate(texts):
            for w in re.findall(r"\w+", t.lower()):
                h = int.from_bytes(hashlib.blake2b(w.encode(), digest_size=8).digest(), "little")
                V[i, h % self.dims] += 1.0 if (h >> 63) & 1 else -1.0
        n = np.linalg.norm(V, axis=1, keepdims=True)
        return V / np.where(n == 0, 1, n)

    def count_tokens(self, text):
        return len(re.findall(r"\w+", text))


class STEncoder:
    """sentence-transformers model. Records VRAM when on CUDA."""

    def __init__(self, repo, max_seq=512, dtype="float16", device="auto", tokenizer_kwargs=None,
                 model_kwargs=None, revision=None, trust_remote_code=False, vram_fraction=None, **_):
        import torch
        from sentence_transformers import SentenceTransformer
        self.torch = torch
        if device == "auto":
            device = "cuda" if torch.cuda.is_available() else "cpu"
        self.device = device
        if device.startswith("cuda") and vram_fraction:
            torch.cuda.set_per_process_memory_fraction(float(vram_fraction))
        mk = dict(model_kwargs or {})
        if dtype and device != "cpu":
            mk["torch_dtype"] = getattr(torch, dtype)
        kw = dict(device=device, model_kwargs=mk, trust_remote_code=trust_remote_code)
        if revision:
            kw["revision"] = revision
        if tokenizer_kwargs:
            kw["tokenizer_kwargs"] = tokenizer_kwargs
        self.m = SentenceTransformer(repo, **kw)
        self.m.max_seq_length = int(max_seq)
        self.max_seq_length = int(max_seq)

    def sync(self):
        if self.device.startswith("cuda"):
            self.torch.cuda.synchronize()

    def encode(self, texts, prompt=None, batch_size=32):
        return self.m.encode(texts, prompt=prompt or None, batch_size=batch_size, normalize_embeddings=True,
                             convert_to_numpy=True, show_progress_bar=False).astype(np.float32)

    def count_tokens(self, text):
        return len(self.m.tokenizer(text, add_special_tokens=True)["input_ids"])

    def vram(self):
        if not self.device.startswith("cuda"):
            return None
        t = self.torch.cuda
        return {"allocated_mib": round(t.memory_allocated() / 2**20), "peak_mib": round(t.max_memory_allocated() / 2**20)}

    def reset_peak(self):
        if self.device.startswith("cuda"):
            self.torch.cuda.reset_peak_memory_stats()


def load_encoder(cfg, model_name, max_seq=None):
    m = dict(cfg.models[model_name])
    backend = m.pop("backend", "sentence-transformers")
    if max_seq:
        m["max_seq"] = max_seq
    if backend == "hashing":
        return HashingEncoder(**m)
    if backend == "sentence-transformers":
        m.setdefault("device", cfg.device)
        m.setdefault("vram_fraction", cfg.vram_fraction)
        return STEncoder(**m)
    raise SystemExit(f"unknown backend {backend}")


def long_windows(chunks, max_chars):
    """Concatenate consecutive chunks of one document into windows of up to max_chars."""
    wins, cur, ids, doc = [], "", [], None
    for c in chunks:
        if c["doc_id"] != doc or (ids and len(cur) + len(c["body"]) > max_chars):
            if ids:
                wins.append({"rowids": ids, "text": cur})
            cur, ids, doc = (c["header"] + "\n" if c["header"] else ""), [], c["doc_id"]
        cur += c["body"] + "\n"
        ids.append(c["rowid"])
    if ids:
        wins.append({"rowids": ids, "text": cur})
    return wins


def vec_db(cfg, key) -> Path:
    return cfg.work / f"vectors_{key}.sqlite"


def cmd_embed(cfg, a):
    chunks = load_chunks(cfg)
    done = set()
    for ret in cfg.retrievers:
        if ret["type"] != "vector" or (a.name and a.name not in (ret["name"], ret["model"])):
            continue
        key = cfg.index_key(ret)
        if key in done:
            continue
        done.add(key)
        mcfg = cfg.models[ret["model"]]
        max_seq = ret.get("max_seq", mcfg.get("max_seq", 512))
        if ret.get("window"):
            wins = long_windows(chunks, int(cfg.windows[ret["window"]]["max_chars"]))
            texts, groups = [w["text"] for w in wins], [w["rowids"] for w in wins]
        else:
            texts, groups = [text_of(c) for c in chunks], [[c["rowid"]] for c in chunks]
        doc_prompt = mcfg.get("document_prompt") or None
        t0 = time.perf_counter()
        enc = load_encoder(cfg, ret["model"], max_seq)
        load_s = time.perf_counter() - t0
        weights = enc.vram() if hasattr(enc, "vram") else None
        if hasattr(enc, "reset_peak"):
            enc.reset_peak()
        ntok = [enc.count_tokens(t) for t in texts]
        limit = enc.max_seq_length
        batch = int(ret.get("batch", mcfg.get("batch_window" if ret.get("window") else "batch", 1 if ret.get("window") else 32)))
        if hasattr(enc, "sync"):
            enc.sync()
        t = time.perf_counter()
        V = enc.encode(texts, prompt=doc_prompt, batch_size=batch)
        if hasattr(enc, "sync"):
            enc.sync()
        enc_s = time.perf_counter() - t
        db = vec_db(cfg, key)
        db.unlink(missing_ok=True)
        c = sqlite3.connect(db)
        c.execute("PRAGMA journal_mode=OFF")
        c.execute("CREATE TABLE vec (id INTEGER PRIMARY KEY, emb BLOB NOT NULL)")
        c.execute("CREATE TABLE members (id INTEGER, chunk_rowid INTEGER, PRIMARY KEY (id, chunk_rowid))")
        c.executemany("INSERT INTO vec VALUES (?, ?)", [(i + 1, V[i].tobytes()) for i in range(len(texts))])
        c.executemany("INSERT INTO members VALUES (?, ?)", [(i + 1, r) for i, g in enumerate(groups) for r in g])
        c.commit()
        c.execute("VACUUM")
        c.close()
        vr = enc.vram() if hasattr(enc, "vram") else None
        out = {"index": key, "model": ret["model"], "repo": mcfg.get("repo"), "backend": mcfg.get("backend", "sentence-transformers"),
               "window": ret.get("window"), "items": len(texts), "dims": int(V.shape[1]), "max_seq_length": limit,
               "batch_size": batch, "dtype": mcfg.get("dtype", "float16") if mcfg.get("backend") != "hashing" else "float32",
               "tokens_encoded": int(sum(min(n, limit) if limit else n for n in ntok)),
               "items_truncated": int(sum(1 for n in ntok if limit and n > limit)),
               "load_seconds": round(load_s, 2), "encode_seconds": round(enc_s, 2),
               "items_per_second": round(len(texts) / max(enc_s, 1e-9), 2),
               "tokens_per_second": round(sum(ntok) / max(enc_s, 1e-9)),
               "vector_db_bytes": db.stat().st_size, "float32_bytes": int(V.size * 4),
               "projected_float16_bytes": int(V.size * 2), "projected_int8_bytes": int(V.size),
               "weights_vram_mib": weights["allocated_mib"] if weights else None,
               "peak_vram_mib": vr["peak_mib"] if vr else None, "peak_rss_mib": round(rss_mib()),
               "versions": versions()}
        (cfg.work / f"embed_{key}.json").write_text(json.dumps(out, indent=2))
        print(json.dumps(out))
        del enc


def versions():
    v = {"python": sys.version.split()[0], "sqlite": sqlite3.sqlite_version, "numpy": np.__version__}
    for mod in ("torch", "transformers", "sentence_transformers"):
        try:
            v[mod] = __import__(mod).__version__
        except Exception:
            pass
    return v


# ------------------------------------------------------------------ search


def load_vectors(path):
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    rows = c.execute("SELECT id, emb FROM vec ORDER BY id").fetchall()
    ids = np.array([r[0] for r in rows])
    M = np.frombuffer(b"".join(r[1] for r in rows), dtype=np.float32).reshape(len(rows), -1)
    members = defaultdict(list)
    for i, r in c.execute("SELECT id, chunk_rowid FROM members ORDER BY id, chunk_rowid"):
        members[i].append(r)
    return ids, M, members


def vec_search(M, ids, qv, dims, k):
    """Exact cosine search. dims below the stored width use the leading components, renormalized
    (Matryoshka truncation)."""
    if dims and dims < M.shape[1]:
        X = M[:, :dims]
        X = X / np.linalg.norm(X, axis=1, keepdims=True)
        q = qv[:dims] / np.linalg.norm(qv[:dims])
    else:
        X, q = M, qv
    s = X @ q
    k = min(k, len(s))
    top = np.argpartition(-s, k - 1)[:k]
    top = top[np.argsort(-s[top], kind="stable")]
    return [int(ids[i]) for i in top]


def rrf(lists, k=60, n=100, weights=None):
    score = defaultdict(float)
    for j, L in enumerate(lists):
        w = weights[j] if weights else 1.0
        for r, x in enumerate(L):
            score[x] += w / (k + r + 1)
    return [x for x, _ in sorted(score.items(), key=lambda t: (-t[1], t[0]))][:n]


def load_questions(cfg, pooled=True):
    """Questions with their authored relevance, plus post-hoc judgments when pooled is true.

    Judgments grade documents that some retriever ranked highly but the question author had not judged
    (0 not relevant, 1 supporting, 2 answers). They never lower an authored grade, and they apply to every
    retriever alike."""
    qs = [json.loads(l) for l in open(cfg.questions) if l.strip()]
    for q in qs:
        q["relevant"] = {d: int(g) for d, g in q["relevant"].items()}
    if pooled and cfg.judgments and cfg.judgments.exists():
        by = {q["qid"]: q for q in qs}
        for l in open(cfg.judgments):
            if l.strip():
                j = json.loads(l)
                rel = by[j["qid"]]["relevant"]
                if int(j["grade"]) > rel.get(j["doc_id"], 0):
                    rel[j["doc_id"]] = int(j["grade"])
    return qs


def resolve_evidence(cfg, qs):
    """evidence_text (substrings) -> chunk ids, so ground truth survives a change of chunking."""
    need = [q for q in qs if q.get("evidence_text")]
    if not need:
        return
    c = sqlite3.connect(f"file:{cfg.chunk_db}?mode=ro", uri=True)
    for q in need:
        ev = set(q.get("evidence", []))
        for s in q["evidence_text"]:
            ev.update(r[0] for r in c.execute("SELECT chunk_id FROM chunks WHERE instr(header || char(10) || body, ?) > 0", (s,)))
        q["evidence"] = sorted(ev)


def cmd_search(cfg, a):
    qs = load_questions(cfg, pooled=False)
    cfg.runs.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(f"file:{cfg.chunk_db}?mode=ro", uri=True)
    rowmap = {r: cid for r, cid in db.execute("SELECT rowid, chunk_id FROM chunks")}
    runs = {}
    # keyword
    for ret in cfg.retrievers:
        if ret["type"] != "fts5":
            continue
        per = {}
        for q in qs:
            m = fts_match(q["query"], ret.get("query", "or"))
            t = time.perf_counter()
            r = [x[0] for x in db.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY rank LIMIT ?",
                                          (m, cfg.top_n))] if m else []
            per[q["qid"]] = {"ranked": r, "ms": (time.perf_counter() - t) * 1000}
        runs[ret["name"]] = per
    # vector: group retrievers by encoder so each model loads once
    peak_vram = None
    by_model = defaultdict(list)
    for ret in cfg.retrievers:
        if ret["type"] == "vector":
            if not vec_db(cfg, cfg.index_key(ret)).exists():
                print("skip", ret["name"], "(no index; run embed)")
                continue
            by_model[ret["model"]].append(ret)
    for model, rets in by_model.items():
        enc = load_encoder(cfg, model)
        mcfg = cfg.models[model]
        enc.encode(["warm up"], prompt=mcfg.get("query_prompt"))
        cache = {}
        for ret in rets:
            key = cfg.index_key(ret)
            if key not in cache:
                cache.clear()
                cache[key] = load_vectors(vec_db(cfg, key))
            ids, M, members = cache[key]
            prompt = ret.get("query_prompt", mcfg.get("query_prompt"))
            per = {}
            for q in qs:
                if hasattr(enc, "sync"):
                    enc.sync()
                t = time.perf_counter()
                qv = enc.encode([q["query"]], prompt=prompt, batch_size=1)[0]
                if hasattr(enc, "sync"):
                    enc.sync()
                t_enc = time.perf_counter() - t
                t = time.perf_counter()
                hits = vec_search(M, ids, qv, ret.get("dims"), cfg.top_n)
                t_s = time.perf_counter() - t
                rec = {"ms": (t_enc + t_s) * 1000, "encode_ms": t_enc * 1000, "search_ms": t_s * 1000}
                if ret.get("window"):
                    rec["window_ranked"] = [members[w] for w in hits]
                    rec["ranked"] = [r for w in hits for r in members[w]]
                else:
                    rec["ranked"] = [members[w][0] for w in hits]
                per[q["qid"]] = rec
            runs[ret["name"]] = per
        if hasattr(enc, "vram") and enc.vram():
            peak_vram = max(peak_vram or 0, enc.vram()["peak_mib"])
        del enc, cache
    # hybrids: reciprocal rank fusion of member rankings; latency is the sum of the members plus fusion
    for ret in cfg.retrievers:
        if ret["type"] != "hybrid":
            continue
        if any(m not in runs for m in ret["members"]):
            print("skip", ret["name"], "(a member did not run)")
            continue
        per = {}
        for q in qs:
            legs = [runs[m][q["qid"]] for m in ret["members"]]
            t = time.perf_counter()
            fused = rrf([l["ranked"] for l in legs], k=int(ret.get("rrf_k", 60)), n=cfg.top_n, weights=ret.get("weights"))
            per[q["qid"]] = {"ranked": fused, "ms": sum(l["ms"] for l in legs) + (time.perf_counter() - t) * 1000}
        runs[ret["name"]] = per
    for name, per in runs.items():
        with open(cfg.runs / f"{name}.jsonl", "w") as f:
            for qid, r in per.items():
                rec = {"qid": qid, **r, "ranked": [rowmap[x] for x in r["ranked"]]}
                if "window_ranked" in r:
                    rec["window_ranked"] = [[rowmap[x] for x in w] for w in r["window_ranked"]]
                f.write(json.dumps(rec) + "\n")
    (cfg.runs / "search_meta.json").write_text(json.dumps({"peak_rss_mib": round(rss_mib()), "peak_vram_mib": peak_vram}))
    print("ran:", ", ".join(sorted(runs)))


# ------------------------------------------------------------------ pooling


def doc_of(chunk_id: str) -> str:
    return chunk_id.split("#", 1)[0]


def ranked_docs(chunks):
    seen, out = set(), []
    for c in chunks:
        d = doc_of(c)
        if d not in seen:
            seen.add(d)
            out.append(d)
    return out


def cmd_pool(cfg, a):
    """Write every (question, document) pair that some retriever ranks in its top k and that has no grade yet."""
    k = a.k or cfg.pool_depth
    qs = {q["qid"]: q for q in load_questions(cfg, pooled=False)}
    judged = set()
    if cfg.judgments and cfg.judgments.exists():
        judged = {(j["qid"], j["doc_id"]) for j in map(json.loads, filter(str.strip, open(cfg.judgments)))}
    pool = defaultdict(dict)
    for f in sorted(cfg.runs.glob("*.jsonl")):
        for r in map(json.loads, open(f)):
            for rank, d in enumerate(ranked_docs(r["ranked"])[:k], 1):
                if d in qs[r["qid"]]["relevant"] or (r["qid"], d) in judged:
                    continue
                cur = pool[r["qid"]].get(d, {"best_rank": 99, "retrievers": []})
                cur["best_rank"] = min(cur["best_rank"], rank)
                cur["retrievers"].append(f.stem)
                pool[r["qid"]][d] = cur
    out = cfg.work / "pool.jsonl"
    n = 0
    with open(out, "w") as fh:
        for qid in sorted(pool):
            for d, v in sorted(pool[qid].items(), key=lambda t: (t[1]["best_rank"], t[0])):
                fh.write(json.dumps({"qid": qid, "doc_id": d, **v}) + "\n")
                n += 1
    print(f"{n} unjudged (question, document) pairs in some top {k} -> {out}")


# ------------------------------------------------------------------ evaluation


def per_query_metrics(q, ranked_chunks, window_ranked=None, k=10):
    """Document-level ranking metrics plus chunk-level evidence hits.

    A retriever returns chunks; documents are ranked by their first chunk. For a long-window retriever the
    retrieved unit is a window of consecutive chunks, so evidence@k asks whether an evidence chunk lies inside
    one of the top k windows."""
    rel = q["relevant"]
    docs = ranked_docs(ranked_chunks)
    units = window_ranked if window_ranked is not None else [[c] for c in ranked_chunks]
    ev = set(q.get("evidence", []))
    dcg = sum((2 ** rel.get(d, 0) - 1) / math.log2(i + 2) for i, d in enumerate(docs[:k]))
    ideal = sorted(rel.values(), reverse=True)
    idcg = sum((2 ** g - 1) / math.log2(i + 2) for i, g in enumerate(ideal[:k]))
    primary = {d for d, g in rel.items() if g >= 2} or {d for d, g in rel.items() if g > 0}
    relevant = {d for d, g in rel.items() if g > 0}
    first = next((i for i, d in enumerate(docs[:k]) if d in relevant), None)
    def ev_at(n):
        return float(bool(ev) and any(c in ev for u in units[:n] for c in u))
    out = {
        f"ndcg@{k}": dcg / idcg if idcg else 0.0,
        f"mrr@{k}": 1.0 / (first + 1) if first is not None else 0.0,
        "hit@1": float(bool(docs) and docs[0] in primary),
        "hit@5": float(any(d in primary for d in docs[:5])),
        "recall@5": len(set(docs[:5]) & relevant) / len(relevant) if relevant else 0.0,
        f"recall@{k}": len(set(docs[:k]) & relevant) / len(relevant) if relevant else 0.0,
        f"recall@{2 * k}": len(set(docs[:2 * k]) & relevant) / len(relevant) if relevant else 0.0,
        "evidence@5": ev_at(5),
        f"evidence@{k}": ev_at(k),
        "no_results": float(not ranked_chunks),
    }
    if q.get("current") and q.get("superseded"):
        pos = {d: i for i, d in enumerate(docs)}
        cur = min((pos[d] for d in q["current"] if d in pos), default=None)
        sup = min((pos[d] for d in q["superseded"] if d in pos), default=None)
        out["current_first"] = float(cur is not None and (sup is None or cur < sup))
    return out


def bootstrap_diff(a, b, n=10000, seed=7):
    rng = random.Random(seed)
    d = [x - y for x, y in zip(a, b)]
    means = sorted(sum(d[rng.randrange(len(d))] for _ in d) / len(d) for _ in range(n))
    return sum(d) / len(d), means[int(0.025 * n)], means[min(int(0.975 * n), n - 1)]


def cmd_eval(cfg, a):
    k = cfg.k
    qs = {q["qid"]: q for q in load_questions(cfg)}
    authored = {q["qid"]: q for q in load_questions(cfg, pooled=False)}
    resolve_evidence(cfg, list(qs.values()))
    resolve_evidence(cfg, list(authored.values()))
    cfg.results.mkdir(parents=True, exist_ok=True)
    order = [r["name"] for r in cfg.retrievers if (cfg.runs / f"{r['name']}.jsonl").exists()]
    per, per_auth, lat = {}, {}, {}
    for name in order:
        per[name], per_auth[name], ms = {}, {}, []
        for r in map(json.loads, open(cfg.runs / f"{name}.jsonl")):
            if r["qid"] not in qs:
                continue
            per[name][r["qid"]] = per_query_metrics(qs[r["qid"]], r["ranked"], r.get("window_ranked"), k)
            per_auth[name][r["qid"]] = per_query_metrics(authored[r["qid"]], r["ranked"], r.get("window_ranked"), k)
            ms.append(r["ms"])
        missing = set(qs) - set(per[name])
        if missing:
            raise SystemExit(f"{name}: no run for {len(missing)} questions; rerun search")
        ms.sort()
        lat[name] = {"p50_ms": round(statistics.median(ms), 2), "p95_ms": round(ms[int(0.95 * (len(ms) - 1))], 2)}
    cats = sorted({q.get("category", "all") for q in qs.values()})
    keys = list(next(iter(per.values()))[next(iter(qs))].keys()) if per else []
    keys = [x for x in keys if x != "current_first"]
    main_key = f"ndcg@{k}"
    summary = {}
    for name, pq in per.items():
        s = {x: round(statistics.mean(m[x] for m in pq.values()), 4) for x in keys}
        cf = [m["current_first"] for m in pq.values() if "current_first" in m]
        s["current_first"] = round(statistics.mean(cf), 4) if cf else None
        s["by_category"] = {c: {x: round(statistics.mean(pq[q][x] for q in pq if qs[q].get("category", "all") == c), 4)
                                for x in (main_key, f"recall@{k}", "hit@5", f"evidence@{k}")} for c in cats}
        s["latency"] = lat[name]
        s["queries"] = len(pq)
        summary[name] = s
    diffs = {}
    for ref in cfg.references:
        if ref not in per:
            continue
        for name in order:
            if name == ref:
                continue
            common = sorted(set(per[name]) & set(per[ref]))
            mean, lo, hi = bootstrap_diff([per[name][q][main_key] for q in common], [per[ref][q][main_key] for q in common],
                                          n=cfg.bootstrap)
            diffs[f"{name} - {ref}"] = {"mean": round(mean, 4), "ci95": [round(lo, 4), round(hi, 4)]}
    n_judg = sum(1 for l in open(cfg.judgments) if l.strip()) if cfg.judgments and cfg.judgments.exists() else 0
    out = {"name": cfg.name, "k": k, "questions": len(qs),
           "categories": {c: sum(1 for q in qs.values() if q.get("category", "all") == c) for c in cats},
           "judgments": n_judg, "retrievers": {r["name"]: r for r in cfg.retrievers if r["name"] in per},
           "models": cfg.models,
           "windows": cfg.windows, "chunking": json.loads((cfg.work / "chunks.json").read_text()) if (cfg.work / "chunks.json").exists() else None,
           "summary": summary, f"{main_key}_differences": diffs,
           "summary_authored_relevance_only": {n: {x: round(statistics.mean(m[x] for m in pq.values()), 4)
                                                   for x in (main_key, f"recall@{k}", "hit@5")} for n, pq in per_auth.items()}}
    idx = {}
    if (cfg.work / "fts_index.json").exists():
        idx["fts5"] = json.loads((cfg.work / "fts_index.json").read_text())
    for p in sorted(cfg.work.glob("embed_*.json")):
        idx[p.stem[6:]] = json.loads(p.read_text())
    out["indexing"] = idx
    if (cfg.runs / "search_meta.json").exists():
        out["search_process"] = json.loads((cfg.runs / "search_meta.json").read_text())
    (cfg.results / "results.json").write_text(json.dumps(out, indent=2) + "\n")
    with open(cfg.results / "per_query.jsonl", "w") as f:
        for name in order:
            for qid, m in per[name].items():
                f.write(json.dumps({"retriever": name, "qid": qid, "category": qs[qid].get("category", "all"),
                                    **{x: round(v, 4) for x, v in m.items()}}) + "\n")
    w = max(map(len, order), default=10)
    print(f"{'retriever':<{w}}  {main_key:>8}  {'hit@5':>6}  {'recall@' + str(k):>9}  {'p50 ms':>7}")
    for name in sorted(order, key=lambda n: -summary[n][main_key]):
        s = summary[name]
        print(f"{name:<{w}}  {s[main_key]:8.3f}  {s['hit@5']:6.3f}  {s[f'recall@{k}']:9.3f}  {s['latency']['p50_ms']:7.1f}")
    print("->", cfg.results / "results.json")


def cmd_all(cfg, a):
    for f in (cmd_chunk, cmd_index_fts, cmd_embed, cmd_search, cmd_eval):
        f(cfg, a)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("config")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("chunk")
    sub.add_parser("index-fts")
    e = sub.add_parser("embed")
    e.add_argument("name", nargs="?", help="a vector retriever or model name; default all")
    sub.add_parser("search")
    p = sub.add_parser("pool")
    p.add_argument("-k", type=int, default=None)
    sub.add_parser("eval")
    al = sub.add_parser("all")
    al.set_defaults(name=None)
    a = ap.parse_args(argv)
    cfg = Config(a.config)
    {"chunk": cmd_chunk, "index-fts": cmd_index_fts, "embed": cmd_embed, "search": cmd_search, "pool": cmd_pool,
     "eval": cmd_eval, "all": cmd_all}[a.cmd](cfg, a)


if __name__ == "__main__":
    sys.exit(main())
