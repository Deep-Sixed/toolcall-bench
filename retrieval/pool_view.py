#!/usr/bin/env python3
"""Print pooled (question, document) pairs for relevance judging.

  pool_view.py CONFIG [--from Q] [--to Q] [--width 300]

Reads work_dir/pool.jsonl (written by `rbench.py CONFIG pool`). For each question it shows the query, the
authored answer passage, and for every unjudged candidate the window of its best chunk that overlaps the
question most. Record grades in the config's judgments file, one JSON object per line:

  {"qid": "S001", "doc_id": "doc-config", "grade": 2, "note": "states the default port"}

Grades: 0 not relevant, 1 supporting, 2 answers the question. Judge without looking at which retriever
found the document; the output does not show it.
"""
import argparse
import json
import re
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rbench import Config, load_questions, resolve_evidence  # noqa: E402

STOP = set("the a an of to in on for and or is are was were be by with what which who how why when does did do it its "
           "that this from as at into than then there their they them should would could can about after before".split())


def words(t):
    return [w for w in re.findall(r"[a-z0-9_]+", t.lower()) if w not in STOP and len(w) > 2]


def best_window(text, qwords, width):
    text = re.sub(r"\s+", " ", text)
    if len(text) <= width:
        return text
    qs = set(qwords)
    best, best_i = -1, 0
    for i in range(0, len(text) - width + 1, 40):
        s = len(qs & set(words(text[i:i + width])))
        if s > best:
            best, best_i = s, i
    return ("…" if best_i else "") + text[best_i:best_i + width] + "…"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("config")
    ap.add_argument("--from", dest="lo", default="")
    ap.add_argument("--to", dest="hi", default="￿")
    ap.add_argument("--width", type=int, default=300)
    a = ap.parse_args()
    cfg = Config(a.config)
    qs = {q["qid"]: q for q in load_questions(cfg, pooled=False)}
    resolve_evidence(cfg, list(qs.values()))
    db = sqlite3.connect(f"file:{cfg.chunk_db}?mode=ro", uri=True)
    pool = defaultdict(list)
    for p in map(json.loads, open(cfg.work / "pool.jsonl")):
        if a.lo <= p["qid"] <= a.hi:
            pool[p["qid"]].append(p)
    n = 0
    for qid in sorted(pool):
        q = qs[qid]
        qw = words(q["query"])
        print(f"\n### {qid} [{q.get('category', '')}] {q['query']}")
        for cid in q.get("evidence", [])[:1]:
            (body,) = db.execute("SELECT body FROM chunks WHERE chunk_id=?", (cid,)).fetchone()
            print(f"  ANSWER {cid}: {best_window(body, qw, a.width)}")
        for p in pool[qid]:
            rows = db.execute("SELECT header, body FROM chunks WHERE doc_id=? ORDER BY rowid", (p["doc_id"],)).fetchall()
            h, b = max(rows, key=lambda r: len(set(qw) & set(words(r[1]))))
            print(f"  ? {p['doc_id']} {h[:90]}\n      {best_window(b, qw, a.width)}")
            n += 1
    print(f"\n{n} pairs")


if __name__ == "__main__":
    main()
