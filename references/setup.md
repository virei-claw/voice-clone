# 首次安装

克隆之后按顺序走一遍，约 20 分钟（主要耗在下载模型和 pip 依赖）。

## 1. 拿到代码，放进 skills 目录

```bash
git clone https://github.com/virei-claw/voice-clone.git
```

放到你的 skills 根目录（Codex 是 `~/.codex/skills/`，Claude 是 `~/.claude/skills/`）。
下文用 `<skill>` 指这个目录。

## 2. 模型与 CosyVoice 代码

```powershell
# 模型（约 3 GB）
pip install modelscope
python -c "from modelscope.hub.snapshot_download import snapshot_download; snapshot_download('iic/CosyVoice2-0.5B', local_dir=r'D:\models\CosyVoice2-0.5B')"

# 代码
git clone https://github.com/FunAudioLLM/CosyVoice.git D:\models\cosyvoice-code
```

模型也可以从 HuggingFace 下。**路径不用非得是这两个**——找不到时会自动探测
`%USERPROFILE%\models\` 等常见位置，也可以用 `COSYVOICE_MODEL_DIR` / `COSYVOICE_CODE_DIR` 指定。

## 3. 解释器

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

## 4. 版本钉死（重要）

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

## 5. 本 skill 需要的额外依赖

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

## 6. ffmpeg

要能抽音轨和转格式。Windows 上 npm 装最省事：

```powershell
npm install -g ffmpeg-static
```

或在 PATH 里放 ffmpeg / ffprobe，并用 `FFMPEG_PATH` / `FFPROBE_PATH` 指过去。

## 7. 音色库

音色库在 `<skill>/runtime/voices/`，**仓库里是空的**（参考音是真人声音，不进仓库）。
第一次 clone 时会自动创建。

想放到别处（比如多个项目共用一个音色库）：

```powershell
$env:VOICE_LIBRARY_DIR = "D:\my-voices"
```

每个音色一个目录：

```
<voices>/<id>/
├── ref.wav            参考音（16 kHz 单声道，已去背景音乐）
├── prompt.txt         参考音里说的话，零样本克隆靠它对齐
├── meta.json          中文名 / 来源
├── source_vocals.wav  更长的干净人声，想换参考音切片时用
└── preview.wav        试听
```

## 8. 注册 MCP

```powershell
D:\venvs\cosyvoice\Scripts\python.exe <skill>\scripts\voice_clone.py register
```

会把语音 MCP 注册到 Codex / Claude Code / Claude Desktop。
**路径不对会自动更新**（老版本指向别处时会先删后加）。

Codex 桌面端和 Claude Desktop 改完**要重启**才生效。

## 9. 冒烟测试

```powershell
D:\venvs\cosyvoice\Scripts\python.exe <skill>\scripts\voice_clone.py clone `
    --audio 你的录音.wav --id test --name "测试音色"
```

脚本会自己完成：抽音轨 → 剥背景音乐 → 转写原文 → 选片段 → 建档 → 合成 + ASR 回读自检。
最后打印「判定：通过」就是整条链通了。

> 注意 `clone` 默认最后会调 `register` 注册 MCP。只想建音色不注册就加 `--no-register`。
