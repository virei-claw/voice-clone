# voice-clone

把一段录音变成可复用的音色，再让 agent（Claude / Codex 等）通过 MCP 直接用这个音色念稿子。

**全程本地，不联网。** 克隆用 CosyVoice2-0.5B 零样本，背景音乐用 Demucs 剥掉，参考音原文用 faster-whisper 转写。

```powershell
D:\venvs\cosyvoice\Scripts\python.exe scripts\voice_clone.py clone `
    --audio C:\path\我的录音.wav --id myvoice --name "我的音色"
```

跑完音色就在库里了，agent 可以直接调：

> 用 list_voices 看看有哪些音色，然后用 synthesize_speech 把「同学们好，今天我们一起来做一道很有意思的题」念成 mp3

---

## 仓库结构

```
voice-clone/
├── SKILL.md              给 agent 读的技能说明
├── scripts/
│   └── voice_clone.py    主程序：clone / verify / register
├── runtime/              运行时代码（自包含，clone 下来就能用）
│   ├── tts.py            音色库实现：建档 / 合成 / 列音色
│   ├── mcp/
│   │   ├── server.mjs    语音 MCP server（手写 stdio JSON-RPC，零 npm 依赖）
│   │   ├── worker.py     常驻 worker，CosyVoice2 只加载一次
│   │   ├── probe.mjs     自检脚本
│   │   └── README.md     MCP 侧说明（工具、注册、踩坑）
│   └── voices/           音色库（**不进仓库**：参考音是真人声音）
└── references/           安装与排查
```

## 它做了什么

| 步骤 | 做什么 | 为什么 |
|---|---|---|
| 抽音轨 | 任意媒体（录音 / 视频 / 带 BGM 的片段）→ 44.1k 立体声 | Demucs 要这个格式 |
| 分离人声 | Demucs `htdemucs --two-stems=vocals` | **背景音乐会直接污染音色** |
| 转写原文 | faster-whisper 出带时间戳的分段 | 零样本克隆必须知道参考音说了什么 |
| 选片段 | 按 ASR 分段累计到 **≤40 字**（整段边界） | 超过 40 字会**泄漏参考音内容** |
| 写档案 | `voices/<id>/{ref.wav, prompt.txt, meta.json, source_vocals.wav}` | `ref.wav` 16k 单声道；`prompt.txt` 与之逐句对应 |
| 自检 | 合成一句 + ASR 回读比对 | 「没报错」不等于能用 |
| 注册 MCP | Codex / Claude Code / Claude Desktop | 注册后 agent 才能调 |

`clone` 默认最后会自动注册 MCP。也可以单独跑 `register`。

---

## 三个子命令

```powershell
voice_clone.py clone --audio <文件> --id <id> [--name 中文名] [--text "原文"]
                    [--no-sep] [--no-asr] [--no-register]
voice_clone.py verify <id> [--say "念这句"]
voice_clone.py register
```

---

## MCP 工具

| 工具 | 参数 | 作用 |
|---|---|---|
| `list_voices` | — | 列出所有音色 |
| `synthesize_speech` | `text`、`voice?`、`out_path?`、`format?`(wav/mp3)、`speed?` | 念一段文字 |
| `synthesize_file` | `file_path`、`voice?`、`out_path?`、`format?`、`speed?` | 整篇念一个 UTF-8 文本文件 |

新音色建完**不用重启 MCP**——`list_voices` 运行时扫目录。首次调用约 15–20 秒（加载模型），之后热调约 3 秒。

---

## 硬约束

这几条都是实际踩出来的，绕过它们的表现都是「不报错但结果是乱码」：

**1. `transformers` 必须是 4.51.3。**
CosyVoice2 的 Qwen2 解码逻辑按 4.51 写的。装成 5.x **不报错，只是静默产出乱码**——
特征是**输出时长离谱**：22 个字念出 18.4 秒，内容完全不通顺。
连带 `tokenizers 0.21.x`、`huggingface_hub <1.0`、`diffusers 0.29.0`（新版 diffusers 要 hfh≥1.32，与前一条冲突）。

**2. 参考音要传文件路径，不能传张量。**
CosyVoice 的 `load_wav()` 收到张量会直接返回、**不做重采样**，prompt mel 按 16k 算而模型要 24k。

**3. 参考音文本必须 ≤ 40 个汉字。** 最容易踩、最难发现的坑：
prompt 一长，CosyVoice2 会在合成结果**开头把参考音的内容先念出来**。
实测 40 字以内干净、47 字轻微残留、54 字以上明显泄漏；**与目标文本长度无关**。
参考音**时长**不是判据——慢速说话的 9 秒 / 32 字照样干净。脚本按字数自动裁剪并检测泄漏。

**4. `prompt.txt` 必须与 `ref.wav` 的内容一致。**
零样本克隆靠它把文本和语音对齐。脚本默认自动转写并按时间戳裁出对应文本。

**5. 参考音 16 kHz 单声道、3–10 秒。** CosyVoice2 硬性要求 ≤30 秒。

**6. ASR 只能用本地已缓存的模型**（很多网络环境访问不了 huggingface.co）。

**7. ASR 有时输出繁体。** CosyVoice2 的 LLM 按简体训练，脚本用 opencc 转简体。

完整安装见 [`references/setup.md`](references/setup.md)，症状排查见 [`references/troubleshooting.md`](references/troubleshooting.md)。

---

## 环境变量

| 变量 | 默认 | 作用 |
|---|---|---|
| `VOICE_PYTHON` | `D:\venvs\cosyvoice\Scripts\python.exe` | 跑模型和依赖的解释器 |
| `VOICE_LIBRARY_DIR` | `<skill>/runtime/voices` | 音色库存哪 |
| `VOICE_MCP_DIR` | `<skill>/runtime/mcp` | 语音 MCP server 目录 |
| `FFMPEG_PATH` / `FFPROBE_PATH` | `%USERPROFILE%\AppData\Roaming\npm\` | ffmpeg 工具 |
| `NODE_PATH` | `D:\Program Files\nodejs\node.exe` | 跑 MCP server 的 node |
| `VOICE_ASR_MODEL` | `small` | faster-whisper 模型名 |
| `VOICE_MAX_PROMPT_CHARS` | `40` | 参考音文本字数上限，超过会泄漏参考音内容 |

---

## 依赖

代码全部在本仓库里（`runtime/`），**clone 下来装好依赖就能用**。仓库外只有两样：

| 东西 | 怎么装 | 大小 |
|---|---|---|
| CosyVoice2-0.5B 模型 | `modelscope` 或 HuggingFace（见 `references/setup.md`） | ~3 GB |
| Python 依赖 | `pip install`，**版本必须钉死**（见下） | ~2 GB |

必需的第三方包：`demucs`、`faster-whisper`、`opencc-python-reimplemented`。

> ⚠️ `transformers` 必须 **4.51.3**。装成 5.x 不会报错，只会静默产出乱码。详见下面「硬约束」。

## 安装

```bash
git clone https://github.com/virei-claw/voice-clone.git
```

然后照着 [`references/setup.md`](references/setup.md) 走一遍（约 20 分钟，主要耗在下载模型和依赖）。
装完把 skill 目录放进你的 skills 根目录（Codex 是 `~/.codex/skills/`，Claude 是 `~/.claude/skills/`），
再跑一次注册：

```powershell
python scripts\voice_clone.py register
```

它会把语音 MCP 注册到 Codex / Claude Code / Claude Desktop，**路径不对会自动更新**。

---

## License

MIT