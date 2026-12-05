// 本地语音合成 MCP server（stdio JSON-RPC，零 npm 依赖）。
// 让 Claude Code / Claude Desktop 能直接用本机克隆好的音色念稿子。
//
// 设计取舍：
//   - 不引 @modelcontextprotocol/sdk，手写 JSON-RPC，和 codex-mcp-bridge 一个路子，零依赖零版本漂移。
//   - Python 侧是常驻 worker，CosyVoice2 模型只加载一次；否则每次合成都重载 25 秒。
//   - 中文正文走 stdin 的 JSON（不是命令行参数），绕开 Windows 参数编码坑。
import { spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const PROTOCOL = "2024-11-05";
const HERE = path.dirname(fileURLToPath(import.meta.url));

// 找带 CosyVoice 依赖的解释器：环境变量优先，其次常见安装位置
function findPython() {
  if (process.env.VOICE_PYTHON) return process.env.VOICE_PYTHON;
  const home = os.homedir();
  const cands = [
    "D:\\venvs\\cosyvoice\\Scripts\\python.exe",
    path.join(home, "venvs", "cosyvoice", "Scripts", "python.exe"),
    path.join(home, ".venvs", "cosyvoice", "Scripts", "python.exe"),
    path.join(home, "venvs", "cosyvoice", "bin", "python"),
  ];
  for (const c of cands) if (fs.existsSync(c)) return c;
  return "python";
}
const PYTHON = findPython();
const WORKER = process.env.VOICE_WORKER || path.join(HERE, "worker.py");
const OUT_DIR = process.env.VOICE_OUT_DIR || path.join(HERE, "out");
const DEFAULT_VOICE = process.env.VOICE_DEFAULT || "";   // 空 = 用音色库里的第一个
const TIMEOUT_MS = Number(process.env.VOICE_TIMEOUT_MS || 300000);

function log(msg) {
  process.stderr.write("[voice-mcp] " + msg + "\n");
}

function send(obj) {
  process.stdout.write(JSON.stringify(obj) + "\n");
}

/* ---------------- 常驻 Python worker ---------------- */

let worker = null;
let workerBuf = "";
let nextId = 1;
const pending = new Map();

function startWorker() {
  if (worker) return worker;
  if (!fs.existsSync(PYTHON)) throw new Error("找不到 Python 解释器：" + PYTHON);
  if (!fs.existsSync(WORKER)) throw new Error("找不到 worker：" + WORKER);
  log("spawn worker: " + PYTHON + " " + WORKER);
  worker = spawn(PYTHON, [WORKER], {
    env: {
      ...process.env,
      PYTHONIOENCODING: "utf-8",
      PYTHONUNBUFFERED: "1"
    },
    windowsHide: true,
    stdio: ["pipe", "pipe", "pipe"]
  });
  worker.stdout.setEncoding("utf8");
  worker.stdout.on("data", (chunk) => {
    workerBuf += chunk;
    let idx;
    while ((idx = workerBuf.indexOf("\n")) >= 0) {
      const line = workerBuf.slice(0, idx).trim();
      workerBuf = workerBuf.slice(idx + 1);
      if (!line) continue;
      let msg;
      try { msg = JSON.parse(line); } catch { continue; }
      const p = pending.get(msg.id);
      if (p) { pending.delete(msg.id); p.resolve(msg); }
    }
  });
  worker.stderr.setEncoding("utf8");
  worker.stderr.on("data", (d) => { log("py: " + d.trim()); });
  worker.on("exit", (code) => {
    log("worker exited code=" + code);
    worker = null;
    for (const [, p] of pending) p.reject(new Error("语音 worker 退出了（code=" + code + "）"));
    pending.clear();
  });
  worker.on("error", (e) => { log("worker error: " + e.message); worker = null; });
  return worker;
}

function call(cmd, payload = {}, timeoutMs = TIMEOUT_MS) {
  const w = startWorker();
  const id = nextId++;
  const body = { id, cmd, ...payload };
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      pending.delete(id);
      reject(new Error("语音合成超时（" + timeoutMs + "ms）"));
    }, timeoutMs);
    pending.set(id, {
      resolve: (v) => { clearTimeout(timer); resolve(v); },
      reject: (e) => { clearTimeout(timer); reject(e); }
    });
    w.stdin.write(JSON.stringify(body) + "\n");
  });
}

/* ---------------- 工具 ---------------- */

function defaultOut(name, ext) {
  const safe = String(name || "speech").replace(/[^\w\u4e00-\u9fa5-]+/g, "_").slice(0, 40) || "speech";
  const stamp = new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19);
  return path.join(OUT_DIR, `${safe}_${stamp}.${ext}`);
}

const TOOLS = [
  {
    name: "list_voices",
    description: "列出本机可用的克隆音色（id + 中文名）。合成时用 id 指定。",
    inputSchema: { type: "object", properties: {} }
  },
  {
    name: "synthesize_speech",
    description:
      "用本机克隆好的音色把文字念成语音文件（WAV/MP3）。\n" +
      "参数：text 要念的正文；voice 音色 id（默认 douyin_shuangjiang = 抖音霜降女声）；\n" +
      "out_path 输出文件路径（不给则写到 voice-mcp/out/）；format wav|mp3；speed 语速 0.5~2。\n" +
      "返回：文件绝对路径 + 时长（秒）。首次调用需加载模型，约 20 秒。",
    inputSchema: {
      type: "object",
      properties: {
        text: { type: "string", description: "要念的文字" },
        voice: { type: "string", description: "音色 id，默认 douyin_shuangjiang" },
        out_path: { type: "string", description: "输出文件路径" },
        format: { type: "string", enum: ["wav", "mp3"], description: "输出格式，默认 wav" },
        speed: { type: "number", description: "语速，1.0 为原速" }
      },
      required: ["text"]
    }
  },
  {
    name: "synthesize_file",
    description:
      "把一个文本文件（UTF-8，如旁白稿 narration/*.txt）整篇念成语音文件。\n" +
      "参数：file_path 文本文件路径；voice 音色 id；out_path 输出路径；format wav|mp3；speed 语速。\n" +
      "返回：文件绝对路径 + 时长（秒）。首次调用需加载模型，约 20 秒。",
    inputSchema: {
      type: "object",
      properties: {
        file_path: { type: "string", description: "UTF-8 文本文件路径" },
        voice: { type: "string", description: "音色 id，默认 douyin_shuangjiang" },
        out_path: { type: "string", description: "输出文件路径" },
        format: { type: "string", enum: ["wav", "mp3"], description: "输出格式，默认 wav" },
        speed: { type: "number", description: "语速，1.0 为原速" }
      },
      required: ["file_path"]
    }
  }
];

async function firstVoice() {
  const r = await call("list_voices", {}, 30000);
  if (r && r.ok && r.voices && r.voices.length) return r.voices[0].id;
  throw new Error("音色库是空的，先用 voice_clone.py clone 建一个");
}

async function callTool(name, args) {
  if (name === "list_voices") {
    const r = await call("list_voices", {}, 30000);
    if (!r.ok) throw new Error(r.error || "列音色失败");
    const lines = r.voices.map((v) => `- ${v.id}  ${v.name}${v.has_ref ? "" : "  (缺参考音!)"}`);
    return { text: "可用音色：\n" + (lines.join("\n") || "（空）") };
  }

  if (name === "synthesize_speech") {
    const text = String(args.text || "");
    if (!text.trim()) throw new Error("text 不能为空");
    const ext = (args.format || "wav").toLowerCase() === "mp3" ? "mp3" : "wav";
    const out = args.out_path || defaultOut(text.slice(0, 20), ext);
    const r = await call("synthesize", {
      text, voice: args.voice || DEFAULT_VOICE || (await firstVoice()), out, speed: args.speed || 1.0
    });
    if (!r.ok) throw new Error(r.error || "合成失败");
    return {
      text: `已合成：${r.path}\n时长 ${r.seconds} 秒（${r.chars} 字），音色 ${r.voice}`
    };
  }

  if (name === "synthesize_file") {
    const src = path.resolve(String(args.file_path || ""));
    if (!fs.existsSync(src)) throw new Error("找不到文件：" + src);
    const text = fs.readFileSync(src, "utf8").trim();
    if (!text) throw new Error("文件是空的：" + src);
    const ext = (args.format || "wav").toLowerCase() === "mp3" ? "mp3" : "wav";
    const out = args.out_path || defaultOut(path.basename(src, path.extname(src)), ext);
    const r = await call("synthesize", {
      text, voice: args.voice || DEFAULT_VOICE || (await firstVoice()), out, speed: args.speed || 1.0
    });
    if (!r.ok) throw new Error(r.error || "合成失败");
    return {
      text: `已合成：${r.path}\n源文件：${src}\n时长 ${r.seconds} 秒（${r.chars} 字），音色 ${r.voice}`
    };
  }

  throw new Error("未知工具：" + name);
}

/* ---------------- JSON-RPC ---------------- */

async function handle(line) {
  let msg;
  try { msg = JSON.parse(line); } catch { return; }
  const { id, method, params } = msg;

  if (method === "initialize") {
    send({
      jsonrpc: "2.0", id, result: {
        protocolVersion: (params && params.protocolVersion) || PROTOCOL,
        capabilities: { tools: {} },
        serverInfo: { name: "voice-mcp", version: "1.0.0" }
      }
    });
    return;
  }
  if (method === "notifications/initialized" || method === "initialized") return;
  if (method === "ping") { send({ jsonrpc: "2.0", id, result: {} }); return; }
  if (method === "tools/list") { send({ jsonrpc: "2.0", id, result: { tools: TOOLS } }); return; }
  if (method === "tools/call") {
    const p = params || {};
    try {
      const out = await callTool(p.name, p.arguments || {});
      send({ jsonrpc: "2.0", id, result: { content: [{ type: "text", text: out.text }], isError: false } });
    } catch (e) {
      send({
        jsonrpc: "2.0", id, result: {
          content: [{ type: "text", text: "工具调用失败：" + (e && e.message ? e.message : String(e)) }],
          isError: true
        }
      });
    }
    return;
  }
  if (id !== undefined) send({ jsonrpc: "2.0", id, error: { code: -32601, message: "Method not found: " + method } });
}

let stdinBuf = "";
process.stdin.setEncoding("utf8");
process.stdin.on("data", (chunk) => {
  stdinBuf += chunk;
  let idx;
  while ((idx = stdinBuf.indexOf("\n")) >= 0) {
    const line = stdinBuf.slice(0, idx).trim();
    stdinBuf = stdinBuf.slice(idx + 1);
    if (line) handle(line);
  }
});
process.stdin.on("end", () => {
  // 先让 python worker 优雅退出，避免留下孤儿进程占着显存
  try {
    if (worker) worker.stdin.write(JSON.stringify({ id: -1, cmd: "shutdown" }) + "\n");
  } catch {}
  setTimeout(() => process.exit(0), 400);
});

// 可选预热：默认**不**预热。
// 模型约 1 GB 显存，Codex 桌面端 / Claude 每个会话各起一个 MCP 实例，
// 多开几个窗口就等于同时加载好几份，所以默认按需加载（首次合成时 ~20 s）。
// 想让首调更快就设 VOICE_PREWARM=1。
if (process.env.VOICE_PREWARM === "1") {
  try {
    startWorker();
    call("warmup", {}, 180000).then((r) => log("warmup " + JSON.stringify(r)))
      .catch((e) => log("warmup 失败：" + e.message));
  } catch (e) {
    log("启动 worker 失败：" + e.message);
  }
}