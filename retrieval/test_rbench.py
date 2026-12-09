"""Tests for the retrieval harness. CPU only, no downloads: run with `python -m pytest retrieval`."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import rbench  # noqa: E402


def test_split_text_respects_limit_and_keeps_text():
    text = "\n\n".join(f"Paragraph {i}. " + "word " * (20 + i * 7) for i in range(12))
    pieces = rbench.split_text(text, 300, 0)
    assert all(len(p) <= 300 for p in pieces)
    assert "".join(pieces).replace("\n", "").replace(" ", "") == text.replace("\n", "").replace(" ", "")


def test_fts_match_quotes_terms():
    assert rbench.fts_match('say "hi" now', "and") == '"say" "hi" "now"'
    assert rbench.fts_match("a b", "or") == '"a" OR "b"'
    assert rbench.fts_match("?!", "or") == ""


def test_rrf_prefers_items_ranked_high_in_both():
    assert rbench.rrf([[1, 2, 3], [3, 1, 4]], k=60, n=4)[0] == 1
    assert set(rbench.rrf([[1], [2]], n=10)) == {1, 2}


def test_metrics_on_known_ranking():
    q = {"relevant": {"a": 2, "b": 1}, "evidence": ["a#0"]}
    m = rbench.per_query_metrics(q, ["x#0", "a#0", "a#1", "b#0"], k=10)
    assert m["hit@1"] == 0 and m["hit@5"] == 1
    assert m["mrr@10"] == 0.5
    assert m["recall@10"] == 1
    assert m["evidence@5"] == 1
    ideal = 3 + 1 / 1.584962500721156
    got = 3 / 1.584962500721156 + 1 / 2  # a at rank 2, b at rank 3
    assert m["ndcg@10"] == pytest.approx(got / ideal)


def test_current_first():
    q = {"relevant": {"new": 2, "old": 1}, "current": ["new"], "superseded": ["old"]}
    assert rbench.per_query_metrics(q, ["old#0", "new#0"])["current_first"] == 0
    assert rbench.per_query_metrics(q, ["new#0", "old#0"])["current_first"] == 1


def test_matryoshka_truncation_renormalizes():
    import numpy as np
    M = np.array([[1, 0, 0, 0], [0.6, 0.0, 0.8, 0.0], [0, 1, 0, 0]], dtype=np.float32)
    ids = np.array([1, 2, 3])
    q = np.array([1, 0, 0, 0], dtype=np.float32)
    assert rbench.vec_search(M, ids, q, 2, 3)[:2] == [1, 2]


def test_long_windows_never_cross_documents():
    chunks = [{"rowid": i + 1, "doc_id": d, "header": "", "body": "x" * 50} for i, d in enumerate("aaabbc")]
    wins = rbench.long_windows(chunks, 120)
    assert [w["rowids"] for w in wins] == [[1, 2], [3], [4, 5], [6]]


def test_end_to_end_synthetic(tmp_path):
    subprocess.run([sys.executable, str(HERE / "make_synthetic.py"), str(tmp_path / "data")], check=True)
    cfg = json.loads((HERE / "configs/synthetic-cpu.json").read_text())
    cfg.update(corpus={"docs": "data/docs.jsonl"}, questions="data/questions.jsonl", judgments="data/judgments.jsonl",
               work_dir="work", results_dir="results", eval={**cfg["eval"], "bootstrap": 200})
    p = tmp_path / "cfg.json"
    p.write_text(json.dumps(cfg))
    rbench.main([str(p), "all"])
    r = json.loads((tmp_path / "results/results.json").read_text())
    assert set(r["summary"]) == {x["name"] for x in cfg["retrievers"]}
    assert r["questions"] == 24
    assert r["summary"]["fts5_or"]["ndcg@10"] > 0.5
    rbench.main([str(p), "pool", "-k", "3"])
    pool = [json.loads(l) for l in open(tmp_path / "work/pool.jsonl")]
    assert pool
    # a judgment raises the grade for every retriever alike and never lowers an authored grade
    j = pool[0]
    with open(tmp_path / "data/judgments.jsonl", "w") as f:
        f.write(json.dumps({"qid": j["qid"], "doc_id": j["doc_id"], "grade": 2}) + "\n")
        q0 = json.loads(open(tmp_path / "data/questions.jsonl").readline())
        d0 = next(iter(q0["relevant"]))
        f.write(json.dumps({"qid": q0["qid"], "doc_id": d0, "grade": 0}) + "\n")
    c = rbench.Config(str(p))
    qs = {q["qid"]: q for q in rbench.load_questions(c)}
    assert qs[j["qid"]]["relevant"][j["doc_id"]] == 2
    assert qs[q0["qid"]]["relevant"][d0] == q0["relevant"][d0]
    rbench.main([str(p), "eval"])
    sys.path.insert(0, str(HERE))
    import make_report
    text = make_report.report(tmp_path / "results")
    assert "fts5_or" in text and "| Retriever |" in text


def test_sparse_score_sums_shared_token_weights():
    q = {5: 0.5, 9: 0.2, 11: 1.0}
    d = {5: 0.4, 11: 0.3, 42: 2.0}
    assert rbench.sparse_score(q, d) == pytest.approx(0.5 * 0.4 + 1.0 * 0.3)
    assert rbench.sparse_score(q, {}) == 0


def test_colbert_score_is_mean_of_max_similarities():
    import numpy as np
    q = np.array([[1.0, 0.0], [0.0, 1.0]], dtype=np.float16)
    d = np.array([[1.0, 0.0], [0.6, 0.8]], dtype=np.float16)
    # token 1 best matches d[0] (1.0); token 2 best matches d[1] (0.8)
    assert rbench.colbert_score(q, d) == pytest.approx((1.0 + 0.8) / 2, abs=1e-3)


def test_sparse_search_matches_bruteforce():
    np = pytest.importorskip("numpy")
    sp = pytest.importorskip("scipy.sparse")
    rng = np.random.default_rng(3)
    dense = rng.random((30, 50)) * (rng.random((30, 50)) < 0.15)
    X = sp.csr_matrix(dense.astype(np.float32)).tocsc()
    ids = np.arange(101, 131)
    q = {3: 0.7, 17: 0.2, 40: 1.1, 999: 5.0}   # 999 is beyond the vocabulary and ignored
    got = rbench.sparse_search(X, ids, q, 5)
    scores = {int(ids[i]): sum(w * dense[i, t] for t, w in q.items() if t < 50) for i in range(30)}
    want = [i for i, s in sorted(scores.items(), key=lambda t: -t[1]) if s > 0][:5]
    assert got == want
    assert rbench.sparse_search(X, ids, {999: 1.0}, 5) == []
