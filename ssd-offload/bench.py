"""Streaming benchmark for an OpenAI-compatible llama.cpp-style server.

Measures prefill and decode rate (from the server's llama.cpp `timings`), client-side
time to first token, and needle-in-a-haystack correctness. Prompts are deterministic,
so every server under test gets identical prompts; each run uses a different prompt,
so no prompt cache can be reused.

usage: bench.py BASE_URL LABEL OUT_JSONL [SHORT_RUNS[,LONG_RUNS]]
"""
import json, random, sys, time, urllib.request as u

BASE, LABEL, OUT = sys.argv[1], sys.argv[2], sys.argv[3]
_r = (sys.argv[4] if len(sys.argv) > 4 else "3").split(",")
RUNS = {"short": int(_r[0]), "4k": int(_r[-1])}
MAX_NEW = 256
WORDS = ("river lantern quiet harbor maple signal copper meadow orbit ledger canyon velvet "
         "pillar ember thistle compass marble willow beacon granite saffron tundra cobalt").split()


def post(path, body, timeout=7200):
    req = u.Request(BASE + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    return u.urlopen(req, timeout=timeout)


def ntok(text):
    try:
        return len(json.loads(post("/tokenize", {"content": text}).read())["tokens"])
    except Exception:
        return None


def filler(rng, n_sent):
    return " ".join(f"Record {i}: the " + " ".join(rng.choice(WORDS) for _ in range(12)) + "."
                    for i in range(n_sent))


def make_prompt(seed, n_sent):
    rng = random.Random(seed)
    code = rng.randint(1000, 9999)
    color = rng.choice(["blue", "green", "orange", "violet", "grey"])
    body = filler(rng, n_sent).split(" ")
    pos = len(body) * 2 // 5
    text = " ".join(body[:pos]) + f" Note: the access code for the {color} storage locker is {code}. " + " ".join(body[pos:])
    q = (f"Below is a log.\n\n{text}\n\nQuestion: what is the access code for the {color} storage locker? "
         "Answer with the four-digit code first, then continue by summarising the log in detail.")
    return q, str(code)


def run_one(prompt, code):
    body = {"model": "m", "messages": [{"role": "user", "content": prompt}], "max_tokens": MAX_NEW,
            "temperature": 0, "top_k": 1, "stream": True, "cache_prompt": False, "ignore_eos": True,
            "chat_template_kwargs": {"enable_thinking": False}, "stream_options": {"include_usage": True}}
    t0 = time.perf_counter()
    stamps, text, usage, timings = [], [], None, None
    with post("/v1/chat/completions", body) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            ev = json.loads(data)
            usage = ev.get("usage") or usage
            timings = ev.get("timings") or timings
            for ch in ev.get("choices") or []:
                d = ch.get("delta") or {}
                piece = d.get("content") or d.get("reasoning_content")
                if piece:
                    stamps.append(time.perf_counter())
                    text.append(piece)
    out = "".join(text)
    n = len(stamps)
    res = {"ttft_s": round(stamps[0] - t0, 3) if n else None, "wall_s": round(time.perf_counter() - t0, 3),
           "chunks": n, "usage": usage, "timings": timings, "correct": code in out[:80], "head": out[:120]}
    if n >= 2:
        res["decode_tps_client"] = round((n - 1) / (stamps[-1] - stamps[0]), 3)
    return res


def record(r):
    with open(OUT, "a") as f:
        f.write(json.dumps(r) + "\n")


def main():
    p, c = make_prompt(1, 8)  # warm-up, excluded from the summary
    w = run_one(p, c)
    w.update(label=LABEL, kind="warmup")
    record(w)
    print("warmup", w["ttft_s"], w.get("decode_tps_client"), flush=True)
    for tier, sent in (("short", 25), ("4k", 210)):
        for i in range(RUNS[tier]):
            p, c = make_prompt(1000 * sent + i, sent)
            r = run_one(p, c)
            r.update(label=LABEL, kind=tier, run=i, prompt_tokens_tok=ntok(p))
            record(r)
            print(tier, i, "ttft", r["ttft_s"], "decode", r.get("decode_tps_client"), "ok", r["correct"],
                  "ptok", (r.get("usage") or {}).get("prompt_tokens"), flush=True)


if __name__ == "__main__":
    main()
