# -*- coding: utf-8 -*-
"""常驻语音合成 worker。

模型（CosyVoice2-0.5B）只加载一次，之后按行收 JSON 命令、吐 JSON 结果，
避免每次合成都重载 25 秒。

stdin  每行一个 JSON 命令
stdout 每行一个 JSON 结果（**只有 JSON**，日志一律走 stderr）
stderr 日志

命令：
  {"cmd":"ping"}                                  -> {"ok":true}
  {"cmd":"warmup"}                                -> {"ok":true,"ready":true}
  {"cmd":"list_voices"}                           -> {"ok":true,"voices":[...]}
  {"cmd":"synthesize","text":"...","voice":"id","out":"C:/x.wav","speed":1.0}
                                                   -> {"ok":true,"path":"...","seconds":4.5}
  {"cmd":"shutdown"}                               -> {"ok":true} 然后退出
"""
import io, json, logging, os, subprocess, sys, threading, traceback

# stdout 留给 JSON，日志去 stderr
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace", line_buffering=True)
logging.basicConfig(stream=sys.stderr, level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")

# 音色库实现就在上一级 runtime/ 里（和本文件同仓库）
RUNTIME_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
npm_bin = os.path.join(os.path.expandvars(r"%USERPROFILE%"), "AppData", "Roaming", "npm")
FFMPEG = os.environ.get("FFMPEG_PATH", os.path.join(npm_bin, "ffmpeg.exe"))

sys.path.insert(0, RUNTIME_DIR)
import tts  # noqa: E402  (音色档案 + CosyVoice2 封装)


def reply(obj, rid=None):
    payload = {"id": rid}
    payload.update(obj)
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def list_voices():
    return tts.list_voices()


def _to_mp3(wav_path, mp3_path):
    subprocess.run([FFMPEG, "-y", "-v", "error", "-i", wav_path,
                    "-c:a", "libmp3lame", "-b:a", "64k", "-ar", "24000", "-ac", "1", mp3_path],
                   check=True)


def synthesize(text, voice, out, speed=1.0):
    text = (text or "").strip()
    if not text:
        raise ValueError("text 不能为空")
    if not tts.available():
        raise RuntimeError("CosyVoice2 模型不可用：%s" % tts.MODEL_DIR)
    start_warmup()
    if not _ready.wait(600):
        raise RuntimeError("等待 CosyVoice2 模型加载超时（600s）")
    if _load_state["error"]:
        raise RuntimeError("CosyVoice2 模型加载失败：" + _load_state["error"])

    out = os.path.abspath(out)
    out_dir = os.path.dirname(out)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)

    wav_bytes = tts.synthesize(text, voice_id=voice, speed=float(speed or 1.0))
    seconds = len(wav_bytes) / 2.0 / 24000.0

    if out.lower().endswith(".mp3"):
        wav_path = out[:-4] + ".wav"
        with open(wav_path, "wb") as w:
            w.write(wav_bytes)
        try:
            _to_mp3(wav_path, out)
        finally:
            if os.path.exists(wav_path):
                os.remove(wav_path)
    else:
        with open(out, "wb") as w:
            w.write(wav_bytes)

    return {"ok": True, "path": out, "seconds": round(seconds, 2),
            "voice": voice, "chars": len(text)}


_ready = threading.Event()
_load_state = {"started": False, "error": None}


def _warm():
    """后台加载 CosyVoice2：约 25 秒，不能挡住 list_voices 这类命令。"""
    try:
        tts.get_engine()
        _ready.set()
    except Exception as e:  # noqa: BLE001
        _load_state["error"] = "%s: %s" % (type(e).__name__, e)
        _ready.set()


def start_warmup():
    if _load_state["started"]:
        return
    _load_state["started"] = True
    threading.Thread(target=_warm, daemon=True).start()


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception as e:
            reply({"ok": False, "error": "bad json: %s" % e})
            continue

        rid = req.get("id")
        cmd = req.get("cmd")
        try:
            if cmd == "ping":
                reply({"ok": True, "pong": True}, rid)
            elif cmd == "warmup":
                reply({"ok": True, "ready": bool(tts.available()), "loading": not _ready.is_set()}, rid)
            elif cmd == "list_voices":
                reply({"ok": True, "voices": list_voices()}, rid)
            elif cmd == "synthesize":
                reply(synthesize(req.get("text"), req.get("voice") or "douyin_shuangjiang",
                                 req.get("out") or os.path.join(os.getcwd(), "out.wav"),
                                 req.get("speed", 1.0)), rid)
            elif cmd == "shutdown":
                reply({"ok": True}, rid)
                break
            else:
                reply({"ok": False, "error": "未知命令: %r" % cmd}, rid)
        except Exception as e:
            reply({"ok": False, "error": "%s: %s" % (type(e).__name__, e),
                   "trace": traceback.format_exc()[-1500:]}, rid)


if __name__ == "__main__":
    # 注意：**这里不预热模型**。模型改为首次 synthesize 时才在后台线程加载。
    # 原因：Codex 桌面端 / Claude 每个会话各起一个 MCP 实例，多开几个窗口就等于
    # 同时加载好几份 CosyVoice2（每份约 1 GB 显存）。用到再加载，闲时不占资源。
    main()