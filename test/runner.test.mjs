import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import {
  chmodSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { delimiter, dirname, join } from "node:path";
import { after, before, test } from "node:test";
import { setTimeout as delay } from "node:timers/promises";
import { fileURLToPath } from "node:url";

import { freePort, startLlamaServer } from "../src/server.mjs";

const FAKE_SERVER = fileURLToPath(new URL("./fixtures/fake-llama-server.mjs", import.meta.url));
const BENCH = fileURLToPath(new URL("../bench.mjs", import.meta.url));
const SERVER_MODULE = new URL("../src/server.mjs", import.meta.url).href;
// The fakes are scripts with a shebang line, which Windows cannot spawn.
const options = { skip: process.platform === "win32" && "needs POSIX scripts", timeout: 30_000 };

let dir;
before(() => {
  dir = mkdtempSync(join(tmpdir(), "toolcall-bench-"));
  mkdirSync(join(dir, "bin"));
  writeFileSync(join(dir, "bin", "nvidia-smi"), "#!/bin/sh\necho 9000\n");
  chmodSync(join(dir, "bin", "nvidia-smi"), 0o755);
  for (const name of ["good", "broken", "good2"]) {
    writeFileSync(join(dir, `${name}.gguf`), "");
  }
});
after(() => rmSync(dir, { recursive: true, force: true }));

const isRunning = (pid) => {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
};

async function bench(...args) {
  return benchWith({}, ...args);
}

async function benchWith(env, ...args) {
  const child = spawn(process.execPath, ["--disable-warning=ExperimentalWarning", BENCH, "--limit", "1", ...args], {
    env: { ...process.env, PATH: `${join(dir, "bin")}${delimiter}${process.env.PATH}`, ...env },
  });
  let stdout = "";
  let stderr = "";
  child.stdout.on("data", (chunk) => (stdout += chunk));
  child.stderr.on("data", (chunk) => (stderr += chunk));
  const [code] = await once(child, "close");
  return { code, stdout, stderr };
}

test("a model that will not load does not stop the others", options, async () => {
  const out = join(dir, "multi");
  const models = ["good", "broken", "good2"].flatMap((name) => ["--model", join(dir, `${name}.gguf`)]);
  const { code, stderr } = await bench("--server", FAKE_SERVER, "--out", out, ...models);
  assert.equal(code, 1, stderr);
  const comparison = readFileSync(join(out, "comparison.md"), "utf8");
  assert.match(comparison, /\| good \| 0\/1/u);
  assert.match(comparison, /\| good2 \| 0\/1/u);
  assert.match(comparison, /\| broken \| not scored/u);
  assert.match(comparison, /- broken: llama-server exited during startup/u);
  assert.ok(!comparison.includes(dir), "comparison.md must not hold local paths");
  assert.match(comparison, /Partial run:\*\* 1 of 135 samples \(--limit 1\)/u);
});

test("a samples file that cannot be written only fails that model", options, async () => {
  const out = join(dir, "unwritable");
  // The fake server puts a directory where samples.jsonl belongs.
  writeFileSync(join(dir, "blocksamples.gguf"), "");
  const models = ["blocksamples", "good"].flatMap((name) => ["--model", join(dir, `${name}.gguf`)]);
  const { code, stderr } = await bench("--server", FAKE_SERVER, "--out", out, ...models);
  assert.equal(code, 1, stderr);
  const comparison = readFileSync(join(out, "comparison.md"), "utf8");
  assert.match(comparison, /\| blocksamples \| not scored/u);
  assert.match(comparison, /\| good \| 0\/1/u);
});

test("runs without nvidia-smi, with a warning", options, async () => {
  const out = join(dir, "no-smi");
  mkdirSync(join(dir, "node-only"));
  symlinkSync(process.execPath, join(dir, "node-only", "node"));
  const { code, stderr } = await benchWith(
    { PATH: join(dir, "node-only") },
    "--server", FAKE_SERVER, "--out", out, "--model", join(dir, "good.gguf")
  );
  assert.equal(code, 0, stderr);
  assert.match(stderr, /nvidia-smi not found/u);
});

for (const signal of ["SIGTERM", "SIGHUP"]) {
  test(`${signal} to npm alone stops the runner and its server`, options, async () => {
    const out = join(dir, `npm-${signal}`);
    writeFileSync(join(dir, "hang.gguf"), "");
    const npm = spawn(
      "npm",
      ["run", "bench", "--", "--server", FAKE_SERVER, "--out", out, "--limit", "1", "--model", join(dir, "hang.gguf")],
      { cwd: dirname(BENCH), env: { ...process.env, PATH: `${join(dir, "bin")}${delimiter}${process.env.PATH}` } }
    );
    npm.stdout.resume();
    // The hanging server writes its own and the runner's pid once a sample arrives.
    const pidFile = () => {
      const run = existsSync(out) && readdirSync(out)[0];
      return run && existsSync(join(out, run, "pids")) && readFileSync(join(out, run, "pids"), "utf8");
    };
    while (!pidFile()) {
      await delay(50);
    }
    const pids = pidFile().split(" ").map(Number);
    assert.ok(pids.every(isRunning));
    npm.kill(signal);
    const deadline = Date.now() + 10_000;
    while (pids.some(isRunning) && Date.now() < deadline) {
      await delay(50);
    }
    const left = pids.filter(isRunning);
    left.forEach((pid) => process.kill(pid, "SIGKILL"));
    assert.deepEqual(left, []);
  });
}

test("--url runs record the server's context and no reasoning mode", options, async () => {
  const port = await freePort();
  const server = spawn(FAKE_SERVER, ["-m", "good", "--port", String(port)]);
  try {
    await once(server.stdout, "data");
    const out = join(dir, "url");
    const { stderr } = await bench("--url", `http://127.0.0.1:${port}`, "--label", "ext", "--out", out, "--ctx", "8192");
    assert.match(stderr, /--ctx has no effect with --url/u);
    const run = join(out, readdirSync(out)[0]);
    const { settings } = JSON.parse(readFileSync(join(run, "run.json"), "utf8"));
    assert.equal(settings.ctx, 4096);
    assert.equal(settings.reasoning, null);
    assert.match(readFileSync(join(run, "summary.md"), "utf8"), /Reasoning: unknown[^]*Context: 4096/u);
  } finally {
    server.kill();
  }
});

for (const [signal, expected] of [["SIGINT", 130], ["SIGTERM", 143], ["SIGHUP", 129]]) {
  test(`${signal} stops the server before the runner exits`, options, async () => {
    const script = `
      import { startLlamaServer } from ${JSON.stringify(SERVER_MODULE)};
      const { baseUrl } = await startLlamaServer({
        executable: ${JSON.stringify(FAKE_SERVER)}, modelPath: "good", ctx: 1, reasoning: "off", seed: 1, logPath: "l",
      });
      console.log((await (await fetch(baseUrl + "/health")).json()).pid);
      setInterval(() => {}, 1000);`;
    const runner = spawn(process.execPath, ["--input-type=module", "-e", script]);
    const [chunk] = await once(runner.stdout, "data");
    const pid = Number(chunk);
    assert.ok(isRunning(pid));
    runner.kill(signal);
    const [code] = await once(runner, "close");
    assert.equal(code, expected);
    assert.equal(isRunning(pid), false);
  });
}

test("a server that ignores SIGTERM is killed", options, async () => {
  const listeners = process.listenerCount("SIGTERM");
  const server = await startLlamaServer({
    executable: FAKE_SERVER, modelPath: "stubborn", ctx: 1, reasoning: "off", seed: 1, logPath: "l", stopGraceMs: 200,
  });
  const { pid } = await (await fetch(`${server.baseUrl}/health`)).json();
  await server.stop();
  assert.equal(isRunning(pid), false);
  assert.equal(process.listenerCount("SIGTERM"), listeners);
});
