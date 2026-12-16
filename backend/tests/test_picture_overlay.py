"""Supplement pictures for templates without a picture slot (12-12)."""

from app.mg.overlay import _without
from app.video_editing_contracts import Transcript, TranscriptToken, TranscriptUtterance
from app.video_editing_picture_overlay import (
    MAX_MS,
    MIN_MS,
    native_request,
    plan_pictures,
)

SENTENCES = [
    "姐妹们选奶粉的时候头大到不行。",
    "首先看原料，原生核桃营养更好。",
    "第二点盯紧酸价和过氧化值。",
    "第三点要看营养，还有低温冷榨工艺。",
    "拌面拌粥低温煎炒都能用。",
    "适合自家宝宝才最重要。",
]


def _transcript() -> Transcript:
    tokens, utterances, clock = [], [], 0
    for n, sentence in enumerate(SENTENCES):
        ids = []
        for char in sentence:
            token_id = f"t{len(tokens):04d}"
            tokens.append(
                TranscriptToken(
                    id=token_id, text=char, start_ms=clock, end_ms=clock + 220
                )
            )
            ids.append(token_id)
            clock += 220
        utterances.append(
            TranscriptUtterance(
                id=f"u{n}",
                text=sentence,
                start_ms=tokens[-len(ids)].start_ms,
                end_ms=clock,
                token_ids=ids,
            )
        )
        clock += 300
    return Transcript(
        source_sha256="a" * 64,
        audio_sha256="b" * 64,
        duration_ms=clock + 500,
        provider="fixture",
        model="fixture",
        language="zh",
        tokens=tokens,
        utterances=utterances,
    )


def _asset(label: str, description: str, kind: str = "image") -> dict:
    return {
        "path": "/x.png",
        "kind": kind,
        "sha256": "c" * 64,
        "semantic_use": description,
        "viewed_identity": label,
    }


def test_pictures_land_on_their_sentence_and_never_overlap():
    transcript = _transcript()
    assets = {
        "material-1": _asset(
            "酸价检测", "第二点盯紧酸价和过氧化值。（画面：酸价检测报告）"
        ),
        "material-2": _asset(
            "低温冷榨", "第三点要看营养，还有低温冷榨工艺。（画面：冷榨机）"
        ),
        "material-3": _asset("我的照片", "随手拍"),
        "source-x": _asset("原片", "本期原片说话人", "original_video"),
    }
    planned = plan_pictures(transcript, assets)
    assert planned is not None
    cues = {cue["material_id"]: cue for cue in planned["cues"]}
    assert set(cues) == {"material-1", "material-2", "material-3"}
    starts = {u.id: u.start_ms for u in transcript.utterances}
    assert cues["material-1"]["start_ms"] == starts["u2"]
    assert cues["material-2"]["start_ms"] == starts["u3"]
    assert (
        cues["material-1"]["matched_sentence"]
        and not cues["material-3"]["matched_sentence"]
    )
    rows = sorted(planned["cues"], key=lambda cue: cue["start_ms"])
    for cue in rows:
        assert MIN_MS * 0.75 <= cue["end_ms"] - cue["start_ms"] <= MAX_MS
    for left, right in zip(rows, rows[1:], strict=False):
        assert left["end_ms"] <= right["start_ms"]


def test_no_material_means_no_request():
    assert (
        plan_pictures(
            _transcript(), {"source-x": _asset("原片", "x", "original_video")}
        )
        is None
    )


def test_motion_library_scene_keeps_material_it_already_shows():
    transcript = _transcript()

    class Settings:
        video_editing_ffmpeg = "ffmpeg"
        video_editing_ffprobe = "ffprobe"

    plan = {
        "recipes": {"overlay_template_id": "unified-paper-typewriter-v1"},
        "semantic": {"beats": [{"asset_ids": ["material-1"], "native_media": []}]},
        "asset_files": {
            "material-1": _asset("酸价检测", "第二点盯紧酸价和过氧化值。"),
            "material-2": _asset("低温冷榨", "第三点要看营养，还有低温冷榨工艺。"),
        },
    }
    request = native_request(plan, transcript, Settings())
    assert request is not None
    assert [cue["material_id"] for cue in request["cues"]] == ["material-2"]
    # Picture styles place their own pictures.
    plan["recipes"]["overlay_template_id"] = "product-explainer-v1"
    assert native_request(plan, transcript, Settings()) is None


def test_mg_free_time_skips_picture_windows():
    assert _without([(0, 10000)], [[3000, 5000]]) == [(0, 2700), (5300, 10000)]
    assert _without([(0, 2000), (6000, 9000)], [[1000, 7000]]) == [
        (0, 700),
        (7300, 9000),
    ]
