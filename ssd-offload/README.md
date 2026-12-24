# SSD-offload bench

Compares inference servers that speak llama.cpp's OpenAI-compatible API, such as `llama-server` and SSD-streaming forks like [InferSSD](https://github.com/wici-ai/inferssd), on the same model, prompts and settings. It measures:

- **Prefill and decode rate** from the server's llama.cpp `timings` block
- **Time to first token**, measured by the client (includes the whole prefill)
- **Correctness:** each prompt hides a different four-digit code in a filler log and asks for it first

Two prompt tiers are used: about 620 tokens and about 4,900 tokens (Qwen3.6 tokenizer). The prompts are deterministic, so every server gets identical prompts, and each run uses a different one so no prompt cache can help. Requests use greedy decoding, `enable_thinking: false`, 256 output tokens and `ignore_eos`. A warm-up request per configuration is recorded but left out of the summary.

## Run

Needs Python 3.9+ and nothing else. Start one configuration at a time so they don't compete for RAM, disk or cores:

```sh
python ssd-offload/run_config.py results llamacpp_cpu 8091 3,2 -- \
  llama-server -m model.gguf --host 127.0.0.1 --port 8091 -c 8192 -t 4 -tb 7 -b 8192 -ub 8192 -np 1

python ssd-offload/run_config.py results inferssd_cpu 8090 3,2 GGML_VK_VISIBLE_DEVICES= -- \
  inferssd serve -m model.gguf --host 127.0.0.1 --port 8090 --context 8192 --prompt-cache-mib 1 --draft-model off

python ssd-offload/summarize.py results/runs.jsonl
```

`run_config.py RESULTS_DIR LABEL PORT RUNS [ENV=VALUE ...] -- server command` starts the server and waits for `/health`. It then runs `bench.py` and stops the server. `RUNS` is `SHORT,LONG`, the number of timed runs per tier. `ENV=VALUE` pairs are set for the server only. An empty value is allowed: `GGML_VK_VISIBLE_DEVICES=` hides Vulkan GPUs from ggml-based servers to force CPU-only runs. To cap InferSSD's memory, add `--set host.budget_mib=N`.

Neither server requires an API key by default, so keep them on `127.0.0.1`.

## Results

- [InferSSD vs llama.cpp, 4-core laptop CPU + NVMe, 2026-12-09](../published-results/2026-12-09-inferssd-vs-llamacpp-cpu-nvme/comparison.md): Qwen3.6-35B-A3B UD-Q4_K_XL. On this CPU, llama.cpp was about 5× faster at prefill and 2× faster at decode. InferSSD's 8 GB streaming mode ran as fast as its all-in-RAM mode, and its default GPU mode crashed on a 4K prompt.
