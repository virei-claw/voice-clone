---
name: voice-clone
description: 从一段录音（说话音频、带背景音乐的视频片段）克隆出可复用的音色，并注册成 MCP 工具，让 Claude / Codex 等 agent 直接用这个音色念稿子。当用户说"克隆这段声音""用某人的声音念稿子""把这段录音变成我的音色""让 agent 用这个音色配音"时使用。
license: MIT
---

# 声音克隆 → MCP

把一段音频变成一个可复用的音色，再让 agent 通过 MCP 调用它。全程本地、不联网。

## 快速开始

用 CosyVoice 的解释器跑（普通 Python 缺依赖）：

```powershell
D:\venvs\cosyvoice\Scripts\python.exe <skill>\scripts\voice_clone.py clone `
    --audio C:\path\我的录音.wav --id myvoice --name "我的音色"
```

`clone` 会依次做：抽音轨 → 分离背景音乐 → 转写参考音原文 → 选参考音片段 → 写音色档案 →
自检（合成 + ASR 回读）→ 注册 MCP 到 Codex / Claude。

自检通过后，音色 id 就是 `myvoice`，agent 可以直接调 MCP 工具念稿子。

## 前置条件

代码本仓库自带（`runtime/`），仓库外只需要：

| 需要 | 说明 |
|---|---|
| CosyVoice2-0.5B 模型 | 默认 `D:\models\CosyVoice2-0.5B`，代码 `D:\models\cosyvoice-code`；找不到就探测其他常见位置，或用 `COSYVOICE_MODEL_DIR` / `COSYVOICE_CODE_DIR` 指定 |
| demucs + faster-whisper + opencc | 装在 CosyVoice 那个 venv 里，见 `references/setup.md` |
| ffmpeg / ffprobe | 抽音轨、转格式 |
| Node.js | 跑 MCP server |

全部路径都能用环境变量覆盖（见下）。

## 它在做什么

| 步骤 | 做什么 | 为什么 |
|---|---|---|
| 抽音轨 | 任意媒体 → 44.1k 立体声 wav | Demucs 要立体声 44.1k |
| 分离人声 | Demucs `htdemucs --two-stems=vocals` | **背景音乐会直接污染音色**，必须先剥掉 |
| 转写原文 | faster-whisper 出带时间戳的分段 | 零样本克隆必须知道参考音说了什么 |
| 选片段 | 按 ASR 分段累计到 **≤40 字**（整段边界，不切段） | 超过 40 字会**泄漏参考音内容**（见硬约束） |
| 写档案 | `voices/<id>/{ref.wav, prompt.txt, meta.json, source_vocals.wav}` | `ref.wav` 16k 单声道；`prompt.txt` 与 `ref.wav` 内容一一对应 |
| 自检 | 合成一句 + ASR 回读比对 | 合成"不报错"不等于能用，必须回读验证 |
| 注册 | `codex mcp add` / `claude mcp add` / 写 Claude Desktop 配置 | 注册后 agent 才能调 |

## 硬约束（都是实际踩过的，别绕）

1. **`prompt.txt` 必须和 `ref.wav` 说的内容一致。** 零样本克隆靠它把文本和语音对齐。
   不一致会明显变差。脚本默认自动转写并按时间戳裁出对应文本；也可以用 `--text` 手工指定。
2. **参考音文本必须 ≤ 40 个汉字。** 这是最容易踩、最难发现的坑：
   prompt 文本一长，CosyVoice2 会在合成结果**开头把参考音的内容先念出来**。
   实测：40 字以内干净；47 字有轻微残留；54 字以上明显泄漏。
   **与目标文本长度无关**——目标 29 字和 57 字都会泄漏。
   参考音**时长**不是判据：慢速说话的 9 秒 / 32 字照样干净。
   脚本按字数自动裁剪，自检时会检测泄漏。
3. **`transformers` 必须是 4.51.3。** CosyVoice2 的 Qwen2 解码逻辑按 4.51 写的。
   升到 5.x **不报错，只是静默产出乱码**——症状是 22 个字念出 18.4 秒、内容完全不通顺。
   同时需要 `tokenizers 0.21.x`、`huggingface_hub <1.0`、`diffusers 0.29.0`。
4. **参考音要传文件路径，不能传张量。** CosyVoice 的 `load_wav()` 收到张量会直接返回、
   **不做重采样**，prompt mel 按 16k 算而模型要 24k → 同样是乱码。
5. **参考音 16 kHz 单声道、3–10 秒。** CosyVoice2 硬性要求 ≤30 秒；低于 3 秒音色不稳。
6. **ASR 只能用本地已缓存的模型。** huggingface.co 在本机不通，`small` 是现成的；
   更大的模型要先确认能下载。
7. **ASR 有时输出繁体。** CosyVoice2 的 LLM 按简体训练，脚本用 opencc 转简体
   （没装 opencc 也能跑，只是对齐稍差）。

## MCP 工具

注册后 agent 可调（`voice-mcp`）：

| 工具 | 参数 | 作用 |
|---|---|---|
| `list_voices` | — | 列出所有音色（新建的立刻出现，语音 MCP 动态扫目录） |
| `synthesize_speech` | `text`、`voice?`、`out_path?`、`format?`、`speed?` | 念一段文字 |
| `synthesize_file` | `file_path`、`voice?`、`out_path?`、`format?`、`speed?` | 整篇念一个 UTF-8 文本文件 |

首次调用约 15–20 秒（加载模型），之后热调约 3 秒。

## 子命令

```powershell
# 克隆（默认会自动注册 MCP）
voice_clone.py clone --audio <文件> --id <id> [--name 中文名] [--text "原文"] [--no-sep] [--no-asr] [--no-register]

# 单独自检
voice_clone.py verify <id> [--say "念这句"]

# 只注册/检查 MCP
voice_clone.py register
```

## 环境变量

| 变量 | 默认 | 作用 |
|---|---|---|
| `VOICE_PYTHON` | `D:\venvs\cosyvoice\Scripts\python.exe` | 跑模型和依赖的解释器 |
| `VOICE_LIBRARY_DIR` | `<skill>/runtime/voices` | 音色库存哪 |
| `VOICE_MCP_DIR` | `<skill>/runtime/mcp` | 语音 MCP server 目录 |
| `COSYVOICE_MODEL_DIR` | 自动探测 | CosyVoice2-0.5B 模型目录 |
| `COSYVOICE_CODE_DIR` | 自动探测 | CosyVoice 代码目录 |
| `FFMPEG_PATH` / `FFPROBE_PATH` | `%USERPROFILE%\AppData\Roaming\npm\` | ffmpeg 工具 |
| `NODE_PATH` | `D:\Program Files\nodejs\node.exe` | 跑 MCP server 的 node |
| `VOICE_ASR_MODEL` | `small` | faster-whisper 模型名 |
| `VOICE_MAX_PROMPT_CHARS` | `40` | 参考音文本字数上限，超过会泄漏参考音内容 |

## 更多

- `references/setup.md` —— 首次装依赖、版本钉死的完整命令
- `references/troubleshooting.md` —— 症状 → 原因 → 处置（乱码、时长离谱、注册不上等）