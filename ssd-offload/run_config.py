"""Run one server configuration: start the server, wait for /health, run bench.py, stop it.

usage: run_config.py RESULTS_DIR LABEL PORT RUNS [ENV=VALUE ...] -- server command...

Writes RESULTS_DIR/LABEL.server.log, appends to RESULTS_DIR/runs.jsonl and loads.jsonl.
ENV=VALUE may set an empty value (e.g. GGML_VK_VISIBLE_DEVICES= to hide Vulkan GPUs).
Bind the server to 127.0.0.1: neither llama-server nor InferSSD requires an API key by default.
"""
import json, os, subprocess, sys, time, urllib.request as u

results, label, port, runs = sys.argv[1:5]
i = sys.argv.index("--")
env = dict(os.environ)
for kv in sys.argv[5:i]:
    k, v = kv.split("=", 1)
    env[k] = v
os.makedirs(results, exist_ok=True)
log = open(os.path.join(results, label + ".server.log"), "ab")
t0 = time.time()
srv = subprocess.Popen(sys.argv[i + 1:], stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env)
base = "http://127.0.0.1:" + port
try:
    while True:
        if srv.poll() is not None:
            sys.exit(f"server exited early with {srv.returncode}")
        try:
            if u.urlopen(base + "/health", timeout=5).status == 200:
                break
        except Exception:
            pass
        time.sleep(3)
    ready = round(time.time() - t0, 1)
    print("ready after", ready, "s", flush=True)
    with open(os.path.join(results, "loads.jsonl"), "a") as f:
        f.write(json.dumps({"label": label, "ready_s": ready}) + "\n")
    bench = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bench.py")
    rc = subprocess.call([sys.executable, "-I", "-u", bench, base, label, os.path.join(results, "runs.jsonl"), runs])
    print("bench exit", rc, "server alive", srv.poll() is None, flush=True)
finally:
    if srv.poll() is None:
        if os.name == "nt":
            subprocess.call(["taskkill", "/T", "/F", "/PID", str(srv.pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            srv.terminate()
            srv.wait(30)
