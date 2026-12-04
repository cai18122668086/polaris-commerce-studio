"""稳定性开关（12-05，默认关）：定妆挑标准图、桌拍并镜头 + 裁切、口播 4 镜、跳过一镜
直接合成；顺带修的卖点小标题。开关关着时旧项目和新项目都照原样。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app import ecom_talk_canon as canon_kit
from app import ecom_talk_desk as desk
from app import ecom_talk_features as features
from app import ecom_talk_flow as flow
from app import ecom_talk_koubo as koubo
from app import ecom_talk_lines as lines_kit
from app import ecom_video_provider as provider
from app import gen_compose
from app.ecom_video_models import EcomVideoProjectRecord
from app.ecom_video_provider import EcomVideoError
from app.gen_compose import Clip
from tests.test_ecom_talk_desk import DeskWriter, create_desk
from tests.test_ecom_talk_flow import get, produce, run_clips
from tests.test_ecom_talk_koubo import FOUND
from tests.test_ecom_talk_script import filler, talk  # noqa: F401
from tests.test_ecom_video_scenarios import FFMPEG
from tests.test_gen_compose import SIZE, make_clip

needs_ffmpeg = pytest.mark.skipif(not FFMPEG, reason="needs ffmpeg")


# ------------------------------------------------------------------ 卖点小标题


def test_blank_lines_and_headings_are_not_points():
    info = (
        "产品核心卖点\r\nEDI 纯水，99.9% 纯度\r\n\r\n主要成分：\r\n"
        "珍珠纹无纺布，厚实不起毛\r\n适用场景\r\n- 出门随身带；宝宝手口可用\n###\n"
    )
    assert lines_kit.split_points(info) == [
        "EDI 纯水，99.9% 纯度",
        "珍珠纹无纺布，厚实不起毛",
        "出门随身带",
        "宝宝手口可用",
    ]
    # 普通的短卖点不当成标题
    assert lines_kit.split_points("杯盖带提手\n316 不锈钢内胆") == [
        "杯盖带提手",
        "316 不锈钢内胆",
    ]
    assert lines_kit.is_heading("产品卖点") and not lines_kit.is_heading("吸水快")


def test_a_refused_image_only_asks_to_reword_when_it_was_reviewed():
    assert "画面说法" in provider.IMAGE_REVIEW_MESSAGE
    assert "画面描述" not in provider.IMAGE_REFUSED_MESSAGE
    assert "重试" in provider.IMAGE_REFUSED_MESSAGE


# ------------------------------------------------------------------ 定妆


def answer(*items: dict[str, Any], soft: bool = True) -> str:
    return json.dumps(
        {"images": list(items), "soft_pack": soft, "shape": "wide", "look": "绿白软包"}
    )


def item(kind: str, score: int, **flags: bool) -> dict[str, Any]:
    good = {"single": True, "complete": True, "front": True}
    return {"kind": kind, "score": score, **{**good, **flags}}


MESSY = (
    item("package", 6, single=False),
    item("detail", 5, complete=False),
    item("multi", 7, single=False),
    item("front", 9),
    item("back", 8, front=False),
)
NAMES = ["box.png", "lid.png", "pair.png", "front.png", "back.png"]


@pytest.fixture
def made(monkeypatch, tmp_path):
    """看图和生图的替身：记下合成标准图时带了哪些图。"""
    calls: dict[str, Any] = {"images": [], "answer": answer(*MESSY)}

    def chat(_settings, system, _text, images=None, **_kwargs):
        assert system == canon_kit.CANON_SYSTEM
        assert len(images) == len(NAMES)
        return calls["answer"]

    def draw(_settings, prompt, references, aspect, _model):
        calls["images"].append(([Path(p).name for p in references], aspect))
        return b"\x89PNG\r\n\x1a\n" + b"0" * 32, None

    monkeypatch.setattr(provider, "chat", chat)
    monkeypatch.setattr(provider, "storyboard_image", draw)
    for name in NAMES:
        (tmp_path / name).write_bytes(b"x")
    return calls, tmp_path


def test_the_single_front_photo_becomes_the_standard_even_if_uploaded_late(made):
    calls, directory = made
    canon = canon_kit.prepare(None, directory, NAMES, model="m")  # type: ignore[arg-type]
    assert canon["standard"] == "front.png" and canon["source"] == canon_kit.UPLOAD
    assert canon["confirm"] == canon_kit.AUTO and canon["hint"] == ""
    assert calls["images"] == []  # 有合格的就不生图
    product = {"canon": canon}
    assert canon_kit.frame_products(product, directory) == [directory / "front.png"]
    # 写稿看的图：标准图在前；整箱、两包并排、背面不给
    assert [p.name for p in canon_kit.write_images(product, directory)] == [
        "front.png",
        "lid.png",
    ]
    assert not canon_kit.unbox_allowed(product)  # 软包装不开箱
    assert not canon_kit.waiting(product)
    assert canon_kit.public(product)["dropped"] == ["box.png", "pair.png", "back.png"]


def test_no_good_front_photo_makes_a_white_standard_that_needs_a_yes(made):
    calls, directory = made
    calls["answer"] = answer(*MESSY[:3], item("front", 6), MESSY[4], soft=False)
    canon = canon_kit.prepare(None, directory, NAMES, model="m")  # type: ignore[arg-type]
    assert canon["source"] == canon_kit.MADE and canon["confirm"] == canon_kit.PENDING
    assert canon["hint"] == canon_kit.HINT and canon["standard"].startswith("canon-1")
    # 带单件的在前、背面和整箱不带；横的商品出横图
    refs, aspect = calls["images"][0]
    assert refs[:2] == ["front.png", "lid.png"] and "box.png" not in refs
    assert "back.png" not in refs and aspect == "16:9"
    assert canon_kit.waiting({"canon": canon})
    again = canon_kit.redo(None, directory, canon, model="m")  # type: ignore[arg-type]
    assert again["redos"] == 1 and again["standard"].startswith("canon-2")
    with pytest.raises(EcomVideoError):
        canon_kit.redo(None, directory, again, model="m")  # type: ignore[arg-type]


def test_old_projects_have_no_standard_and_keep_their_pictures(tmp_path):
    assert canon_kit.frame_products({}, tmp_path) is None
    assert canon_kit.write_images(None, tmp_path) is None
    assert canon_kit.unbox_allowed({}) and not canon_kit.waiting({})


# ------------------------------------------------------------------ 开关


def test_the_switch_picks_the_variant_and_old_projects_keep_theirs():
    assert features.of({"feature": "desk"}) is features.DESK
    assert features.of({"feature": "desk", "stability": "nope"}) is features.DESK
    full = features.of({"feature": "desk", "stability": "full"})
    assert full.merge is desk.merge and full.cuts is desk.cuts
    assert features.of({"feature": "koubo", "stability": "canon"}).merge is None
    assert features.rules_for("koubo", "full").seconds == koubo.FULL_SECONDS
    assert features.of({"feature": "wear", "stability": "full"}) is features.get("wear")


# ------------------------------------------------------------------ 桌拍并镜头


def stored_desk(rows: list[tuple[str, str, int, list[int]]], **extra: Any) -> dict:
    """(景别, op, stage, 每句字数) → 存好的桌拍稿。"""
    shots, lines = [], []
    for position, (scale, op, stage, sizes) in enumerate(rows):
        indexes = []
        for size in sizes:
            indexes.append(len(lines))
            lines.append(
                {
                    "index": len(lines),
                    "shot": position,
                    "text": filler(1, len(lines), size),
                    "start": None,
                }
            )
        shots.append(
            {"scale": scale, "op": op, "stage": stage, "lines": indexes, "role": op}
        )
    return {"feature": "desk", "shots": shots, "lines": lines, **extra}


# 甲组实测的短版（湿巾）：6 镜，合着 / 打开 / 用起来三个状态
WIPES = [
    ("近景", "hold", 0, [22]),
    ("特写", "result", 1, [11, 15]),
    ("近景", "result", 1, [13, 14]),
    ("特写", "put_in", 1, [14, 11]),
    ("中景", "result", 2, [22]),
    ("近景", "point", 2, [14, 11]),
]


def test_same_state_neighbours_are_joined_and_cut_back_on_compose():
    merged = desk.merge(stored_desk(WIPES))
    assert merged["merged"] == [[0], [1, 2], [3], [4, 5]]
    assert len(merged["shots"]) == 4  # 生成 4 镜，成片 6 个画面
    joined = merged["shots"][1]
    assert joined["scale"] == "近景" and joined["lines"] == [1, 2, 3, 4]
    assert [part["scale"] for part in joined["parts"]] == ["特写", "近景"]
    # 句子的镜头号跟着改
    assert [line["shot"] for line in merged["lines"]] == [0, 1, 1, 1, 1, 2, 2, 3, 3, 3]
    # 特写段从近景放大 1.5 倍，后一段回到整幅
    assert desk.cuts(merged, 1) == [(1, 1.5, 0.5, 0.55), (3, 1.0, 0.5, 0.55)]
    # 中景之后的同景别近景段推近 1.3 倍
    assert desk.cuts(merged, 3) == [(8, 1.3, 0.5, 0.55)]
    assert desk.cuts(merged, 0) == [] and desk.cuts(merged, 2) == []
    assert desk.merge(merged) is merged  # 不会再并一次
    # 字数估得多了，预扣也封顶一段 10 秒
    assert desk.clip_need(merged, 1, 10.8) == desk.MERGE_CLIP
    assert desk.clip_need(merged, 0, 4.0) == 4.0


def test_the_unboxing_head_and_long_pairs_stay_apart():
    script = stored_desk(
        [("近景", "hold", 0, [12]), ("特写", "open_box", 1, [12]), *WIPES[1:3]],
        unbox=True,
    )
    assert desk.merge(script)["merged"] == [[0], [1], [2, 3]]
    longer = stored_desk([("近景", "result", 1, [20, 20]), ("近景", "result", 1, [20])])
    assert desk.merge(longer)["merged"] == [[0], [1]]  # 估计超 11 秒


# ------------------------------------------------------------------ 口播 4 镜


def full_koubo(**changes: Any) -> dict[str, Any]:
    shots = []
    slot = 0
    for position, beat in enumerate(koubo.FULL):
        lines = []
        for _k in range(beat.lines):
            size = 12 if beat.kind == koubo.TALK else 15
            text = filler(2, slot, size)
            if slot == 0:
                text = "杯子" + text[2:]
            lines.append(
                {
                    "text": text,
                    "action": "手指点一下杯身",
                    "point": "杯盖带提手" if slot else None,
                    "shows": lines_kit.HANDS_ON,
                }
            )
            slot += 1
        shots.append({"kind": "随便", "scale": "全景", "view": f"画面 {position}"})
        shots[-1]["lines"] = lines
    raw = {
        "scene": "坐在客厅沙发上，身后是浅色的墙和靠垫",
        "light": "白天窗边的自然光",
        "person": "二十七八岁的女生，黑色低马尾，穿米白色圆领卫衣",
        "hand": "年轻女性的手，米白色卫衣袖口，指甲干净",
        "product_word": "杯子",
        "point_kinds": [{"point": "杯盖带提手", "kind": "细节"}],
        "shots": shots,
    }
    raw.update(changes)
    return raw


def test_the_four_shot_koubo_is_about_28_seconds_and_holds_still():
    assert koubo.plan_of(28)[0] == "full" and len(koubo.plan_of(28)[1]) == 4
    assert koubo.plan_of(35)[0] == "standard" and koubo.plan_of(18)[0] == "short"
    found = {**FOUND, "target": 28}
    _chars, problems = koubo.script_problems(full_koubo(), 28, found)
    assert problems == []
    # 主播镜头不往镜头前送
    raw = full_koubo()
    raw["shots"][0]["lines"][1]["shows"] = koubo.SEND
    assert any("shows 只能是" in p for p in koubo.script_problems(raw, 28, found)[1])
    prompt = koubo.system_prompt(28, found)
    assert "不往镜头前送、不转、不翻" in prompt
    assert "第一个举在胸前" in koubo.system_prompt(35, FOUND)  # 旧规格照旧


def test_koubo_full_cuts_the_talk_shots_into_mid_and_close():
    script = {
        "plan": "full",
        "shots": [
            {"kind": koubo.TALK, "lines": [0, 1, 2]},
            {"kind": koubo.CLOSE, "lines": [3, 4]},
        ],
    }
    assert koubo.cuts(script, 0) == [(1, *koubo.TALK_ZOOM)]
    assert koubo.cuts(script, 1) == [(4, *koubo.INSERT_ZOOM)]
    assert koubo.cuts({**script, "plan": "standard"}, 0) == []


# ------------------------------------------------------------------ 跳过 / 裁切


def timeline() -> dict[str, Any]:
    return {
        "shots": [
            {"lines": [0, 1], "need": 4.0},
            {"lines": [2], "need": 3.0, "parts": [{"lines": [2]}]},
            {"lines": [3, 4], "need": 5.0},
        ],
        "lines": [
            {"index": 0, "shot": 0, "start": 0.0, "end": 1.9},
            {"index": 1, "shot": 0, "start": 2.0, "end": 3.8},
            {"index": 2, "shot": 1, "start": 4.0, "end": 6.8},
            {"index": 3, "shot": 2, "start": 7.0, "end": 9.0},
            {"index": 4, "shot": 2, "start": 9.1, "end": 11.6},
        ],
    }


def test_a_skipped_shot_and_its_lines_leave_the_timeline():
    script = timeline()
    assert flow.without_shots(script, set()) is script
    kept = flow.without_shots(script, {1})
    assert [spec["lines"] for spec in kept["shots"]] == [[0, 1], [2, 3]]
    assert [(line["start"], line["shot"]) for line in kept["lines"]] == [
        (0.0, 0),
        (2.0, 0),
        (4.0, 1),
        (6.1, 1),
    ]
    assert [line["index"] for line in kept["lines"]] == [0, 1, 2, 3]
    assert kept["skipped"] == [1]


def test_cuts_land_on_the_line_start_inside_each_clip(tmp_path):
    rules = features.rules_for("koubo", "full")
    script = {**timeline(), "plan": "full"}
    script["shots"][0]["kind"] = koubo.TALK
    clips = [
        Clip(tmp_path / f"{i}.mp4", spec["need"])
        for i, spec in enumerate(script["shots"])
    ]
    out = flow.with_cuts(rules, script, clips, Clip)
    assert out[0].cuts == ((2.0, *koubo.TALK_ZOOM),)
    assert out[1].cuts == ()  # 一句的镜头不切
    assert out[2].cuts == ((2.1, *koubo.INSERT_ZOOM),)  # 9.1 - 7.0
    # 离头尾太近的不切
    script["lines"][4]["start"] = 11.5
    assert flow.with_cuts(rules, script, clips, Clip)[2].cuts == ()
    assert flow.with_cuts(features.KOUBO, script, clips, Clip) is clips


def test_cut_spans_cover_the_clip():
    assert gen_compose.cut_spans((), 4.0) == [(0.0, 4.0, 1.0, 0.5, 0.5)]
    spans = gen_compose.cut_spans(((2.0, 1.5, 0.5, 0.55), (3.0, 1.0, 0.5, 0.5)), 4.0)
    assert spans == [
        (0.0, 2.0, 1.0, 0.5, 0.5),
        (2.0, 3.0, 1.5, 0.5, 0.55),
        (3.0, 4.0, 1.0, 0.5, 0.5),
    ]


@needs_ffmpeg
def test_a_cut_clip_composes_to_the_same_length(tmp_path):
    from app.config import Settings

    settings = Settings(video_editing_ffmpeg=str(FFMPEG))
    first = make_clip(tmp_path / "a.mp4", 3.0)
    second = make_clip(tmp_path / "b.mp4", 3.0)
    made = gen_compose.compose_talk(
        settings,
        clips=[
            Clip(first, 2.5, cuts=((1.2, 1.5, 0.5, 0.55),)),
            Clip(second, 2.5),
        ],
        voice=[],
        captions=[],
        size=SIZE,
        target=tmp_path / "film.mp4",
    )
    assert abs(made.seconds - 5.0) < 0.15
    assert made.clips[0]["cuts"] == [[1.2, 1.5, 0.5, 0.55]]
    assert "cuts" not in made.clips[1]


# ------------------------------------------------------------------ 接口


@pytest.fixture
def stable(talk, monkeypatch):  # noqa: F811
    client, root, app, _ = talk
    app.state.settings = app.state.settings.model_copy(
        update={"ecom_talk_stability": "canon"}
    )
    monkeypatch.setattr(provider, "chat", DeskWriter())
    return client, root, app


def test_flag_off_creates_projects_exactly_as_before(talk, monkeypatch):  # noqa: F811
    client, root, app, _ = talk
    monkeypatch.setattr(provider, "chat", DeskWriter())
    body = get(client, root, create_desk(client, root).json()["id"])
    with app.state.session_factory() as session:
        record = session.get(EcomVideoProjectRecord, body["id"])
        assert "stability" not in record.settings
        assert "canon" not in (record.product or {})
    skip = client.post(
        root + f"/projects/{body['id']}/shots/{body['shots'][1]['id']}/skip"
    )
    assert skip.status_code == 404


@needs_ffmpeg
def test_a_failed_shot_can_be_skipped_and_the_rest_composed(stable, monkeypatch):
    client, root, app = stable
    body = get(client, root, create_desk(client, root).json()["id"])
    pid = body["id"]
    with app.state.session_factory() as session:
        record = session.get(EcomVideoProjectRecord, pid)
        assert record.settings["stability"] == "canon"
        assert record.product["canon"]["standard"] == record.files["product_images"][0]
    assert produce(client, root, pid).status_code == 200
    run_clips(app, monkeypatch, pid, fail=(2,))
    failed = get(client, root, pid)
    assert failed["produce"]["stage"] == "failed"
    shots = failed["shots"]
    first = client.post(root + f"/projects/{pid}/shots/{shots[0]['id']}/skip")
    assert first.status_code in (409, 422)  # 第 1 镜成功了也不能跳
    ready = client.post(root + f"/projects/{pid}/shots/{shots[1]['id']}/skip")
    assert ready.status_code == 409  # 没失败的不能跳
    skipped = client.post(root + f"/projects/{pid}/shots/{shots[2]['id']}/skip")
    assert skipped.status_code == 200, skipped.text
    done = get(client, root, pid)
    assert done["shots"][2]["video_status"] == flow.SKIPPED
    assert done["produce"]["stage"] == "ready" and done["final_status"] == "ready"
    with app.state.session_factory() as session:
        record = session.get(EcomVideoProjectRecord, pid)
        script = record.analysis["script"]
        assert script["skipped"] == [2]
        assert script["shots"][2].get("used") is None  # 跳过的镜头没进成片
        assert script["shots"][3].get("used") is not None
