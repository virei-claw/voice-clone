# voice-mcp（语音 MCP server）

把音色库里的音色暴露成 MCP 工具，让 Claude / Codex 等 agent 直接用指定音色念稿子。

- `server.mjs` —— stdio JSON-RPC 服务端，**零 npm 依赖**（手写实现，和 codex-mcp-bridge 一个路子）
- `worker.py` —— 常驻 Python worker，CosyVoice2 模型只加载一次
- `probe.mjs` —— 自检脚本，走完 MCP 协议全流程

## 工具

| 工具 | 参数 | 作用 |
|---|---|---|
| `list_voices` | — | 列出音色库里的音色（id + 中文名） |
| `synthesize_speech` | `text`、`voice?`、`out_path?`、`format?`(wav/mp3)、`speed?` | 念一段文字 |
| `synthesize_file` | `file_path`、`voice?`、`out_path?`、`format?`、`speed?` | 整篇念一个 UTF-8 文本文件 |

`voice` 不给就用音色库里的第一个。默认输出到 `runtime/mcp/out/`。

## 音色在哪

默认在 `../voices/`（即 `<skill>/runtime/voices/`），每个音色一个目录：
`ref.wav`（参考音，16 kHz 单声道）+ `prompt.txt`（参考音里说的话）+ `meta.json`。
用 `VOICE_LIBRARY_DIR` 可以指到别的目录。

**新音色建完不用重启 MCP** —— `list_voices` 是运行时扫目录的。

## 注册

```powershell
# Codex（官方 CLI 写 config.toml，别手改这个文件）
codex mcp add voice-mcp -- "D:\Program Files\nodejs\node.exe" "<skill>\runtime\mcp\server.mjs"

# Claude Code
claude mcp add --scope user voice-mcp -- "D:\Program Files\nodejs\node.exe" "<skill>\runtime\mcp\server.mjs"
```

**Claude Desktop**：本机是 Store 版且跑在 3p 部署模式，配置在
`%LOCALAPPDATA%\Claude-3p\claude_desktop_config.json`，加一段：

```json
"mcpServers": {
  "voice-mcp": {
    "command": "D:\\Program Files\\nodejs\\node.exe",
    "args": ["<skill>\\runtime\\mcp\\server.mjs"],
    "env": {}
  }
}
```

改完**要重启 Claude Desktop** 才生效。

> 直接跑 `python <skill>\scripts\voice_clone.py register` 更省事：它会检查三处，
> 路径不对就更新。

## 自检

```powershell
cd <skill>\runtime\mcp
node probe.mjs
```

走完 initialize → tools/list → list_voices → 合成两次
（第一次含模型加载，约 15~20 秒；第二次热调约 3 秒）。

## 环境变量

| 变量 | 默认 | 作用 |
|---|---|---|
| `VOICE_PYTHON` | 自动探测 | 跑 worker 的解释器 |
| `VOICE_WORKER` | 同目录 `worker.py` | worker 脚本 |
| `VOICE_OUT_DIR` | 同目录 `out/` | 默认输出目录 |
| `VOICE_DEFAULT` | 空（取第一个音色） | 默认音色 |
| `VOICE_TIMEOUT_MS` | 300000 | 单次合成超时 |
| `VOICE_PREWARM` | 未设 | 设成 `1` 就在 server 启动时预热模型（占约 1 GB 显存） |
| `VOICE_LIBRARY_DIR` | `../voices` | 音色库目录 |

## Windows 上的坑（都踩过了）

1. **worker 回复必须带请求 id**：Node 侧靠 id 把响应对回调用方，漏了 id 就表现为「所有调用都超时」。
2. **模型加载要放后台线程**：CosyVoice2 加载约 25 秒，单线程会连 `list_voices` 一起堵死。
3. **中文正文走 stdin 的 JSON，不走命令行参数**：Windows 参数编码会把中文变成乱码。
4. **stdout 只准有 JSON**：日志全走 stderr。
5. **杀进程要找整棵进程树**：`taskkill /T /F`，否则 python worker 会变孤儿进程常驻。
6. **依赖版本钉死**（见仓库根 README 的「硬约束」）：transformers 5.x 会让 CosyVoice2 静默产出乱码。
7. **默认不预热模型**：CosyVoice2 约 1 GB 显存，而 Codex 桌面端 / Claude 每个会话各起一个 MCP 实例，
   多开几个窗口就等于同时加载好几份。所以模型改成**首次合成时**才在后台线程加载，
   代价是首次调用约 15~20 秒、之后热调约 3 秒。
   想让首调更快就设环境变量 `VOICE_PREWARM=1`。
8. **退出要优雅**：stdin 关闭时先给 worker 发 `shutdown`，否则 python worker 会变孤儿进程占着显存。
