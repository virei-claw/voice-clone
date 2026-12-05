// 自检探针：按 MCP 协议起一次 server.mjs，走完 initialize -> tools/list -> tools/call。
// 用法：node probe.mjs [要念的文字]
import { spawn } from "node:child_process";
import path from "node:path";

const HERE = path.dirname(new URL(import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, "$1"));
const SERVER = path.join(HERE, "server.mjs");
const say = process.argv[2] || "同学们好，我是你们的数学老师，今天这节课我们一起来看一道很有意思的题。";

const child = spawn(process.execPath, [SERVER], { stdio: ["pipe", "pipe", "pipe"], windowsHide: true });
child.stdout.setEncoding("utf8");
child.stderr.setEncoding("utf8");
child.stderr.on("data", (d) => process.stderr.write("[srv] " + d));

let buf = "";
const waiters = new Map();
child.stdout.on("data", (chunk) => {
  buf += chunk;
  let i;
  while ((i = buf.indexOf("\n")) >= 0) {
    const line = buf.slice(0, i).trim();
    buf = buf.slice(i + 1);
    if (!line) continue;
    let msg; try { msg = JSON.parse(line); } catch { continue; }
    const w = waiters.get(msg.id);
    if (w) { waiters.delete(msg.id); w(msg); }
  }
});

function rpc(method, params) {
  const id = Math.floor(Math.random() * 1e9);
  return new Promise((resolve) => {
    waiters.set(id, resolve);
    child.stdin.write(JSON.stringify({ jsonrpc: "2.0", id, method, params }) + "\n");
  });
}

const init = await rpc("initialize", { protocolVersion: "2024-11-05", capabilities: {}, clientInfo: { name: "probe", version: "1.0" } });
console.log("initialize ->", JSON.stringify(init.result.serverInfo));

child.stdin.write(JSON.stringify({ jsonrpc: "2.0", method: "notifications/initialized" }) + "\n");

const list = await rpc("tools/list", {});
console.log("tools ->", list.result.tools.map((t) => t.name).join(", "));

const v = await rpc("tools/call", { name: "list_voices", arguments: {} });
console.log("list_voices ->\n" + v.result.content[0].text);

const t0 = Date.now();
const s = await rpc("tools/call", { name: "synthesize_speech", arguments: { text: say, format: "mp3" } });
console.log("synthesize_speech#1 (" + ((Date.now() - t0) / 1000).toFixed(1) + "s) ->\n" + s.result.content[0].text);

const t1 = Date.now();
const s2 = await rpc("tools/call", { name: "synthesize_speech", arguments: { text: "同学们好，这节课我们一起来看题。", format: "mp3" } });
console.log("synthesize_speech#2 (" + ((Date.now() - t1) / 1000).toFixed(1) + "s) ->\n" + s2.result.content[0].text);

child.kill();
process.exit(0);