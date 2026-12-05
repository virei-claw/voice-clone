# 排查

## 合成结果是乱码（一大段听不懂的字）

最常见。按顺序查：

1. **`transformers` 版本不对**（最可能）。必须是 4.51.3。症状特征：
   **输出时长离谱**——22 个字念出 18.4 秒，且内容完全不通顺。
   ```powershell
   D:\venvs\cosyvoice\Scripts\python.exe -c "import transformers;print(transformers.__version__)"
   ```
   升到 5.x 不会报错，只会静默产出乱码。

2. **参考音是以张量传给 CosyVoice 的**。CosyVoice 的 `load_wav()` 收到张量会直接返回、
   **不做重采样**，prompt mel 按 16k 算而模型要 24k。传**文件路径**才正确。

3. **参考音本身不干净**（压着背景音乐）。用 `--no-sep` 关掉分离再试一次对比；
   若关掉反而变好，说明分离过头了。

## 合成结果开头混进了参考音的内容

自检会直接报「合成结果混进了参考音的内容」。原因是 **prompt 文本太长**：
超过 ~40 个汉字时，CosyVoice2 会先念一段参考音再念目标。

- 与**目标**文本长度无关——目标 29 字和 57 字都会泄漏。
- 与参考音**时长**无关——9 秒 / 32 字的慢速说话是安全的。

修法：把参考音裁短（脚本按 `VOICE_MAX_PROMPT_CHARS` 自动裁），
或手工改 `voices/<id>/prompt.txt` 和 `ref.wav` 保持一致且不超过 40 字。

## 合成内容对，但音色不像本人

- **参考音太短**：低于 3 秒音色会飘。脚本已拦截，真遇到换更长的录音。
- **参考音含音乐**：没分离。跑一遍带 `--no-sep` 之外的默认路径。
- **prompt 与音频对不上**：`prompt.txt` 的文字必须和 `ref.wav` 里说的话一致。
  用 `--text` 手工指定一次对比。
- **prompt 里是 ASR 的错字**：影响不大（同音字读音相同），但如果错字导致分词差异明显，
  手工改 `voices/<id>/prompt.txt` 后重新合成。

## 克隆出的音色 "me" 之类的合成结果对，但念得像机器人

正常。合成音和克隆音不是一回事，合成音的韵律天花板就在那儿。

## 合成时长和预期差很多

- **太长（3 倍以上）**：多半是 transformers 版本问题（见上）。
- **太短**：可能被 CosyVoice 截断了。检查文本里有没有异常标点，或参考音里的对应位置。

## `clone` 卡在分离那一步

Demucs 第一次要下权重（`~/.cache/torch/hub/checkpoints/`，约 80 MB）。
若 huggingface.co 不通，权重走 `dl.fbaipublicfiles.com`——不通的话手动下载放到那个目录：

```powershell
curl.exe -L -o "$env:USERPROFILE\.cache\torch\hub\checkpoints\955717e8-8726e21a.th" `
    https://dl.fbaipublicfiles.com/demucs/hybrid_transformer/955717e8-8726e21a.th
```

急用可以 `--no-sep` 跳过分离（前提是录音本来就没背景音乐）。

## 转写返回空 / 很慢

- 本机 huggingface.co 不通，faster-whisper 只能用**本地已缓存**的模型。
  `small` 是现成的；换更大的要先确认能下载。
- 模型没缓存时会尝试联网，然后卡住。设 `HF_HUB_OFFLINE=1` 让它快速失败而不是干等。

## 合成成功但 `list_voices` 里看不到新音色

- 语音 MCP 的 `list_voices` 是运行时扫目录的，**不用重启 MCP**。
- 确认 `VOICE_LIBRARY_DIR` 和建档时用的是同一个目录。
- 确认目录结构是 `voices/<id>/ref.wav`（少了 `ref.wav` 会被标成 `has_ref: false`）。

## MCP 注册不上 / agent 看不到工具

- **Codex**：用 `codex mcp add`（会写 `~/.codex/config.toml`，**不要手改这个文件**）。
  桌面端**要重启**才生效。
- **Claude Code**：`claude mcp add --scope user`，立即生效。
- **Claude Desktop**：Store 版跑在 3p 模式，配置在
  `%LOCALAPPDATA%\Claude-3p\claude_desktop_config.json`；改完**要重启桌面端**。
- 跑 `voice_clone.py register` 会把三处都检查一遍并补齐缺的。

## 每次首调都很慢

首次约 15–20 秒是加载模型，之后热调约 3 秒。模型是**按需加载**的：
Codex 桌面端 / Claude 每个会话各起一个 MCP 实例，多开几个窗口就等于同时加载好几份
（每份约 1 GB 显存），所以默认不预热。想让首调更快就设 `VOICE_PREWARM=1`。

## 退出后 python worker 还赖着占显存

`server.mjs` 收到 stdin 关闭时会先给 worker 发 `shutdown` 再退出。
手工排查残留进程：

```powershell
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
  Where-Object { $_.CommandLine -like "*voice-mcp*" } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
```