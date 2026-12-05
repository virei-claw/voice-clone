# 首次安装

## 1. 模型与代码

```powershell
# 模型（约 3 GB，国内直连可用）
python tools\fetch_cosyvoice.py            # -> D:\models\CosyVoice2-0.5B
# 代码
git clone https://github.com/FunAudioLLM/CosyVoice.git D:\models\cosyvoice-code
```

模型也可以从 ModelScope 拉（`iic/CosyVoice2-0.5B`），国内更稳。

## 2. 解释器

用一个**独立 venv** 装 CosyVoice2，别污染系统 Python：

```powershell
python -m venv D:\venvs\cosyvoice
D:\venvs\cosyvoice\Scripts\python.exe -m pip install -r D:\models\cosyvoice-code\requirements.txt
```

requirements 里的 `torch==2.3.1` 只适合老显卡。**Blackwell（如 RTX 5060 / 50 系）必须用 cu128
以上的 torch**，否则 CUDA 不可用或算错：

```powershell
D:\venvs\cosyvoice\Scripts\python.exe -m pip install torch==2.9.1 --index-url https://download.pytorch.org/whl/cu128
```

## 3. 版本钉死（重要）

CosyVoice2 要求 `transformers==4.51.3`。装新了不会报错，只会**静默产出乱码**：

| 包 | 版本 | 为什么 |
|---|---|---|
| transformers | 4.51.3 | Qwen2 解码逻辑按 4.51 写的；5.x 内部实现变了，LLM 吐垃圾 token |
| tokenizers | 0.21.x | transformers 4.51 的上限 |
| huggingface_hub | <1.0 | transformers 4.51 要求；0.35.x 可用 |
| diffusers | 0.29.0 | Matcha-TTS 只要 `diffusers.models.activations`，但新版 diffusers 要 hfh≥1.32，和上一行冲突 |

```powershell
D:\venvs\cosyvoice\Scripts\python.exe -m pip install `
    "transformers==4.51.3" "tokenizers==0.21.4" "huggingface_hub==0.35.3" "diffusers==0.29.0"
```

## 4. 本 skill 需要的额外依赖

```powershell
D:\venvs\cosyvoice\Scripts\python.exe -m pip install demucs faster-whisper opencc-python-reimplemented
```

- **demucs** —— 剥背景音乐（权重自动下到 `~/.cache/torch/hub/checkpoints/`）
- **faster-whisper** —— 转写参考音原文
- **opencc-python-reimplemented** —— 把 ASR 输出的繁体转简体（CosyVoice2 的 LLM 按简体训练；
  没装也能跑，只是对齐稍差）

装完确认钉死的版本没被动：

```powershell
D:\venvs\cosyvoice\Scripts\python.exe -c "import transformers,huggingface_hub,diffusers,tokenizers;print(transformers.__version__,huggingface_hub.__version__,diffusers.__version__,tokenizers.__version__)"
# 期望：4.51.3 0.35.3 0.29.0 0.21.4
```

## 5. 音色库与 MCP server

本 skill **不自带**这两个，它们是复用现成资产：

| 东西 | 默认位置 | 作用 |
|---|---|---|
| 音色库 | `D:\codexProjects\digitalPerson\voices\` | 每个音色一个目录：`ref.wav` + `prompt.txt` + `meta.json` |
| 音色库实现 | `D:\codexProjects\digitalPerson\tts.py` | 建档 / 合成 / 列音色 |
| 语音 MCP server | `D:\codexProjects\voice-mcp\` | `server.mjs` + `worker.py`，动态扫音色库 |

`voice-mcp` 的 `server.mjs` 用手写 stdio JSON-RPC（零 npm 依赖），`worker.py` 是常驻进程，
CosyVoice2 只加载一次。新音色建完**不用重启 MCP**——`list_voices` 是运行时扫目录的。

## 6. ffmpeg

要能抽音轨和转格式。Windows 上 npm 装最省事：

```powershell
npm install -g ffmpeg-static
```

或在 PATH 里放 ffmpeg / ffprobe，并用 `FFMPEG_PATH` / `FFPROBE_PATH` 指过去。

## 7. 冒烟测试

```powershell
D:\venvs\cosyvoice\Scripts\python.exe <skill>\scripts\voice_clone.py verify <已有音色id>
```

能合成并回读正确就说明整条链是通的。