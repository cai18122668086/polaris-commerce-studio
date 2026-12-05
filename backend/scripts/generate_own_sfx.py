"""Generate the platform's own UI sound effects (E3, route A decision 5).

Every sound is synthesised from scratch by this script (sine partials,
seeded noise, envelopes): no recording, sample or third-party material is
used, so the files are the platform's own work and are released as CC0-1.0.
Re-running the script reproduces the files byte for byte; the manifest pins
each file's sha256 and this script's sha256 as the provenance evidence.

    python backend/scripts/generate_own_sfx.py   # writes backend/app/data/sfx-own/
"""

from __future__ import annotations

import hashlib
import io
import json
import wave
from pathlib import Path

import numpy as np

RATE = 48_000
OUT = Path(__file__).resolve().parents[1] / "app" / "data" / "sfx-own"
VERSION = "tengli.own-sfx/1"


def _t(seconds: float) -> np.ndarray:
    return np.arange(round(seconds * RATE)) / RATE


def _env(t: np.ndarray, attack: float, decay: float) -> np.ndarray:
    rise = np.clip(t / max(attack, 1e-4), 0, 1)
    return rise * np.exp(-np.maximum(t - attack, 0) / decay)


def _noise(n: int, seed: int) -> np.ndarray:
    return np.random.default_rng(seed).standard_normal(n)


def _lowpass(x: np.ndarray, alpha: float) -> np.ndarray:
    y = np.empty_like(x)
    acc = 0.0
    for i, v in enumerate(x):
        acc += alpha * (v - acc)
        y[i] = acc
    return y


def _sweep(t: np.ndarray, f0: float, f1: float) -> np.ndarray:
    freq = f0 * (f1 / f0) ** (t / t[-1])
    return np.sin(2 * np.pi * np.cumsum(freq) / RATE)


def click() -> np.ndarray:
    t = _t(0.06)
    body = np.sin(2 * np.pi * 2300 * t) * _env(t, 0.0008, 0.006)
    snap = _lowpass(_noise(len(t), 11), 0.5) * _env(t, 0.0003, 0.003)
    return body * 0.7 + snap * 0.5


def tick() -> np.ndarray:
    t = _t(0.08)
    return np.sin(2 * np.pi * 3100 * t) * _env(t, 0.0006, 0.012)


def pop() -> np.ndarray:
    t = _t(0.12)
    return _sweep(t, 950, 320) * _env(t, 0.002, 0.03)


def ding() -> np.ndarray:
    t = _t(0.7)
    partials = [
        (1318.5, 1.0, 0.22),
        (2637.0, 0.35, 0.12),
        (3955.5, 0.18, 0.07),
        (1760.0, 0.12, 0.16),
    ]
    return sum(
        a * np.sin(2 * np.pi * f * t) * _env(t, 0.002, d) for f, a, d in partials
    )


def chime() -> np.ndarray:
    out = np.zeros(round(0.5 * RATE))
    for i, freq in enumerate((1046.5, 1318.5, 1568.0)):
        start = round(i * 0.07 * RATE)
        t = _t(0.5 - i * 0.07)
        tone = np.sin(2 * np.pi * freq * t) + 0.25 * np.sin(2 * np.pi * 2 * freq * t)
        out[start : start + len(t)] += tone * _env(t, 0.002, 0.12) * 0.6
    return out


def whoosh(seconds: float = 0.38, seed: int = 21, bright: float = 0.08) -> np.ndarray:
    t = _t(seconds)
    shape = np.sin(np.pi * t / seconds) ** 2
    noise = _noise(len(t), seed)
    sweep = bright + 0.25 * np.sin(np.pi * t / seconds)
    y = np.empty_like(noise)
    acc = 0.0
    for i, v in enumerate(noise):
        acc += sweep[i] * (v - acc)
        y[i] = acc
    return y * shape


def swipe() -> np.ndarray:
    return whoosh(0.26, 22, 0.16)


def thump() -> np.ndarray:
    t = _t(0.24)
    return _sweep(t, 140, 55) * _env(t, 0.002, 0.06)


def hit() -> np.ndarray:
    t = _t(0.42)
    low = _sweep(t, 160, 50) * _env(t, 0.002, 0.09)
    air = _lowpass(_noise(len(t), 31), 0.35) * _env(t, 0.001, 0.05)
    return low + 0.4 * air


def typing() -> np.ndarray:
    out = np.zeros(round(0.3 * RATE))
    for i, at in enumerate((0.0, 0.07, 0.13, 0.2)):
        c = click() * (0.8 + 0.1 * (i % 2))
        start = round(at * RATE)
        out[start : start + len(c)] += c[: len(out) - start]
    return out


def shutter() -> np.ndarray:
    # Two mechanical clicks (curtain open/close) with a short noise burst.
    out = np.zeros(round(0.18 * RATE))
    for at, seed, gain in ((0.0, 41, 1.0), (0.085, 42, 0.8)):
        t = _t(0.05)
        burst = _lowpass(_noise(len(t), seed), 0.6) * _env(t, 0.0004, 0.008)
        body = np.sin(2 * np.pi * 1800 * t) * _env(t, 0.0005, 0.004)
        start = round(at * RATE)
        out[start : start + len(t)] += (burst + 0.5 * body) * gain
    return out


def success() -> np.ndarray:
    # Rising two-note confirmation (fifth), bright and short.
    out = np.zeros(round(0.42 * RATE))
    for i, freq in enumerate((880.0, 1318.5)):
        start = round(i * 0.11 * RATE)
        t = _t(0.42 - i * 0.11)
        tone = np.sin(2 * np.pi * freq * t) + 0.3 * np.sin(2 * np.pi * 3 * freq * t)
        out[start : start + len(t)] += tone * _env(t, 0.003, 0.09) * 0.7
    return out


def alert() -> np.ndarray:
    # Two low square-ish buzzes.
    out = np.zeros(round(0.36 * RATE))
    for at in (0.0, 0.18):
        t = _t(0.14)
        tone = np.sign(np.sin(2 * np.pi * 330 * t)) * 0.5 + np.sin(2 * np.pi * 330 * t)
        start = round(at * RATE)
        out[start : start + len(t)] += _lowpass(tone, 0.3) * _env(t, 0.003, 0.08)
    return out


def heartbeat() -> np.ndarray:
    out = np.zeros(round(0.62 * RATE))
    for at, gain in ((0.0, 1.0), (0.2, 0.75)):
        t = _t(0.22)
        beat = _sweep(t, 90, 45) * _env(t, 0.004, 0.05)
        start = round(at * RATE)
        out[start : start + len(t)] += beat * gain
    return out


def rewind() -> np.ndarray:
    # Fast descending warble with tape-like noise.
    t = _t(0.5)
    warble = _sweep(t, 2400, 300) * (0.6 + 0.4 * np.sin(2 * np.pi * 38 * t))
    hiss = _lowpass(_noise(len(t), 51), 0.25) * 0.3
    return (warble + hiss) * np.sin(np.pi * t / 0.5) ** 1.5


def film() -> np.ndarray:
    # Projector sprocket: a train of soft ticks.
    out = np.zeros(round(0.48 * RATE))
    for i in range(12):
        t = _t(0.02)
        c = _lowpass(_noise(len(t), 60 + i), 0.45) * _env(t, 0.0003, 0.004)
        start = round(i * 0.04 * RATE)
        out[start : start + len(t)] += c * (0.7 + 0.3 * (i % 2))
    return out


def boom() -> np.ndarray:
    t = _t(0.7)
    low = _sweep(t, 110, 32) * _env(t, 0.003, 0.18)
    rumble = _lowpass(_noise(len(t), 71), 0.08) * _env(t, 0.002, 0.22)
    return low + 0.8 * rumble


SOUNDS = {
    "own-click": (click, "click", "点击"),
    "own-tick": (tick, "tick", "滴答提示"),
    "own-pop": (pop, "bounce", "啵（轻气泡）"),
    "own-ding": (ding, "notification", "叮"),
    "own-chime": (chime, "confirm", "上扬三音（确认/收束）"),
    "own-whoosh": (whoosh, "whoosh", "嗖"),
    "own-swipe": (swipe, "whoosh", "唰（短）"),
    "own-thump": (thump, "impact", "落地闷响"),
    "own-hit": (hit, "impact", "开场重击"),
    "own-typing": (typing, "typing", "打字"),
    # r5 combination templates: more own-made mechanical actions.
    "own-shutter": (shutter, "camera", "拍照快门"),
    "own-success": (success, "confirm", "正确提示"),
    "own-alert": (alert, "alert", "警示"),
    "own-heartbeat": (heartbeat, "impact", "心跳"),
    "own-rewind": (rewind, "whoosh", "倒带"),
    "own-film": (film, "mechanical", "胶片过卷"),
    "own-boom": (boom, "impact", "爆裂重低音"),
}


def _wav(samples: np.ndarray) -> bytes:
    peak = float(np.max(np.abs(samples))) or 1.0
    pcm = np.round(samples / peak * 0.89 * 32767).astype("<i2")
    stream = io.BytesIO()
    with wave.open(stream, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(RATE)
        writer.writeframes(pcm.tobytes())
    return stream.getvalue()


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    script = Path(__file__).read_bytes()
    rows = []
    for asset_id, (build, category, label) in SOUNDS.items():
        data = _wav(build())
        (OUT / f"{asset_id}.wav").write_bytes(data)
        rows.append(
            {
                "id": asset_id,
                "path": f"{asset_id}.wav",
                "sha256": hashlib.sha256(data).hexdigest(),
                "duration_seconds": round((len(data) - 44) / 2 / RATE, 4),
                "kind": "sfx",
                "category": category,
                "label": label,
            }
        )
    manifest = {
        "schema": VERSION,
        "license": "CC0-1.0",
        "origin": "synthesised by backend/scripts/generate_own_sfx.py (no samples)",
        "generator_sha256": hashlib.sha256(script).hexdigest(),
        "assets": rows,
    }
    (OUT / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", "utf-8"
    )
    print(len(rows), "sounds ->", OUT)


if __name__ == "__main__":
    main()
