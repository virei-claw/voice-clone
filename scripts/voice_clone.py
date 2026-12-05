#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""从一段音频克隆音色，并让 agent 通过 MCP 调用它。

三个子命令：

  clone     一段音频（录音/视频/带 BGM 的片段）-> 音色档案
  register  把语音 MCP 注册到 Codex / Claude Code / Claude Desktop（幂等）
  verify    合成一句并用 ASR 回读，确认音色可用

全部在本机跑，不联网（模型和依赖都已装好）。用 CosyVoice 的解释器执行：

  D:\\venvs\\cosyvoice\\Scripts\\python.exe voice_clone.py clone --audio 我的录音.wav --id myvoice

环境变量（都有本机默认值）：
  VOICE_PYTHON      CosyVoice 解释器路径
  VOICE_LIBRARY_DIR 音色库存放哪（默认 <skill>\\runtime\\voices）
  VOICE_MCP_DIR     语音 MCP server 目录（默认 <skill>\\runtime\\mcp）
  COSYVOICE_MODEL_DIR / COSYVOICE_CODE_DIR  由 runtime\\tts.py 认（能自动探测）
"""
import argparse
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL_ROOT = os.path.dirname(HERE)

RUNTIME_DIR = os.path.join(SKILL_ROOT, "runtime")


def _default_paths():
    """默认值全部落在 skill 自带的 runtime/ 里，可用环境变量覆盖。

    runtime/ 里是本仓库的运行时代码：tts.py（音色库实现）+ mcp/（语音 MCP server）。
    音色库目录 runtime/voices/ 保持为空（不提交参考音），第一次 clone 时自动创建。
    """
    home = os.path.expandvars(r"%USERPROFILE%")
    npm_bin = os.path.join(home, "AppData", "Roaming", "npm")
    return {
        "VOICE_PYTHON": os.environ.get("VOICE_PYTHON",
            r"D:\venvs\cosyvoice\Scripts\python.exe"),
        "VOICE_LIBRARY_DIR": os.environ.get("VOICE_LIBRARY_DIR",
            os.path.join(RUNTIME_DIR, "voices")),
        "VOICE_MCP_DIR": os.environ.get("VOICE_MCP_DIR",
            os.path.join(RUNTIME_DIR, "mcp")),
        "FFMPEG_PATH": os.environ.get("FFMPEG_PATH",
            os.path.join(npm_bin, "ffmpeg.exe")),
        "FFPROBE_PATH": os.environ.get("FFPROBE_PATH",
            os.path.join(npm_bin, "ffprobe.exe")),
        "NODE_PATH": os.environ.get("NODE_PATH", r"D:\Program Files\nodejs\node.exe"),
    }


_CFG = _default_paths()
PYTHON = _CFG["VOICE_PYTHON"]
LIBRARY_DIR = _CFG["VOICE_LIBRARY_DIR"]
MCP_DIR = _CFG["VOICE_MCP_DIR"]
RUNTIME = RUNTIME_DIR
FFMPEG = _CFG["FFMPEG_PATH"]
FFPROBE = _CFG["FFPROBE_PATH"]
NODE = _CFG["NODE_PATH"]

REF_SR = 16000          # CosyVoice2 参考音要求
REF_MIN_SEC = 3.0       # 短于此值音色不稳
REF_MAX_SEC = 10.0      # CosyVoice2 硬限制 30s，这里留余量
# 参考音的**文本长度**上限。实测：prompt 文本超过 ~40 个汉字时，
# CosyVoice2 会在合成结果开头**泄漏参考音的内容**（先念一段参考音再念目标）。
# 与目标文本长度无关，只看 prompt 自己多长。40 字是实测安全线。
MAX_PROMPT_CHARS = int(os.environ.get("VOICE_MAX_PROMPT_CHARS", "40"))
ASR_MODEL = os.environ.get("VOICE_ASR_MODEL", "small")


def to_simplified(text):
    """faster-whisper 有时把中文输出成繁体；CosyVoice2 的 LLM 按简体训练，转一下更稳。"""
    if not text:
        return text
    try:
        from opencc import OpenCC
        return OpenCC("t2s").convert(text)
    except Exception:
        return text


def log(msg):
    print(msg, flush=True)


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", **kw)


def need(path, what):
    if not os.path.exists(path):
        raise SystemExit("找不到%s：%s" % (what, path))


# --------------------------------------------------------------------------
# 媒体处理
# --------------------------------------------------------------------------

def extract_audio(src, dst_44k):
    """从任意媒体（录音/视频）抽音轨，44.1k 立体声（Demucs 吃这个）。"""
    need(FFMPEG, "ffmpeg")
    r = run([FFMPEG, "-y", "-v", "error", "-i", src,
             "-vn", "-ac", "2", "-ar", "44100", "-c:a", "pcm_s16le", dst_44k])
    if r.returncode != 0 or not os.path.exists(dst_44k):
        raise SystemExit("抽音轨失败：\n%s" % (r.stderr or r.stdout))
    return dst_44k


def separate_vocals(src_44k, workdir):
    """Demucs 分离人声，返回 vocals.wav 路径；失败则返回 None。"""
    try:
        import demucs  # noqa: F401
    except Exception:
        log("  [分离] 没装 demucs，跳过背景音乐分离")
        return None
    outdir = os.path.join(workdir, "sep")
    log("  [分离] Demucs htdemucs 分离人声（首次可能要下载权重）…")
    r = run([PYTHON, "-m", "demucs", "--two-stems=vocals", "-n", "htdemucs",
             "--out", outdir, src_44k])
    name = os.path.splitext(os.path.basename(src_44k))[0]
    cand = os.path.join(outdir, "htdemucs", name, "vocals.wav")
    if os.path.exists(cand):
        return cand
    log("  [分离] 没有产出 vocals.wav（Demucs 未装或权重下载失败），改用原始音轨")
    if r.stderr:
        log("        " + r.stderr.strip().splitlines()[-1][:160])
    return None


def to_16k_mono(src, dst):
    r = run([FFMPEG, "-y", "-v", "error", "-i", src, "-ac", "1", "-ar", str(REF_SR),
             "-c:a", "pcm_s16le", dst])
    if r.returncode != 0 or not os.path.exists(dst):
        raise SystemExit("转 16k 单声道失败：\n%s" % (r.stderr or r.stdout))
    return dst


def duration_of(path):
    r = run([FFPROBE, "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", path])
    try:
        return float(r.stdout.strip())
    except Exception:
        return 0.0


# --------------------------------------------------------------------------
# ASR（参考音原文）
# --------------------------------------------------------------------------

def transcribe(wav_16k, model_name=ASR_MODEL):
    """返回 [(start, end, text)]；没有 ASR 则返回 None。"""
    try:
        import numpy as np
        import soundfile as sf
        from faster_whisper import WhisperModel
    except Exception as e:
        log("  [转写] 缺少 faster-whisper（%s），跳过自动转写" % e)
        return None
    log("  [转写] faster-whisper %s 转写参考音原文…" % model_name)
    data, sr = sf.read(wav_16k, dtype="float32")
    if data.ndim > 1:
        data = data.mean(axis=1)
    try:
        model = WhisperModel(model_name, device="cuda", compute_type="float16")
    except Exception:
        model = WhisperModel(model_name, device="cpu", compute_type="int8")
    segs, _ = model.transcribe(data, language="zh", beam_size=5,
                               condition_on_previous_text=False, vad_filter=False)
    out = [(float(s.start), float(s.end), s.text.strip()) for s in segs]
    if out:
        log("        " + "".join(t for _, _, t in out)[:120])
    return out


# --------------------------------------------------------------------------
# 参考音裁剪
# --------------------------------------------------------------------------


def energy_span(wav_path):
    """能量 VAD 找语音区间（没有 ASR 分段时的兜底）。"""
    import numpy as np
    import soundfile as sf
    data, sr = sf.read(wav_path, dtype="float32")
    if data.ndim > 1:
        data = data.mean(axis=1)
    hop = max(1, int(sr * 0.02))
    frames = len(data) // hop
    if frames < 5:
        return 0.0, len(data) / sr
    rms = np.array([float(np.sqrt(np.mean(data[i * hop:(i + 1) * hop] ** 2)))
                    for i in range(frames)])
    thr = max(float(rms.max()) * 0.08, 0.004)
    voiced = np.nonzero(rms > thr)[0]
    if len(voiced) == 0:
        return 0.0, len(data) / sr
    return voiced[0] * hop / sr, (voiced[-1] + 1) * hop / sr


def choose_span_by_chars(segments, total_sec):
    """按**文本字数**挑参考音区间。

    为什么不按时长：实测 CosyVoice2 泄漏与否只取决于 prompt 文本有多长
    （~40 个汉字是安全线），跟目标文本长度无关。中文语速差异大，
    按字数比按秒数准。
    """
    s = segments[0][0]
    cnt = 0
    prev_end = None
    for a, b, t in segments:
        n = len(t.strip())
        if cnt + n > MAX_PROMPT_CHARS and prev_end is not None:
            break          # 这一段会让总数超标，停在上一段末尾
        cnt += n
        prev_end = b
        if cnt >= MAX_PROMPT_CHARS:
            break
    e = min(prev_end if prev_end is not None else segments[-1][1], total_sec)
    how = "ASR 分段累计 %d 字" % cnt
    if e - s > REF_MAX_SEC:
        mid = (s + e) / 2.0
        s, e = max(0.0, mid - REF_MAX_SEC / 2), min(total_sec, mid + REF_MAX_SEC / 2)
        how += "（超 %.0fs，取中间）" % REF_MAX_SEC
    return max(0.0, s), e, how


def text_for_span(segments, s, e):
    """取落在 [s,e] 内的文本，拼成 prompt。"""
    if not segments:
        return ""
    parts = []
    for a, b, t in segments:
        if b > s and a < e:
            parts.append(t.strip())
    return "".join(parts).strip()


# --------------------------------------------------------------------------
# clone
# --------------------------------------------------------------------------

def cmd_clone(args):
    import numpy as np
    import soundfile as sf

    need(PYTHON, "CosyVoice 解释器")
    need(args.audio, "输入音频")
    need(os.path.join(RUNTIME, "tts.py"), "runtime/tts.py（音色库实现）")

    voice_id = args.id
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", voice_id):
        raise SystemExit("--id 只能用字母数字下划线连字符（它会当目录名和 MCP 里的音色 id）")

    workdir = tempfile.mkdtemp(prefix="voice_clone_")
    try:
        log("[1/6] 抽音轨")
        src44 = extract_audio(args.audio, os.path.join(workdir, "src44.wav"))
        total = duration_of(src44)
        log("      时长 %.1fs" % total)
        if total > 600:
            raise SystemExit("音频超过 10 分钟，请先裁出要克隆的那一段")

        log("[2/6] 分离背景音乐")
        vocals = None
        if not args.no_sep:
            vocals = separate_vocals(src44, workdir)
        speech_src = vocals or src44
        wav16 = to_16k_mono(speech_src, os.path.join(workdir, "speech16.wav"))

        # 有没有 BGM：分离后人声占原始音轨的能量比例
        if vocals:
            import numpy as np
            a_v, _ = sf.read(wav16, dtype="float32")
            a_o, _ = sf.read(to_16k_mono(src44, os.path.join(workdir, "orig16.wav")), dtype="float32")
            n = min(len(a_v), len(a_o))
            e_v = float(np.mean(a_v[:n] ** 2))
            e_o = float(np.mean(a_o[:n] ** 2))
            ratio = (e_v / e_o) ** 0.5 if e_o > 0 else 1.0
            log("      分离后人声能量约为原始的 %.0f%%（%s）"
                % (ratio * 100, "有背景音乐，已剥离" if ratio < 0.9 else "原本就干净，分离影响不大"))
            if ratio < 0.35:
                log("      [警告] 人声能量损失较多，分离可能过头了，可用 --no-sep 跳过分离重试")

        log("[3/6] 转写参考音原文")
        segments = None
        if not args.no_asr:
            segments = transcribe(wav16)
        prompt_text = to_simplified((args.text or "").strip())
        if not prompt_text and segments:
            prompt_text = to_simplified("".join(t for _, _, t in segments).strip())
        if not prompt_text:
            raise SystemExit(
                "拿不到参考音的原文。零样本克隆必须知道它说了什么：\n"
                "  用 --text \"这里说的话\" 手工指定，或去掉 --no-asr 让机器转写。")

        log("[4/6] 选参考音片段")
        speech16 = os.path.join(workdir, "speech16.wav")
        sp_total = duration_of(speech16)
        if segments:
            s, e, how = choose_span_by_chars(segments, sp_total)
        else:
            s, e = energy_span(speech16)
            how = "能量 VAD"
            if e - s > REF_MAX_SEC:
                mid = (s + e) / 2.0
                s, e = max(0.0, mid - REF_MAX_SEC / 2), min(sp_total, mid + REF_MAX_SEC / 2)
                how += "（太长，取中间 %.0fs）" % REF_MAX_SEC
        if e - s < REF_MIN_SEC:
            raise SystemExit("可用语音只有 %.1fs（< %.0fs），音色会不稳；请换一段更长的录音"
                             % (e - s, REF_MIN_SEC))
        log("      %.2fs ~ %.2fs（%.1fs，%s）" % (s, e, e - s, how))

        # prompt 必须与参考音内容对应
        if not args.text and segments:
            sliced = to_simplified(text_for_span(segments, s, e))
            if sliced:
                prompt_text = sliced

        log("[5/6] 写音色档案")
        vdir = os.path.join(LIBRARY_DIR, voice_id)
        os.makedirs(vdir, exist_ok=True)
        import numpy as np
        data, sr = sf.read(speech16, dtype="float32")
        if data.ndim > 1:
            data = data.mean(axis=1)
        ref = data[int(s * sr):int(e * sr)]
        sf.write(os.path.join(vdir, "ref.wav"), ref, sr, subtype="PCM_16")
        # 留一份完整干净人声，方便以后换参考音切片
        sf.write(os.path.join(vdir, "source_vocals.wav"), data, sr, subtype="PCM_16")
        with open(os.path.join(vdir, "prompt.txt"), "w", encoding="utf-8") as f:
            f.write(prompt_text)
        meta = {
            "name": args.name or voice_id,
            "model": "CosyVoice2-0.5B (zero-shot)",
            "source": os.path.abspath(args.audio),
            "ref_seconds": round(len(ref) / sr, 2),
            "note": "ref.wav 由 voice-clone skill 生成" + ("，已去背景音乐" if vocals else ""),
        }
        with open(os.path.join(vdir, "meta.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        log("      %s" % vdir)
        log("      原文：%s" % (prompt_text[:80] + ("…" if len(prompt_text) > 80 else "")))

        log("[6/6] 自检")
        ok = verify_voice(voice_id, args.say, quiet=False)

        log("")
        log("音色 id：**%s**（中文名：%s）" % (voice_id, meta["name"]))
        if not args.no_register:
            log("")
            log("注册 MCP：")
            cmd_register(args)
        else:
            log("")
            log("下一步：运行 `voice_clone.py register` 把语音 MCP 注册到 Codex / Claude。")
        if not ok:
            log("")
            log("[注意] 自检没通过，先别拿去配音，看上面的 ASR 回读。")
        return 0 if ok else 1
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


# --------------------------------------------------------------------------
# verify
# --------------------------------------------------------------------------

def _ngrams(s, n=4):
    s = "".join(ch for ch in (s or "") if ch.isalnum())
    return {s[i:i + n] for i in range(max(0, len(s) - n + 1))}


def detect_leak(heard, prompt, target):
    """回读里是否混进了参考音独有的内容。"""
    if not heard or not prompt:
        return False
    only_prompt = _ngrams(prompt) - _ngrams(target)
    if not only_prompt:
        return False
    return bool(_ngrams(heard) & only_prompt)


def verify_voice(voice_id, say=None, quiet=False):
    """合成一句并用 ASR 回读，确认音色真的能用。"""
    sys.path.insert(0, RUNTIME)
    import tts
    if not tts.available():
        if not quiet:
            log("      [自检] CosyVoice2 模型不可用：%s" % tts.MODEL_DIR)
        return False
    say = say or "同学们好，我是你的老师，今天我们一起来做一道很有意思的题。"
    try:
        wav = tts.synthesize(say, voice_id=voice_id)
    except Exception as e:
        if not quiet:
            log("      [自检] 合成失败：%s: %s" % (type(e).__name__, e))
        return False
    tmp = tempfile.mkdtemp(prefix="voice_verify_")
    try:
        p = os.path.join(tmp, "v.wav")
        with open(p, "wb") as f:
            f.write(wav)
        secs = len(wav) / 2.0 / 24000.0
        heard = ""
        try:
            import numpy as np
            import soundfile as sf
            from faster_whisper import WhisperModel
            a, _ = sf.read(p, dtype="float32")
            if a.ndim > 1:
                a = a.mean(axis=1)
            model = WhisperModel(ASR_MODEL, device="cuda", compute_type="float16")
            segs, _ = model.transcribe(a, language="zh", beam_size=5,
                                       condition_on_previous_text=False, vad_filter=False)
            heard = "".join(s.text.strip() for s in segs)
        except Exception as e:
            heard = "(ASR 不可用：%s)" % e
        if not quiet:
            log("      合成 %.2fs / %d 字" % (secs, len(say)))
            log("      ASR 回读：%s" % heard[:120])
        # 内容对得上就算过（不苛求逐字一致，TTS 有语调差异）
        key = [c for c in say if c.strip() and c not in "，。？！、：；“”"]
        hit = sum(1 for c in key[:12] if c in heard) if heard else 0
        ok = bool(heard) and hit >= max(2, len(key[:12]) * 0.5)

        # 泄漏检测：合成结果开头混进了参考音的内容。
        # 判据：回读里出现了 prompt 独有（目标文本没有）的 4-gram。
        prompt_txt = ""
        pfile = os.path.join(LIBRARY_DIR, voice_id, "prompt.txt")
        if os.path.exists(pfile):
            prompt_txt = open(pfile, encoding="utf-8").read().strip()
        leaked = detect_leak(heard, prompt_txt, say)
        if leaked:
            ok = False
        if not quiet:
            log("      判定：%s" % ("通过" if ok else
                  ("不通过（合成结果混进了参考音的内容，参考音太长）" if leaked
                   else "不通过（回读与原文差太多）")))
        return ok
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def cmd_verify(args):
    vdir = os.path.join(LIBRARY_DIR, args.id)
    need(vdir, "音色 %s" % args.id)
    log("音色 %s：" % args.id)
    return 0 if verify_voice(args.id, args.say) else 1


# --------------------------------------------------------------------------
# register（让 agent 能通过 MCP 调用）
# --------------------------------------------------------------------------

def mcp_server_cmd():
    need(os.path.join(MCP_DIR, "server.mjs"), "语音 MCP server（VOICE_MCP_DIR）")
    need(NODE, "node")
    return [NODE, os.path.join(MCP_DIR, "server.mjs")]


def cmd_register(args):
    cmd = mcp_server_cmd()
    print("MCP server：%s" % " ".join(cmd))
    print("")

    target = cmd[1]

    def ensure(label, get_cmd, remove_cmd, add_cmd):
        """已注册且路径一致 -> 跳过；路径变了 -> 删了重加。"""
        r = run(get_cmd)
        if r.returncode == 0:
            if target.lower() in (r.stdout + r.stderr).lower():
                print("      已注册（路径一致）")
                return
            print("      已注册但路径变了，更新中…")
            run(remove_cmd)
        r = run(add_cmd)
        out = (r.stdout.strip() or r.stderr.strip())[:200]
        print("      " + (out if out else "已注册"))

    # Codex（官方 CLI 写 config.toml，别手改）
    print("[Codex]")
    ensure("codex",
           ["codex", "mcp", "get", "voice-mcp"],
           ["codex", "mcp", "remove", "voice-mcp"],
           ["codex", "mcp", "add", "voice-mcp", "--"] + cmd)

    # Claude Code
    print("[Claude Code]")
    ensure("claude",
           ["claude", "mcp", "get", "voice-mcp"],
           ["claude", "mcp", "remove", "--scope", "user", "voice-mcp"],
           ["claude", "mcp", "add", "--scope", "user", "voice-mcp", "--"] + cmd)

    # Claude Desktop（Store 版 3p 模式）
    print("[Claude Desktop]")
    cfg = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Claude-3p",
                        "claude_desktop_config.json")
    if os.path.exists(cfg):
        try:
            with open(cfg, encoding="utf-8") as f:
                j = json.load(f)
        except Exception as e:
            j = {}
            print("      配置读不出来（%s），跳过" % e)
        cur = (j.get("mcpServers") or {}).get("voice-mcp")
        if cur and target.lower() in json.dumps(cur).lower():
            print("      已注册（路径一致）")
        elif cur:
            j["mcpServers"]["voice-mcp"] = {
                "command": cmd[0], "args": cmd[1:], "env": {}
            }
            with open(cfg, "w", encoding="utf-8") as f:
                json.dump(j, f, ensure_ascii=False, indent=2)
            print("      已注册但路径变了，已更新 %s" % cfg)
            print("      注意：需要重启 Claude Desktop 才生效")
        else:
            bak = cfg + ".bak"
            shutil.copyfile(cfg, bak)
            j.setdefault("mcpServers", {})["voice-mcp"] = {
                "command": cmd[0], "args": cmd[1:], "env": {}
            }
            with open(cfg, "w", encoding="utf-8") as f:
                json.dump(j, f, ensure_ascii=False, indent=2)
            print("      已写入 %s（原文件备份为 %s）" % (cfg, os.path.basename(bak)))
            print("      注意：需要重启 Claude Desktop 才生效")
    else:
        print("      没找到 %s（Claude Desktop 未装或不是 3p 模式），跳过" % cfg)

    print("")
    print("验证：")
    r = run(["codex", "mcp", "get", "voice-mcp"])
    print("  codex   : %s" % ("ok" if r.returncode == 0 else "未注册"))
    r = run(["claude", "mcp", "get", "voice-mcp"])
    print("  claude  : %s" % ("ok" if r.returncode == 0 else "未注册"))
    return 0


# --------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(
        description="从一段音频克隆音色，并注册语音 MCP 供 agent 调用",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("clone", help="音频 -> 音色档案")
    c.add_argument("--audio", required=True, help="输入音频/视频")
    c.add_argument("--id", required=True, help="音色 id（字母数字下划线连字符）")
    c.add_argument("--name", default=None, help="中文名，默认用 id")
    c.add_argument("--text", default=None, help="参考音里说的话（不给就自动转写）")
    c.add_argument("--say", default=None, help="自检时念的句子")
    c.add_argument("--no-sep", action="store_true", help="跳过人声分离（原音本来就干净时用）")
    c.add_argument("--no-asr", action="store_true", help="跳过自动转写（必须配 --text）")
    c.add_argument("--no-register", action="store_true", help="克隆后不自动注册 MCP")
    c.set_defaults(func=cmd_clone)

    v = sub.add_parser("verify", help="合成 + ASR 回读，确认音色可用")
    v.add_argument("id", help="音色 id")
    v.add_argument("--say", default=None, help="念的句子")
    v.set_defaults(func=cmd_verify)

    g = sub.add_parser("register", help="把语音 MCP 注册到 Codex / Claude")
    g.set_defaults(func=cmd_register)

    args = ap.parse_args()
    sys.exit(args.func(args) or 0)


if __name__ == "__main__":
    main()