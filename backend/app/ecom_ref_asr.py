"""对标视频的本地语音转写（词级时间戳），在子进程里跑，模型不进 API 进程。

``python -m app.ecom_ref_asr <wav> <out.json> <model> <device>``，写一个 JSON：
``{"engine", "words": [...], "sentences": [...]}``（时间单位秒）。
words 每项 ``{word, start, end}``，sentences 每项 ``{text, start, end}``。
复用剪辑线的本地识别：``<model>/paraformer`` 存在时用 FunASR Paraformer
（逐字时间戳，再按 jieba 分词合成词），否则用 faster-whisper 的 word_timestamps。
不花钱，不编时间：每个词的起止都来自模型给出的字/词时间。
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

_PUNCT = re.compile(r"[，,。.!！?？;；:：、…\s\"'“”‘’（）()《》「」]")


def merge_units(
    units: list[str], stamps: list[tuple[float, float]], segmenter: Any = None
) -> list[dict[str, Any]]:
    """Group per-character units into words; a word spans its characters' times.

    ``units`` are what Paraformer timestamps (a Chinese character or a Latin
    word). When the segmenter's words do not line up with the units, the units
    themselves are returned, so a word never borrows another word's time.
    """
    if len(units) != len(stamps):
        raise ValueError("units and timestamps differ")
    plain = [
        {"word": u, "start": s, "end": e}
        for u, (s, e) in zip(units, stamps, strict=True)
    ]
    if segmenter is None or not units:
        return plain
    words: list[dict[str, Any]] = []
    cursor = 0
    for token in segmenter("".join(units)):
        if not token.strip():
            continue
        taken, start = "", cursor
        while cursor < len(units) and len(taken) < len(token):
            taken += units[cursor]
            cursor += 1
        if taken != token:
            return plain
        words.append(
            {"word": token, "start": stamps[start][0], "end": stamps[cursor - 1][1]}
        )
    return words if cursor == len(units) else plain


def _segmenter() -> Any:
    try:
        import jieba

        jieba.setLogLevel(60)
        return lambda text: jieba.lcut(text, HMM=True)
    except Exception:  # noqa: BLE001 - 没有分词也能出字级时间
        return None


def from_funasr(row: dict[str, Any]) -> dict[str, Any]:
    segmenter = _segmenter()
    words: list[dict[str, Any]] = []
    sentences: list[dict[str, Any]] = []
    for sentence in row.get("sentence_info") or []:
        units = str(sentence.get("raw_text") or "").split()
        stamps = [
            (round(a / 1000, 3), round(b / 1000, 3))
            for a, b in sentence.get("timestamp") or []
        ]
        if not units or len(units) != len(stamps):
            continue
        words += merge_units(units, stamps, segmenter)
        text = str(sentence.get("text") or "").replace(" ", "")
        sentences.append(
            {
                "text": text or "".join(units),
                "start": stamps[0][0],
                "end": stamps[-1][1],
            }
        )
    return {"engine": "funasr", "words": words, "sentences": sentences}


def run_funasr(audio: Path, root: Path, device: str) -> dict[str, Any]:
    from funasr import AutoModel

    model = AutoModel(
        model=str(root / "paraformer"),
        vad_model=str(root / "vad"),
        punc_model=str(root / "punc"),
        device=device,
        ncpu=4,
        disable_update=True,
        trust_remote_code=False,
    )
    result = model.generate(
        input=str(audio),
        sentence_timestamp=True,
        return_raw_text=True,
        pred_timestamp=True,
        batch_size_s=60,
    )
    row = result[0] if isinstance(result, list) and result else {}
    return from_funasr(row if isinstance(row, dict) else {})


def run_whisper(audio: Path, model_name: str, device: str) -> dict[str, Any]:
    from faster_whisper import WhisperModel

    model = WhisperModel(
        model_name,
        device=device,
        compute_type="int8" if device == "cpu" else "float16",
        cpu_threads=4,
    )
    parts, _ = model.transcribe(
        str(audio),
        language="zh",
        word_timestamps=True,
        vad_filter=True,
        beam_size=5,
        condition_on_previous_text=False,
    )
    words: list[dict[str, Any]] = []
    sentences: list[dict[str, Any]] = []
    for part in parts:
        text = part.text.strip()
        if not text:
            continue
        sentences.append(
            {"text": text, "start": round(part.start, 3), "end": round(part.end, 3)}
        )
        for word in part.words or []:
            token = _PUNCT.sub("", word.word)
            if token:
                words.append(
                    {
                        "word": token,
                        "start": round(word.start, 3),
                        "end": round(word.end, 3),
                    }
                )
    return {"engine": "faster-whisper", "words": words, "sentences": sentences}


def main() -> None:
    audio, target, model, device = (
        Path(sys.argv[1]),
        Path(sys.argv[2]),
        sys.argv[3],
        sys.argv[4],
    )
    root = Path(model)
    try:
        if (root / "paraformer").is_dir():
            payload = run_funasr(audio, root, device)
        else:
            payload = run_whisper(audio, model, device)
    except ImportError:
        payload = {"error": "asr_unavailable"}
    except Exception as error:  # noqa: BLE001 - 一行 JSON 交回父进程
        payload = {"error": "asr_failed:" + type(error).__name__}
    target.write_text(json.dumps(payload, ensure_ascii=False), "utf-8")


if __name__ == "__main__":
    main()
