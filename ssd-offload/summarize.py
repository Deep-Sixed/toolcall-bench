"""Summarize runs.jsonl from bench.py into a Markdown table (warm-up runs excluded).

usage: summarize.py RUNS_JSONL
"""
import json, statistics as st, sys

groups = {}
for line in open(sys.argv[1]):
    r = json.loads(line)
    if r["kind"] != "warmup":
        groups.setdefault((r["label"], r["kind"]), []).append(r)


def med(xs):
    return f"{st.median(xs):.2f} ({min(xs):.2f}–{max(xs):.2f})" if xs else "n/a"


print("| Config | Prompt | Runs | Prompt tokens | Prefill tok/s, median (range) | Decode tok/s, median (range) | Time to first token, median | Needle |")
print("|---|---|---:|---:|---|---|---:|---|")
for (label, kind), rs in groups.items():
    t = [r["timings"] for r in rs if r.get("timings")]
    pt = [r["usage"]["prompt_tokens"] for r in rs if r.get("usage")]
    tt = [r["ttft_s"] for r in rs if r.get("ttft_s")]
    ok = sum(r["correct"] for r in rs)
    print(f"| {label} | {kind} | {len(rs)} | {int(st.median(pt)) if pt else 'n/a'} | "
          f"{med([x['prompt_per_second'] for x in t])} | {med([x['predicted_per_second'] for x in t])} | "
          f"{st.median(tt):.0f} s | {ok}/{len(rs)} |")
