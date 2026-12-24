import { execFile, spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { closeSync, fstatSync, openSync, readSync } from "node:fs";
import { createServer } from "node:net";
import { promisify } from "node:util";

const execFileAsync = promisify(execFile);
const FINGERPRINT_BYTES = 16 * 1024 * 1024;
const STOP_SIGNALS = { SIGHUP: 1, SIGINT: 2, SIGTERM: 15 };
const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// Free memory of the first NVIDIA GPU, or null when nvidia-smi is not installed.
export async function freeVramMiB() {
  let stdout;
  try {
    ({ stdout } = await execFileAsync("nvidia-smi", [
      "--query-gpu=memory.free",
      "--format=csv,noheader,nounits",
    ]));
  } catch (error) {
    if (error.code === "ENOENT") {
      return null;
    }
    throw error;
  }
  const value = Number(stdout.trim().split(/\r?\n/u)[0]);
  if (!Number.isFinite(value)) {
    throw new Error(`Could not read free VRAM: ${stdout}`);
  }
  return value;
}

// npm runs scripts through a shell, and a signal that kills npm does not always
// reach this process. Raise SIGTERM here once npm or that shell is gone. Windows
// keeps no usable parent link, so nothing is watched there.
export async function stopWhenNpmDies(intervalMs = 1_000) {
  if (process.platform === "win32" || process.env.npm_lifecycle_event !== "bench") {
    return;
  }
  const parent = process.ppid;
  let npm = parent;
  try {
    const { stdout } = await execFileAsync("ps", ["-o", "ppid=,args=", "-p", String(parent)]);
    const shell = /^\s*(\d+)\s+\S*sh -c /u.exec(stdout);
    if (shell && Number(shell[1]) > 1) {
      npm = Number(shell[1]);
    }
  } catch {
    // Without ps, only the direct parent is watched.
  }
  const isGone = (pid) => {
    try {
      process.kill(pid, 0);
      return false;
    } catch (error) {
      return error.code === "ESRCH";
    }
  };
  const timer = setInterval(() => {
    if (process.ppid !== parent || isGone(npm)) {
      clearInterval(timer);
      process.kill(process.pid, "SIGTERM");
    }
  }, intervalMs);
  timer.unref();
}

export function freePort() {
  return new Promise((resolve, reject) => {
    const probe = createServer();
    probe.once("error", reject);
    probe.listen(0, "127.0.0.1", () => {
      const { port } = probe.address();
      probe.close(() => resolve(port));
    });
  });
}

// Hashes the size plus the first and last 16 MiB, which is fast for large GGUF files.
export function modelFingerprint(path) {
  const descriptor = openSync(path, "r");
  try {
    const { size } = fstatSync(descriptor);
    const hash = createHash("sha256").update(String(size));
    const chunk = Buffer.alloc(Math.min(FINGERPRINT_BYTES, size));
    readSync(descriptor, chunk, 0, chunk.length, 0);
    hash.update(chunk);
    readSync(descriptor, chunk, 0, chunk.length, Math.max(0, size - chunk.length));
    hash.update(chunk);
    return { size_bytes: size, partial_sha256: hash.digest("hex") };
  } finally {
    closeSync(descriptor);
  }
}

export function serverArgs({ modelPath, port, ctx, reasoning, seed, logPath }) {
  return [
    "-m",
    modelPath,
    "--host",
    "127.0.0.1",
    "--port",
    String(port),
    "-c",
    String(ctx),
    "-np",
    "1",
    "--fit",
    "on",
    "-fitt",
    "768",
    "--jinja",
    "--reasoning",
    reasoning,
    "--seed",
    String(seed),
    "--no-ui",
    "--log-file",
    logPath,
  ];
}

export async function startLlamaServer({
  executable,
  modelPath,
  ctx,
  reasoning,
  seed,
  logPath,
  startupTimeoutMs = 300_000,
  stopGraceMs = 15_000,
}) {
  const port = await freePort();
  const child = spawn(
    executable,
    serverArgs({ modelPath, port, ctx, reasoning, seed, logPath }),
    { stdio: "ignore", windowsHide: true }
  );
  let exited = false;
  let spawnError = null;
  const exitPromise = new Promise((resolve) => {
    child.once("exit", (code, signal) => {
      exited = true;
      resolve({ code, signal });
    });
  });
  child.once("error", (error) => {
    spawnError = error;
    exited = true;
  });

  const baseUrl = `http://127.0.0.1:${port}`;
  const exitsWithin = async (ms) => {
    let timer;
    const expired = new Promise((resolve) => {
      timer = setTimeout(resolve, ms);
    });
    await Promise.race([exitPromise, expired]);
    clearTimeout(timer);
    return exited;
  };
  const stop = async () => {
    if (!exited) {
      child.kill();
      if (!(await exitsWithin(stopGraceMs))) {
        child.kill("SIGKILL");
        await exitsWithin(5_000);
      }
    }
  };
  const emergencyStop = () => {
    if (!exited) {
      child.kill();
    }
  };
  // "exit" does not fire when a signal ends the process, so stop the server first.
  // A second signal skips the wait.
  let interrupted = false;
  const onSignal = async (signal) => {
    if (interrupted) {
      child.kill("SIGKILL");
    } else {
      interrupted = true;
      await stop();
    }
    process.exit(128 + STOP_SIGNALS[signal]);
  };
  process.once("exit", emergencyStop);
  for (const signal of Object.keys(STOP_SIGNALS)) {
    process.on(signal, onSignal);
  }
  const shutDown = async () => {
    await stop();
    if (interrupted) {
      // onSignal is about to exit; do not let the caller move on to another model.
      await new Promise(() => {});
    }
    process.removeListener("exit", emergencyStop);
    for (const signal of Object.keys(STOP_SIGNALS)) {
      process.removeListener(signal, onSignal);
    }
  };

  const deadline = Date.now() + startupTimeoutMs;
  try {
    while (Date.now() < deadline) {
      if (spawnError !== null) {
        throw spawnError;
      }
      if (exited) {
        throw new Error(`llama-server exited during startup; see ${logPath}`);
      }
      try {
        const response = await fetch(`${baseUrl}/health`, {
          signal: AbortSignal.timeout(2_000),
        });
        if (response.ok) {
          return { baseUrl, stop: shutDown };
        }
      } catch {
        // The server is still loading.
      }
      await delay(500);
    }
    throw new Error(`llama-server was not healthy within ${startupTimeoutMs} ms`);
  } catch (error) {
    await shutDown();
    throw error;
  }
}

export async function serverProperties(baseUrl) {
  try {
    const response = await fetch(`${baseUrl}/props`, {
      signal: AbortSignal.timeout(5_000),
    });
    if (!response.ok) {
      return null;
    }
    const props = await response.json();
    return {
      build_info: props.build_info ?? null,
      model_path: props.model_path ?? null,
      n_ctx: props.default_generation_settings?.n_ctx ?? null,
      chat_template_sha256:
        typeof props.chat_template === "string"
          ? createHash("sha256").update(props.chat_template).digest("hex")
          : null,
    };
  } catch {
    return null;
  }
}
