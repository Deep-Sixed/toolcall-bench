# InferSSD vs llama.cpp on a 4-core laptop CPU with NVMe (2026-12-09)

Does [InferSSD](https://github.com/wici-ai/inferssd)'s SSD expert streaming beat plain llama.cpp for a mixture-of-experts model on an older laptop? This compares InferSSD's prebuilt Windows package against the official llama.cpp CPU build. Both run the same GGUF, use the same thread counts, context and batch size, and get identical prompts.

**Short answer:** no, not on this machine. Plain llama.cpp on the CPU prefilled about 4.5–5.8× faster and decoded about 2× faster than InferSSD's CPU path. It was even faster than InferSSD with the GPU helping. InferSSD's streaming did work: with an 8 GB cap and two-thirds of the experts read from the NVMe, it ran no slower than with every expert in RAM. Its CPU compute path was the bottleneck, not the disk. InferSSD's default GPU configuration crashed on the first 4K-token prompt.

A follow-up run (E) put llama.cpp in the situation InferSSD is designed for: the same laptop, but inside WSL2, where Linux sees only 15.5 GB of RAM for the 22 GB model. llama.cpp then had to page the model from disk. Its prefill stayed close (13–18 tok/s), but decode fell to 0.17–0.75 tok/s, well below InferSSD's streaming at 2.3–3.1 tok/s. So InferSSD's approach does pay off once the model no longer fits in memory, with the caveats under finding 4.

## Setup

| | |
|---|---|
| CPU | Intel Core i7-6820HQ, 4 cores / 8 threads, AVX2 + FMA, no AVX-512 |
| RAM | 32 GB DDR4 (about 22 GB free at the start) |
| GPU | NVIDIA Quadro M3000M, 4 GB (Maxwell), used only in configuration A |
| Model drive | Samsung 512 GB NVMe (MZVKV512); InferSSD's probe measured 1.40 GB/s with 1 MiB reads at queue depth 2 |
| OS | Windows 11 |
| Model | [unsloth/Qwen3.6-35B-A3B-GGUF](https://huggingface.co/unsloth/Qwen3.6-35B-A3B-GGUF) `Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf`, revision `a483e9e6`, 22,360,456,160 bytes, SHA-256 `707a55a8a4397ecde44de0c499d3e68c1ad1d240d1da65826b4949d1043f4450` (this is the file InferSSD lists as tested for this model) |
| InferSSD | release `261208.564` (commit `5980ec03`), `windows-x64-vulkan` package, SHA-256 `e3e191be1369df52484d9fcacb6dbf97989320c5a30b0d59cea090b85881e844` |
| llama.cpp | official release `b12359` (the build behind v1.0.0), `llama-b12359-bin-win-cpu-x64.zip`, SHA-256 `837c1655e87df3b66989f4be33a792a1399c785bf259038dc75c900096683e69`; for E, `llama-b12359-bin-ubuntu-x64.tar.gz`, SHA-256 `0bc1f091e8916102b6d8f2cf944233a620e90a0f856c72d0ce41150c65c2e72e` |
| E environment | WSL2 on the same laptop, Ubuntu 26.04, 8 threads visible, 15.5 GB RAM and 4 GB swap visible to Linux; model re-downloaded (same SHA-256) onto the WSL ext4 virtual disk |

Common settings: 8,192-token context, one slot, 4 decode threads and 7 prefill threads (InferSSD's own machine-profile choice, copied to llama.cpp as `-t 4 -tb 7`), batch and micro-batch 8,192 (InferSSD's choice, copied to llama.cpp as `-b 8192 -ub 8192`), greedy decoding, thinking off (`enable_thinking: false`), 256 output tokens with EOS ignored, prompt cache off.

| Config | What runs where |
|---|---|
| A | InferSSD as shipped: the Vulkan backend picked up the Quadro for the dense layers plus a 520-expert VRAM tier. Its memory budget defaulted to the whole 32 GB, so the other experts (18.8 GB) were preloaded into RAM. |
| B | InferSSD with the GPU hidden (`GGML_VK_VISIBLE_DEVICES` set to empty), so it is CPU-only; all experts preloaded into RAM. |
| C | Like B, with `--set host.budget_mib=8192`: a 7.6 GB expert cache, 3,380 of about 9,700 experts preloaded, the rest streamed from the NVMe on demand (the server log shows hundreds of MB of expert reads per layer during prefill). |
| D | `llama-server` b12359 CPU build. It memory-maps the GGUF, so with 32 GB of RAM the whole model ends up in the OS file cache. |
| E | The same llama.cpp release (Linux build) and the same flags inside WSL2, where only 15.5 GB of RAM is visible. The 22 GB model cannot stay cached, so pages are re-read from disk as experts are used; swap also filled up. Run after A–D, with nothing else running. |

Each configuration ran alone, started only for its own test, and was bound to 127.0.0.1.

## Results

Rates are from the server's own llama.cpp `timings` (both servers report them). Time to first token is measured by the client and includes the whole prefill. The ~620-token prompts are the "short" tier; the 4,926-token prompts are the "4k" tier. Each run hides a different four-digit code in a filler log and asks for it first; "Needle" counts correct answers. A warm-up request per configuration is excluded.

| Config | Prompt | Runs | Prompt tokens | Prefill tok/s, median (range) | Decode tok/s, median (range) | Time to first token, median | Needle |
|---|---|---:|---:|---|---|---:|---|
| A: InferSSD, Vulkan GPU + CPU | short | 3 | 621 | 16.29 (16.24–16.71) | 5.97 (5.49–6.13) | 40 s | 3/3 |
| A: InferSSD, Vulkan GPU + CPU | 4k | 0 | 4926 | crashed | — | — | — |
| B: InferSSD, CPU, all in RAM | short | 3 | 621 | 4.74 (3.99–5.23) | 2.97 (2.85–3.19) | 134 s | 3/3 |
| B: InferSSD, CPU, all in RAM | 4k | 2 | 4926 | 3.99 (3.97–4.01) | 2.20 (2.18–2.23) | 1241 s | 2/2 |
| C: InferSSD, CPU, 8 GB cap (streaming) | short | 2 | 624 | 5.33 (5.31–5.36) | 3.11 (3.09–3.14) | 120 s | 2/2 |
| C: InferSSD, CPU, 8 GB cap (streaming) | 4k | 1 | 4926 | 4.12 | 2.33 | 1200 s | 1/1 |
| **D: llama.cpp, CPU** | short | 2 | 624 | **23.80** (22.62–24.98) | **6.34** (6.22–6.46) | **26 s** | 2/2 |
| **D: llama.cpp, CPU** | 4k | 1 | 4926 | **23.00** | **5.06** | **214 s** | 1/1 |
| E: llama.cpp, CPU, model > RAM (WSL2) | short | 2 | 624 | 13.37 (12.88–13.86) | 0.62 (0.50–0.75) | 47 s | 2/2 |
| E: llama.cpp, CPU, model > RAM (WSL2) | 4k | 1 | 4926 | 18.24 | 0.17 | 270 s | 1/1 |

Every completed run answered the needle correctly, so answer quality didn't separate the engines; speed did.

## Findings

1. **llama.cpp was much faster on this CPU.** On the 4,926-token prompt, llama.cpp reached the first token in 3.6 minutes; InferSSD's CPU path took 20–21 minutes. Decode was 5.06 vs 2.20–2.33 tok/s. llama.cpp on the CPU alone also beat InferSSD with the GPU's help (configuration A) on both prefill and decode for the short prompts.
2. **InferSSD's streaming itself held up.** Capping its memory at 8 GB (C), so that about two-thirds of the experts came from the NVMe, was no slower than keeping every expert in RAM (B). At about 3 tok/s decode it needs only a few hundred MB/s of expert reads, well within this drive's 1.4 GB/s. Its slow CPU compute, not the disk, limited it.
3. **InferSSD's default configuration was not stable here.** With the Vulkan backend on the 4 GB Maxwell GPU, the first 4K-token prompt ended with the server exiting with `0xC0000409` (a fail-fast abort) after a VRAM allocation retry with about 290 MB free. Hiding the GPU avoided it.
4. **When the model doesn't fit in RAM, llama.cpp's decode collapses (E).** With 15.5 GB of RAM for a 22 GB model, llama.cpp relies on the OS paging the memory-mapped file. During decode, iowait sat at 20–45% with disk reads near 1 GB/s, and swap was full. Decode fell from 6.3 to 0.17–0.75 tok/s, getting slower with each request (0.82 on the warm-up, then 0.75, 0.50 and 0.17 on the 4K prompt). Prefill suffered much less: 13–18 tok/s against 23–24 in D. Each expert read from disk is reused across thousands of prompt tokens in a batch, but only once per generated token. InferSSD's explicit expert cache (C) kept decode at about 3 tok/s on an 8 GB budget, so it decoded 4–14× faster than llama.cpp when RAM is short, though it still prefilled 2.5–4.4× slower.
5. **Caveats.** E differs from D in more than memory: it used the Linux build, ran under WSL2's virtualization, and read the model through a virtual disk rather than straight from NVMe. It also had less RAM than C's 8 GB budget plus the OS, but no hard cap. C and E are therefore not a strict apples-to-apples comparison. A cgroup-capped llama.cpp on bare-metal Linux would be cleaner. Results are from one laptop with few runs per tier, so treat differences under ~10% as noise.

## Notes

- InferSSD's first launch spends about 5 minutes profiling the CPU, memory and drive and saves the result. Its Windows package lacks the `inferssd-memprobe` helper, so the GPU section of that profile failed; it launched anyway.
- `--prompt-cache-mib 0` is rejected by InferSSD; 1 MiB was used, and every timed prompt is distinct anyway.
- InferSSD streamed tokens in about 246 chunks for 256 tokens, so the published rates come from the server timings rather than per-chunk timestamps. These runs were recorded with an earlier revision of the client that named the client-side decode rate `decode_tps_all` (and, where every token arrived as its own chunk, `decode_tps_129_256`); [ssd-offload/bench.py](../../ssd-offload/bench.py) now calls it `decode_tps_client`. The prompts and settings are unchanged.
- [runs.jsonl](runs.jsonl) has every request, including warm-ups and the first 120 characters of each reply; [loads.jsonl](loads.jsonl) has startup and expert-preload times. E's server took 62.3 s to become ready, against 39.7 s for D. In the raw files, E's rows carry the label `D_llamacpp_cpu_wsl`.

Reproduce with [ssd-offload/](../../ssd-offload/README.md).
