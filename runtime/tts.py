#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""本地语音克隆（CosyVoice2-0.5B，零样本）。

（voice-clone 仓库内的运行时代码。D:\codexProjects\digitalPerson\tts.py 是同一份逻辑的副本，
  两边改动需要同步。）

音色档案放在 voices/<id>/ 下：ref.wav + prompt.txt + meta.json

模型与代码位置可用环境变量覆盖：
    COSYVOICE_MODEL_DIR  默认 D:/models/CosyVoice2-0.5B
    COSYVOICE_CODE_DIR   默认 D:/models/cosyvoice-code
"""
import io
import json
import os
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent
# 音色库：默认就在本目录下（可用 VOICE_LIBRARY_DIR 指到别处）
VOICES_DIR = Path(os.environ.get("VOICE_LIBRARY_DIR") or (ROOT / "voices"))


def _first_with_marker(cands, marker):
    for c in cands:
        if os.path.isfile(os.path.join(c, marker)):
            return c
    return cands[0]


def _find_code_dir():
    """CosyVoice 代码目录（要能找到 cosyvoice/ 子包）。"""
    env = os.environ.get("COSYVOICE_CODE_DIR")
    if env:
        return env
    home = os.path.expandvars(r"%USERPROFILE%")
    cands = [
        r"D:\models\cosyvoice-code",
        os.path.join(home, "models", "cosyvoice-code"),
        os.path.join(str(ROOT.parent), "cosyvoice-code"),
        os.path.join(str(ROOT), "cosyvoice-code"),
    ]
    for c in cands:
        if os.path.isdir(os.path.join(c, "cosyvoice")):
            return c
    return cands[0]


def _find_model_dir():
    """CosyVoice2-0.5B 模型目录（靠 cosyvoice2.yaml 认）。"""
    env = os.environ.get("COSYVOICE_MODEL_DIR")
    if env:
        return env
    home = os.path.expandvars(r"%USERPROFILE%")
    cands = [
        r"D:\models\CosyVoice2-0.5B",
        os.path.join(home, "models", "CosyVoice2-0.5B"),
        os.path.join(_find_code_dir(), "pretrained_models", "CosyVoice2-0.5B"),
    ]
    return _first_with_marker(cands, "cosyvoice2.yaml")


CODE_DIR = _find_code_dir()
MODEL_DIR = _find_model_dir()

_engine = None
_engine_lock = threading.Lock()
_engine_error = ""


def _prepare_paths():
    for p in (CODE_DIR, os.path.join(CODE_DIR, "third_party", "Matcha-TTS")):
        if p not in sys.path:
            sys.path.insert(0, p)


def available():
    return os.path.isdir(MODEL_DIR) and os.path.isfile(
        os.path.join(MODEL_DIR, "cosyvoice2.yaml"))


def get_engine():
    """懒加载，进程内只装一次。"""
    global _engine, _engine_error
    if _engine is not None:
        return _engine
    with _engine_lock:
        if _engine is not None:
            return _engine
        _prepare_paths()
        import torch
        from cosyvoice.cli.cosyvoice import CosyVoice2

        use_fp16 = torch.cuda.is_available()
        try:
            _engine = CosyVoice2(MODEL_DIR, load_jit=False, load_trt=False, fp16=use_fp16)
        except Exception as e:  # noqa: BLE001
            _engine_error = str(e)[:200]
            _engine = CosyVoice2(MODEL_DIR, load_jit=False, load_trt=False, fp16=False)
        return _engine


def engine_info():
    if _engine is None:
        return {"loaded": False, "fallback_reason": _engine_error}
    return {"loaded": True, "fallback_reason": _engine_error,
            "sample_rate": getattr(_engine, "sample_rate", 24000)}


def list_voices():
    out = []
    if not VOICES_DIR.exists():
        return out
    for d in sorted(VOICES_DIR.iterdir()):
        if not d.is_dir():
            continue
        meta = {}
        meta_file = d / "meta.json"
        if meta_file.exists():
            try:
                meta = json.loads(meta_file.read_text(encoding="utf-8"))
            except Exception:
                meta = {}
        out.append({
            "id": d.name,
            "name": meta.get("name") or d.name,
            "has_ref": (d / "ref.wav").exists(),
        })
    return out


def voice_paths(voice_id):
    d = VOICES_DIR / voice_id
    return d / "ref.wav", d / "prompt.txt"


def save_voice(voice_id, wav_bytes, ref_text, name=None):
    d = VOICES_DIR / voice_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "ref.wav").write_bytes(wav_bytes)
    (d / "prompt.txt").write_text((ref_text or "").strip(), encoding="utf-8")
    (d / "meta.json").write_text(
        json.dumps({"name": name or voice_id}, ensure_ascii=False), encoding="utf-8")
    return d


def synthesize(text, voice_id=None, ref_wav=None, ref_text=None, speed=1.0):
    """返回 wav 字节。voice_id 与 (ref_wav, ref_text) 二选一。"""
    if voice_id:
        wav_path, txt_path = voice_paths(voice_id)
        if not wav_path.exists():
            raise RuntimeError("音色 %s 没有参考音频" % voice_id)
        ref_wav = str(wav_path)
        if txt_path.exists():
            ref_text = txt_path.read_text(encoding="utf-8").strip()
    if not ref_wav or not os.path.isfile(ref_wav):
        raise RuntimeError("缺少参考音频")
    if not (ref_text or "").strip():
        raise RuntimeError("缺少参考音频的原文（零样本克隆必须提供）")

    _prepare_paths()
    import numpy as np
    import soundfile as sf
    import torch
    import torchaudio.functional as AF

    engine = get_engine()
    # 传文件路径而不是张量：CosyVoice 的 load_wav() 对张量输入直接返回、**不做重采样**，
    # 于是 prompt mel 实际按 16k 算，而模型要的是 24k，合成结果是整段乱码。
    # 走路径分支时 load_wav() 会自己把 16k 重采样到 16k/24k，两者才对得上。
    prompt = str(ref_wav)
    speed = max(0.5, min(2.0, float(speed or 1.0)))

    chunks = []
    for out in engine.inference_zero_shot(text, ref_text.strip(), prompt,
                                          stream=False, speed=speed):
        chunks.append(out["tts_speech"])
    if not chunks:
        raise RuntimeError("合成结果为空")

    audio = torch.cat(chunks, dim=1).clamp(-1, 1).cpu()
    buf = io.BytesIO()
    # torchaudio.save 在新版依赖 torchcodec，这里直接用 soundfile
    sf.write(buf, audio.squeeze(0).numpy().astype("float32"), engine.sample_rate,
             format="WAV", subtype="PCM_16")
    return buf.getvalue()


def _load_wav_16k(path):
    """读成 16k 单声道 float32 张量（形状 1xT）。"""
    import numpy as np
    import soundfile as sf
    import torch
    import torchaudio.functional as AF

    data, sr = sf.read(path, dtype="float32", always_2d=False)
    if getattr(data, "ndim", 1) > 1:
        data = data.mean(axis=1)
    wav = torch.from_numpy(data).unsqueeze(0)
    if sr != 16000:
        wav = AF.resample(wav, sr, 16000)
    return wav


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="本地语音克隆试跑")
    ap.add_argument("text")
    ap.add_argument("--voice", default=None, help="voices/ 下的音色 id")
    ap.add_argument("--ref", default=None, help="参考音频路径")
    ap.add_argument("--ref-text", default=None)
    ap.add_argument("--out", default="out.wav")
    a = ap.parse_args()
    data = synthesize(a.text, voice_id=a.voice, ref_wav=a.ref, ref_text=a.ref_text)
    open(a.out, "wb").write(data)
    print("已写出 %s（%d 字节）" % (a.out, len(data)))
