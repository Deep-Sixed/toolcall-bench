#!/usr/bin/env node
// Stands in for llama-server. The model file name selects the behaviour.
import { mkdirSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { dirname, join } from "node:path";

const argument = (name) => process.argv[process.argv.indexOf(name) + 1];
const model = argument("-m");
if (model.includes("broken")) {
  process.exit(1);
}
if (model.includes("stubborn")) {
  process.on("SIGTERM", () => {});
}
if (model.includes("blocksamples")) {
  mkdirSync(join(dirname(argument("--log-file")), "samples.jsonl"));
}
createServer((request, response) => {
  request.resume();
  request.on("end", () => {
    if (request.url === "/health") {
      response.end(JSON.stringify({ pid: process.pid }));
    } else if (request.url === "/props") {
      response.end(JSON.stringify({ default_generation_settings: { n_ctx: 4096 } }));
    } else if (model.includes("hang")) {
      writeFileSync(join(dirname(argument("--log-file")), "pids"), `${process.pid} ${process.ppid}`);
    } else {
      response.end(JSON.stringify({ choices: [{ finish_reason: "stop", message: { content: "hi" } }] }));
    }
  });
}).listen(Number(argument("--port")), "127.0.0.1", () => console.log("ready"));
