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
from app import ecom_talk_script as scripts
from app import ecom_talk_usage as usage
from app import ecom_talk_use as use_kit
from app import ecom_video_provider as provider
from app import gen_compose, gen_project_billing, gen_retry
from app.ecom_video_models import EcomVideoProjectRecord
from app.ecom_video_provider import EcomVideoError
from app.gen_compose import Clip
from tests.test_ecom_talk_desk import DeskWriter, create_desk
from tests.test_ecom_talk_flow import START, get, live, produce, run_clips
from tests.test_ecom_talk_koubo import FOUND
from tests.test_ecom_talk_script import create, filler, talk  # noqa: F401
from tests.test_ecom_video_scenarios import FFMPEG
from tests.test_gen_compose import SIZE, make_clip
from tests.test_gen_project_billing import account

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

    def draw(_settings, prompt, references, aspect, _model, fail_fast=False):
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
    # 特写段从近景放大 1.35 倍（12-05 用户定的上限），后一段回到整幅
    assert desk.cuts(merged, 1) == [(1, 1.35, 0.5, 0.55), (3, 1.0, 0.5, 0.55)]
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
            talking = beat.kind == koubo.TALK
            lines.append(
                {
                    "text": text,
                    "action": "用手指了指桌上的杯子" if talking else "手指点一下杯身",
                    "point": None if talking else "杯盖带提手",
                    "shows": lines_kit.HOLDING if talking else lines_kit.HANDS_ON,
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
    assert "不拿起、不碰商品" in prompt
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


def test_koubo_on_desk_close_up_keeps_the_whole_product():
    """商品摆在桌上（第四轮）：主播镜头近景少推一点、贴底裁，商品整个留在画面里。
    数字取 12-05 第四轮小样两张主播首帧（864x1536）：商品约 77%–95% 高，眼睛约 25%。"""
    script = {
        "plan": "full",
        "on_desk": True,
        "shots": [
            {"kind": koubo.TALK, "lines": [0, 1, 2]},
            {"kind": koubo.CLOSE, "lines": [3, 4]},
        ],
    }
    assert koubo.cuts(script, 0) == [(1, *koubo.DESK_TALK_ZOOM)]
    assert koubo.cuts(script, 1) == [(4, *koubo.INSERT_ZOOM)]  # 插入镜头不变
    zoom, cx, cy = koubo.DESK_TALK_ZOOM
    assert 1.0 < zoom <= gen_compose.ZOOM_MAX
    width, height = 720, 1280
    filters = gen_compose.cut_filters(
        0, Clip(Path("x.mp4"), 6.0, cuts=((2.0, zoom, cx, cy),)), width, height
    )
    crop = next(f for f in filters if "crop=" in f).split("crop=")[1].split(",")[0]
    w, h, x, y = (int(v) for v in crop.split(":"))
    assert y + h == height  # 贴着底边
    assert y <= 0.95 * height - 0.18 * height  # 商品（77%–95%）整个在里面
    assert y < 0.2 * height  # 眼睛（约 25%）还在
    assert x <= 0.27 * width and x + w >= 0.77 * width  # 商品左右也在
    # 原来居中推 1.35：商品下沿出了画面
    old = gen_compose.cut_filters(
        0, Clip(Path("x.mp4"), 6.0, cuts=((2.0, *koubo.TALK_ZOOM),)), width, height
    )
    crop = next(f for f in old if "crop=" in f).split("crop=")[1].split(",")[0]
    _w, h, _x, y = (int(v) for v in crop.split(":"))
    assert y + h < 0.95 * height
    # 第三轮的稿子（没有 on_desk）照旧
    assert koubo.cuts({**script, "on_desk": None}, 0) == [(1, *koubo.TALK_ZOOM)]


def test_on_desk_talk_captions_sit_above_the_product():
    """12-06 总控：商品摆桌上的主播镜头，字幕挪到商品上方，中景和近景都不压住；
    插入镜头和别的稿子照旧。"""
    script = {
        "plan": "full",
        "on_desk": True,
        "shots": [
            {"kind": koubo.TALK, "lines": [0, 1, 2]},
            {"kind": koubo.CLOSE, "lines": [3, 4]},
        ],
    }
    assert koubo.caption_clear(script, 0) == koubo.DESK_PRODUCT_TOP
    assert koubo.caption_clear(script, 1) is None
    assert koubo.caption_clear({**script, "on_desk": None}, 0) is None
    zoom, cx, cy = koubo.DESK_TALK_ZOOM
    clips = [
        Clip(Path("talk.mp4"), 6.0, cuts=((2.0, zoom, cx, cy),), clear_from=0.75),
        Clip(Path("insert.mp4"), 4.0, cuts=((1.0, *koubo.INSERT_ZOOM),)),
    ]
    mid = gen_compose.caption_bottom(clips, 1.0)
    close = gen_compose.caption_bottom(clips, 3.0)
    assert mid == gen_compose.CAPTION_CLEAR_BOTTOM  # 中景：底边约 68%
    # 近景：按裁切后的画面算，商品上沿 (0.75 - 1/6) × 1.2 = 0.70，字幕再往上留 4%
    assert close == pytest.approx((0.75 - (1 - 1 / zoom)) * zoom - 0.04)
    for bottom, product_top in ((mid, 0.75), (close, (0.75 - (1 - 1 / zoom)) * zoom)):
        assert bottom < product_top
    assert gen_compose.caption_bottom(clips, 7.0) is None  # 插入镜头照常
    # 一页跨了中景和近景：取更靠上的那个
    assert gen_compose.page_bottom(clips, 1.0, 3.0) == close
    assert gen_compose.page_bottom(clips, 6.5, 8.0) is None
    # 画面里的位置：有限制时下沿落在限制处；没有照旧
    assert gen_compose.caption_y(1280, 120, 0.68) == round(1280 * 0.68) - 120
    assert gen_compose.caption_y(1280, 120, None) == gen_compose.caption_top(1280, 120)
    assert gen_compose.caption_top(1280, 120) + 120 > 0.75 * 1280  # 原来会压住


def test_with_cuts_marks_the_on_desk_talk_clip(tmp_path):
    rules = features.rules_for("koubo", "full")
    script = {**timeline(), "plan": "full", "on_desk": True}
    script["shots"][0]["kind"] = koubo.TALK
    clips = [
        Clip(tmp_path / f"{i}.mp4", spec["need"])
        for i, spec in enumerate(script["shots"])
    ]
    out = flow.with_cuts(rules, script, clips, Clip)
    assert out[0].clear_from == koubo.DESK_PRODUCT_TOP
    assert out[0].cuts == ((2.0, *koubo.DESK_TALK_ZOOM),)
    assert out[1].clear_from is None and out[2].clear_from is None
    # 第三轮的稿子（没有 on_desk）不挪字幕
    script["on_desk"] = None
    assert flow.with_cuts(rules, script, clips, Clip)[0].clear_from is None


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
        (2.0, 3.0, 1.35, 0.5, 0.55),  # 要 1.5 倍也只放大到上限 1.35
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
    # 页头和成片卡片按成片实际时长写（12-06：跳过一镜后还写「约 25 秒」）
    final_seconds = done["script"]["final_seconds"]
    assert isinstance(final_seconds, float) and final_seconds > 0
    assert final_seconds == script["final_seconds"]
    assert flow.SKIPPED == "skipped"  # 页面 shotSkipped 认这个值


# ------------------------------------------------------------ 正式接入（12-05 第二轮）


def test_a_refused_white_standard_is_sent_once_more_as_is(made, monkeypatch):
    calls, directory = made
    calls["answer"] = answer(*MESSY[:3], item("front", 6), MESSY[4])
    monkeypatch.setattr(canon_kit, "MAKE_RETRY_WAIT", 0)
    prompts: list[str] = []

    def refuse(_settings, prompt, _references, _aspect, _model, fail_fast=False):
        prompts.append(prompt)
        raise provider.ImageRejected("ECOM_VIDEO_IMAGE_REJECTED", "审核", final=True)

    monkeypatch.setattr(provider, "storyboard_image", refuse)
    with pytest.raises(provider.ImageRejected):
        canon_kit.prepare(None, directory, NAMES, model="m")  # type: ignore[arg-type]
    # 原样再发 1 次，不改提示词；还不行就照旧报错
    assert len(prompts) == 2 and prompts[0] == prompts[1]


def fallback_settings(tmp_path, on=True):
    from tests.test_ecom_frame_fallback import settings_of

    return settings_of(tmp_path, on=on)


@pytest.mark.parametrize(
    "error",
    [
        provider.ImageUnreachable("ECOM_VIDEO_IMAGE_UNAVAILABLE", "连不上"),
        EcomVideoError("ECOM_VIDEO_IMAGE_UNAVAILABLE", provider.IMAGE_BUSY_MESSAGE),
        EcomVideoError(provider.QUOTA_CODE, "额度"),
    ],
    ids=["unreachable", "busy", "quota"],
)
def test_a_white_standard_switches_to_the_fallback_route(
    made, monkeypatch, tmp_path, error
):
    """12-06 走查：主通道出不了时，合成标准图和首帧一样切备用，不卡在写稿。"""
    calls, directory = made
    calls["answer"] = answer(*MESSY[:3], item("front", 6), MESSY[4])
    fast: list[bool] = []

    def down(_settings, _prompt, _references, _aspect, _model, fail_fast=False):
        fast.append(fail_fast)
        raise error

    backup: list[str] = []

    def fallback(_settings, _prompt, references, aspect, **_kwargs):
        backup.append(aspect)
        return b"\x89PNG\r\n\x1a\n" + b"1" * 32

    monkeypatch.setattr(provider, "storyboard_image", down)
    monkeypatch.setattr(provider, "fallback_image", fallback)
    settings = fallback_settings(tmp_path)
    canon = canon_kit.prepare(settings, directory, NAMES, model="m")
    assert canon["source"] == canon_kit.MADE and canon["confirm"] == canon_kit.PENDING
    assert (directory / canon["standard"]).read_bytes().endswith(b"1" * 32)
    assert fast == [True] and backup == ["16:9"]  # 主通道只发一次，备用出横图


def test_a_white_standard_without_the_switch_fails_as_before(
    made, monkeypatch, tmp_path
):
    calls, directory = made
    calls["answer"] = answer(*MESSY[:3], item("front", 6), MESSY[4])
    fast: list[bool] = []

    def down(_settings, _prompt, _references, _aspect, _model, fail_fast=False):
        fast.append(fail_fast)
        raise EcomVideoError("ECOM_VIDEO_IMAGE_UNAVAILABLE", "x")

    monkeypatch.setattr(provider, "storyboard_image", down)
    monkeypatch.setattr(
        provider, "fallback_image", lambda *a, **k: pytest.fail("not expected")
    )
    with pytest.raises(EcomVideoError):
        canon_kit.prepare(
            fallback_settings(tmp_path, on=False), directory, NAMES, model="m"
        )
    assert fast == [False]
    # 审核拒绝：开了备用也不切，照旧原样再发 1 次后报错
    monkeypatch.setattr(canon_kit, "MAKE_RETRY_WAIT", 0)
    review = provider.ImageRejected("ECOM_VIDEO_IMAGE_REJECTED", "审核", final=True)

    def refuse(_settings, _prompt, _references, _aspect, _model, fail_fast=False):
        fast.append(fail_fast)
        raise review

    monkeypatch.setattr(provider, "storyboard_image", refuse)
    with pytest.raises(provider.ImageRejected):
        canon_kit.prepare(fallback_settings(tmp_path), directory, NAMES, model="m")
    assert fast == [False, True, True]


def test_a_box_with_sachets_keeps_a_part_picture(made):
    calls, directory = made
    raw = json.loads(answer(*MESSY))
    raw.update(kit="独立的小袋，印着柠檬", part=3)
    calls["answer"] = json.dumps(raw)
    canon = canon_kit.prepare(None, directory, NAMES, model="m")  # type: ignore[arg-type]
    assert canon["standard"] == "front.png" and canon["part"] == "pair.png"
    product = {"canon": canon}
    # 首帧和核对：标准图 + 部件图；部件图那张不再算「没用上」
    assert canon_kit.frame_products(product, directory) == [
        directory / "front.png",
        directory / "pair.png",
    ]
    shown = canon_kit.public(product)
    assert shown["part"] == "pair.png" and "pair.png" not in shown["dropped"]
    assert {row["file"]: row["why"] for row in shown["unused"]} == {
        "box.png": "外包装",
        "back.png": "背面或侧面",
    }
    # 没说有部件的，part 不算数
    raw.update(kit="", part=3)
    calls["answer"] = json.dumps(raw)
    plain = canon_kit.prepare(None, directory, NAMES, model="m")  # type: ignore[arg-type]
    assert plain["part"] is None


def test_the_clip_check_has_two_levels(monkeypatch, tmp_path):
    # 12-05 第三轮用户定：大变才不过（重出），小变算过、只记一笔
    seen: dict[str, Any] = {}

    def chat(_settings, system, text, images=None, **_kwargs):
        seen["system"], seen["text"] = system, text
        seen["images"] = [Path(p).name for p in images]
        return seen["reply"]

    def reply(*changes: tuple[int, str, str]) -> str:
        return json.dumps(
            {
                "changes": [{"frame": f, "type": t, "what": w} for f, t, w in changes],
                "note": "x",
            }
        )

    monkeypatch.setattr(provider, "chat", chat)
    frames = [tmp_path / f"{k}.jpg" for k in ("head", "mid", "tail")]
    standard = [tmp_path / "front.png"]
    check = canon_kit.clip_check
    seen["reply"] = json.dumps({"changes": [], "note": "无"})
    assert check(None, standard, frames) == canon_kit.ClipVerdict()  # type: ignore[arg-type]
    assert seen["system"] == canon_kit.CLIP_SYSTEM
    assert seen["images"] == ["front.png", "head.jpg", "mid.jpg", "tail.jpg"]
    # 第二轮被标记的那类（浮雕的脸多了嘴巴、多了凸片、多一处小标识）：都是小变
    seen["reply"] = reply(
        (2, "浮雕图案", "盖子上的羊脸多了嘴巴"),
        (3, "部件角度", "盖子底部多出凸片"),
        (1, "小字", "右下多了一处「80抽」"),
    )
    verdict = check(None, standard, frames)  # type: ignore[arg-type]
    assert verdict.big == "" and "羊脸多了嘴巴" in verdict.small
    # 大变：品牌字、主色、外形、部件数量、换了商品
    for kind in ("品牌字", "主色", "外形", "部件数量", "部件变色", "换了商品"):
        seen["reply"] = reply((2, kind, "变了"), (1, "光影", "反光"))
        verdict = check(None, standard, frames)  # type: ignore[arg-type]
        assert (
            verdict.big == f"{kind}：第2帧变了" and verdict.small == "光影：第1帧反光"
        )
    # 总控验收收紧：白色单色浮雕盖变成米色、粉色的彩色印刷卡通（第二轮口播第 3 镜）
    # 是大变；同色浮雕多了嘴、凸片（第二轮桌拍第 1 镜）仍是小变
    assert "部件变色" in canon_kit.CLIP_BIG and "浮雕图案" in canon_kit.CLIP_SMALL
    assert "单色浮雕变成彩色图案" in canon_kit.CLIP_SYSTEM
    seen["reply"] = reply((3, "部件变色", "白色浮雕羊脸盖变成米色粉色彩色卡通"))
    assert check(None, standard, frames).big  # type: ignore[arg-type]
    seen["reply"] = reply((2, "浮雕图案", "同色浮雕羊脸多了嘴巴"))
    assert not check(None, standard, frames).big  # type: ignore[arg-type]
    # 认不出的种类按小变；说明多给的一句带进用户消息
    seen["reply"] = reply((1, "别的", "看着怪"))
    note = "拆开以后不算。"
    verdict = check(None, standard, frames, note)  # type: ignore[arg-type]
    assert verdict.big == "" and verdict.small and seen["text"].endswith(note)
    # 看图失败不拦
    monkeypatch.setattr(
        provider,
        "chat",
        lambda *a, **k: (_ for _ in ()).throw(EcomVideoError("X", "x")),
    )
    assert check(None, standard, frames) == canon_kit.ClipVerdict()  # type: ignore[arg-type]


def test_a_small_change_passes_and_is_counted(stable, monkeypatch, tmp_path):
    client, root, app = stable
    pid = get(client, root, create_desk(client, root).json()["id"])["id"]
    settings = app.state.settings.model_copy(update={"ecom_video_mock": False})
    full = features.STABLE[("desk", "full")]
    monkeypatch.setattr(flow.features_table, "of", lambda _settings: full)
    frames = [tmp_path / f"{k}.jpg" for k in ("head", "mid", "tail")]
    for path in frames:
        path.write_bytes(b"j")
    monkeypatch.setattr(flow, "clip_frames", lambda *_a: frames)
    verdicts = iter(
        [
            canon_kit.ClipVerdict(small="浮雕图案：第2帧羊脸多了嘴巴"),
            canon_kit.ClipVerdict(big="主色：第1帧绿色变成蓝色", small="光影：反光"),
        ]
    )
    notes: list[str] = []

    def check(_settings, _standards, _frames, note=""):
        notes.append(note)
        return next(verdicts)

    monkeypatch.setattr(flow.canon_kit, "clip_check", check)
    factory = app.state.session_factory
    clip = tmp_path / "clip.mp4"
    assert flow.clip_problem(factory, settings, pid, "s1", clip, 5) == ""
    assert flow.clip_problem(factory, settings, pid, "s2", clip, 5) == (
        "主色：第1帧绿色变成蓝色"
    )
    totals = usage.totals(flow.pipeline.project_dir(settings, pid))
    assert totals["clip_checks"] == 2 and totals["clip_minors"] == 1
    assert notes == ["", ""]  # 这条稿子没记消耗品种类：按展示类


def test_a_drifted_clip_is_redone_once_on_the_same_hold():
    assert gen_retry.CLASS_OF["drift"] == "drift" and gen_retry.LIMITS["drift"] == 1
    assert gen_retry.WAITS["drift"] == (0,)


def test_two_different_hand_actions_are_not_joined():
    # 丙组：「送进包」和「擦手」被并进了同一镜
    script = stored_desk(
        [
            ("近景", "hold", 0, [22]),
            ("特写", "put_in", 1, [11, 12]),
            ("近景", "result", 1, [12, 11]),
            ("中景", "result", 2, [20]),
            ("近景", "point", 2, [12, 10]),
        ]
    )
    assert desk.merge(script)["merged"] == [[0], [1], [2], [3, 4]]
    assert desk.actions_join("result", "result") and desk.actions_join("hold", "put_in")
    assert not desk.actions_join("put_in", "result")


def test_desk_full_keeps_hands_off_the_product():
    raw = {
        "shots": [
            {"op": "pinch", "lines": [{"action": "手指捏一下包装边"}]},
            {"op": "point", "lines": [{"action": "手指在旁边指着翻盖"}]},
            {"op": "result", "lines": [{"action": "手指摸过浮雕"}]},
        ]
    }
    _total, problems = desk.full_script_problems(raw, 30, {})
    assert any("pinch" in p for p in problems)
    assert any("镜头 1 的动作里有「捏」" in p for p in problems)
    assert any("镜头 3 的动作里有「摸」" in p for p in problems)
    assert not any("镜头 2 的动作里" in p for p in problems)
    found = {"admit": {"mode": desk.STANDARD}}
    assert desk.HANDS_OFF in desk.full_system_prompt(35, found)
    assert desk.HANDS_OFF not in desk.system_prompt(35, found)
    rules = features.of({"feature": "desk", "stability": "full"})
    assert rules.system_prompt is desk.full_system_prompt and rules.check_clip
    assert not features.of({"feature": "desk", "stability": "canon"}).check_clip
    assert not features.DESK.check_clip and not features.KOUBO.check_clip


def test_desk_full_prompts_say_hold_or_point_beside():
    script = stored_desk(WIPES, light="窗光", hand="一双手", scene={"text": "木桌"})
    for spec in script["shots"]:
        spec.update(state="湿巾包放在桌上", view="桌面")
    for number, line in enumerate(script["lines"]):
        line.update(action="手在旁边指", start=number * 2.0, end=number * 2.0 + 1.8)
    old = desk.frame_prompt(script, 1)
    assert desk.HANDS_OFF_FRAME not in old
    merged = desk.merge(script)
    assert desk.HANDS_OFF_FRAME in desk.frame_prompt(merged, 1)
    assert desk.HANDS_OFF_CLIP in desk.beat_prompt(merged, 1, 8)
    assert desk.HANDS_OFF_CLIP not in desk.beat_prompt(script, 1, 8)


def test_koubo_full_inserts_leave_the_product_on_the_table():
    found = {**FOUND, "target": 28}
    raw = full_koubo()
    raw["shots"][1]["lines"][0]["action"] = "手指摸过盖子上的浮雕"
    problems = koubo.script_problems(raw, 28, found)[1]
    assert any("镜头 2 的动作里有「摸」" in p for p in problems)
    prompt = koubo.system_prompt(28, found)
    assert "沿表面慢慢滑过" not in prompt and "手指不碰" in prompt
    assert "沿表面慢慢滑过" in koubo.system_prompt(35, FOUND)  # 旧规格照旧
    assert "摆弄" not in koubo.FULL_INSERT


def test_the_ruler_counts_the_cut_pictures():
    specs = [
        {"scale": "中景"},
        {
            "scale": "近景",
            "parts": [{"lines": [1], "scale": "特写"}, {"lines": [2], "scale": "近景"}],
        },
        {"scale": "近景"},
    ]
    details = [
        {"cuts": [[2.0, 1.35, 0.5, 0.5]]},
        {"cuts": [[0.0, 1.35, 0.5, 0.55], [2.5, 1.0, 0.5, 0.55]]},
        {},
    ]
    assert flow.picture_scales(specs, details) == [
        "中景",
        "近景",
        "特写",
        "近景",
        "近景",
    ]
    # 12-05 第二轮口播：插入镜头记的是「上手 / 效果」，推近的那段也要算另一种
    koubo_specs = [{"scale": "中景"}, {"scale": "上手"}, {"scale": "效果"}]
    cut = {"cuts": [[2.9, 1.3, 0.5, 0.55]]}
    assert flow.picture_scales(koubo_specs, [cut, cut, cut]) == [
        "中景",
        "近景",
        "上手",
        "上手·推近",
        "效果",
        "效果·推近",
    ]
    # 没切的旧项目：一镜一个画面
    assert flow.picture_scales([{"scale": "近景"}, {"scale": "特写"}], []) == [
        "近景",
        "特写",
    ]


def test_the_catalog_says_about_28_seconds_only_when_the_switch_is_on():
    off = {item["id"]: item for item in flow.features()}
    on = {item["id"]: item for item in flow.features("full")}
    assert off["koubo"]["seconds"] == [35, 18]
    assert on["koubo"]["seconds"] == [28, 18] and on["koubo"]["about_seconds"]
    assert on["desk"]["seconds"] == off["desk"]["seconds"]
    assert on["wear"] == off["wear"]


def test_usage_counts_the_clip_checks_and_redos(tmp_path):
    usage.note(tmp_path, "clip_check", shot="a", passed=False)
    usage.note(tmp_path, "clip_redo", shot="a", seconds=8)
    usage.note(tmp_path, "clip_check", shot="a", passed=True)
    totals = usage.totals(tmp_path)
    assert totals["clip_checks"] == 2 and totals["clip_redos"] == 1
    assert totals["clip_redo_seconds"] == 8


@needs_ffmpeg
def test_three_frames_come_out_of_a_clip(tmp_path, talk):  # noqa: F811
    _client, _root, app, _ = talk
    clip = make_clip(tmp_path / "clip.mp4", 3.0)
    frames = flow.clip_frames(app.state.settings, clip, 3.0, tmp_path)
    assert [p.name for p in frames] == ["head.jpg", "mid.jpg", "tail.jpg"]


@needs_ffmpeg
def test_a_drifted_clip_is_redone_then_marked_and_can_be_skipped(stable, monkeypatch):
    client, root, app = stable
    pid = get(client, root, create_desk(client, root).json()["id"])["id"]
    assert produce(client, root, pid).status_code == 200
    with app.state.session_factory() as session:
        shots = flow._ordered(session, pid)
        target = shots[2].id
    checked: list[str] = []

    def problem(_factory, _settings, _pid, shot_id, clip, _seconds):
        checked.append(shot_id)
        assert clip.is_file()
        return "第 2 帧盖子上的浮雕变平了" if shot_id == target else ""

    monkeypatch.setattr(flow, "clip_problem", problem)
    run_clips(app, monkeypatch, pid)
    # 第 3 镜核对没过：同一笔预扣原样重提了 1 次，还没出片
    with app.state.session_factory() as session:
        again = session.get(flow.EcomVideoShotRecord, target)
        assert again.video_status == "running" and again.video_task_id is None
    engine = flow_engine(app)
    engine.step(target)  # 重新提交
    engine.step(target)  # 出片 → 还是不过 → 留着并标记
    body = get(client, root, pid)
    assert checked.count(target) == 2
    marked = body["shots"][2]
    assert marked["video_status"] == "ready" and "浮雕变平" in marked["drift"]
    assert marked["can_skip"] and not body["shots"][1]["can_skip"]
    assert not body["shots"][0]["can_skip"]  # 第 1 镜是基准，不能跳
    assert body["final_status"] == "ready"
    assert flow.DRIFT_NOTE in body["script"]["shot_notes"][2]
    with app.state.session_factory() as session:
        record = session.get(EcomVideoProjectRecord, pid)
        directory = flow.pipeline.project_dir(app.state.settings, pid)
        totals = usage.totals(directory)
        assert totals["clip_redos"] == 1 and totals["video_resubmits"] >= 1
        assert (
            record.analysis["script"]["shots"][2]["drift_clip"] == marked["video_file"]
        )
    skipped = client.post(root + f"/projects/{pid}/shots/{target}/skip")
    assert skipped.status_code == 200, skipped.text
    done = get(client, root, pid)
    assert done["shots"][2]["video_status"] == flow.SKIPPED
    assert done["final_status"] == "ready" and not done["shots"][2]["can_skip"]


def test_a_failed_redo_keeps_the_first_clip_with_its_mark(stable, monkeypatch):
    # 12-05 第二轮小样：重出那次通道报「参考素材上传失败」，原片已删，整镜失败
    client, root, app = stable
    pid = get(client, root, create_desk(client, root).json()["id"])["id"]
    assert produce(client, root, pid).status_code == 200
    with app.state.session_factory() as session:
        target = flow._ordered(session, pid)[1].id
    monkeypatch.setattr(
        flow,
        "clip_problem",
        lambda _f, _s, _p, shot_id, _c, _n: "盖子变了" if shot_id == target else "",
    )
    run_clips(app, monkeypatch, pid)
    directory = flow.pipeline.project_dir(app.state.settings, pid)
    kept = directory / f"drift-{target[:8]}.keep"
    first = kept.read_text(encoding="utf-8")
    assert (directory / first).is_file() and (directory / f"{first}.drift").is_file()
    engine = flow_engine(app)
    engine.step(target)  # 重新提交
    monkeypatch.setattr(
        provider, "video_result", lambda *a, **k: provider.VideoState("failed")
    )
    engine.step(target)  # 重出那次失败 → 用原片收尾，带标记
    body = get(client, root, pid)
    shot = body["shots"][1]
    assert shot["video_status"] == "ready" and shot["video_file"] == first
    assert shot["drift"] == "盖子变了" and shot["can_skip"]
    assert body["final_status"] == "ready" and not kept.exists()
    assert usage.totals(directory)["clip_redos"] == 1


def test_a_redo_that_comes_back_drops_the_first_clip(tmp_path):
    from app import ecom_video_engine as engine_module

    (tmp_path / "clip-aaaaaaaa-1.mp4").write_bytes(b"v")
    (tmp_path / "clip-aaaaaaaa-1.mp4.drift").write_text("x")
    engine_module._kept(tmp_path, "aaaaaaaa-b").write_text("clip-aaaaaaaa-1.mp4")
    engine_module._drop_kept(tmp_path, "aaaaaaaa-b", keep="clip-aaaaaaaa-2.mp4")
    assert list(tmp_path.iterdir()) == []


def flow_engine(app):
    from app.ecom_video_engine import EcomVideoEngine

    return EcomVideoEngine(app.state.session_factory, app.state.settings)


def test_the_project_carries_its_standard_picture(stable):
    client, root, app = stable
    body = get(client, root, create_desk(client, root).json()["id"])
    canon = body["canon"]
    assert canon["standard"] == body["product_images"][0]
    assert canon["source"] == "upload" and canon["confirm"] == "auto"
    assert canon["unused"] == [] and canon["part"] is None
    assert all(shot["can_skip"] is False for shot in body["shots"])


# ------------------------------------------------------------------ 第三轮（12-05）


def test_consumables_are_told_apart_by_category_group_and_name():
    assert use_kit.kind_of("饮料冲调", "冻干柠檬蜂蜜茶") == use_kit.FOOD
    assert use_kit.kind_of("零食") == use_kit.FOOD
    assert use_kit.kind_of("面部护肤", "保湿乳") == use_kit.SKIN
    # 湿巾在品类表里落在母婴用品 / 清洁用品：按商品名认
    assert use_kit.kind_of("母婴用品", "绵禾婴儿手口柔湿巾 80 抽") == use_kit.WIPES
    assert use_kit.kind_of("家居日用收纳", "抽纸 3 层 100 抽") == use_kit.WIPES
    # 展示类、没覆盖的品类：空串
    assert use_kit.kind_of("母婴用品", "宝宝吸管杯") == ""
    assert use_kit.kind_of("个护电器", "电动牙刷") == ""
    assert use_kit.kind_of("3C数码", "蓝牙耳机") == ""
    assert use_kit.kind_of("其他", "") == ""
    found = {"category": "母婴用品", "product": {"name": "婴儿湿巾"}}
    assert use_kit.kind_of_found(found) == use_kit.WIPES
    assert use_kit.of_script({"use": "food"}) == "food"
    assert use_kit.of_script({}) == "" and use_kit.of_script({"use": "x"}) == ""
    assert use_kit.check_note("") == "" and "抽出来的一张" in use_kit.check_note(
        "wipes"
    )


def test_desk_full_lets_consumables_be_used():
    tea = {
        "admit": {"mode": desk.STANDARD},
        "category": "饮料冲调",
        "product": {"name": "冻干柠檬蜂蜜茶"},
    }
    prompt = desk.full_system_prompt(35, tea)
    assert desk.HANDS_OFF not in prompt and "拆袋、倒出、冲泡" in prompt
    assert "steps" in prompt.split("【少碰商品】")[1]
    cup = {**tea, "category": "厨具餐具", "product": {"name": "保温杯"}}
    assert desk.HANDS_OFF in desk.full_system_prompt(35, cup)
    assert desk.full_extras({}, tea)["use"] == use_kit.FOOD
    assert desk.full_extras({}, cup)["use"] == ""
    rules = features.of({"feature": "desk", "stability": "full"})
    assert rules.extras is desk.full_extras and features.DESK.extras is desk.extras
    # 出首帧、出视频按稿子上的 use
    script = stored_desk(WIPES, light="窗光", hand="一双手", scene={"text": "木桌"})
    for spec in script["shots"]:
        spec.update(state="湿巾盖子已掀开、抽出一张", view="桌面")
    for number, line in enumerate(script["lines"]):
        line.update(action="抽出一张", start=number * 2.0, end=number * 2.0 + 1.8)
    used = desk.merge({**script, "use": use_kit.WIPES})
    assert desk.HANDS_OFF_FRAME_USE in desk.frame_prompt(used, 1)
    assert desk.HANDS_OFF_FRAME not in desk.frame_prompt(used, 1)
    clip = desk.beat_prompt(used, 1, 8)
    assert "开盖、抽一张" in clip and desk.HANDS_OFF_CLIP not in clip
    shown = desk.merge(script)  # 展示类（第二轮的稿子没有 use）照旧
    assert desk.HANDS_OFF_CLIP in desk.beat_prompt(shown, 1, 8)


def test_koubo_full_no_longer_opens_consumables():
    """第四轮（12-05 用户定）：口播插入镜头回到第二轮，不按品类放开；拆开、倒出只留给
    桌拍。稿子不再记 use，改记 on_desk。"""
    tea = {
        **FOUND,
        "target": 28,
        "category": "饮料冲调",
        "product": {"name": "冻干柠檬蜂蜜茶", "info": FOUND["product"]["info"]},
    }
    raw = full_koubo()
    inserts = [n for n, beat in enumerate(koubo.FULL) if beat.kind != koubo.TALK]
    raw["shots"][inserts[0]]["lines"][0]["action"] = "手把小袋撕开倒出"
    problems = koubo.script_problems(raw, 28, tea)[1]
    assert any("撕" in p for p in problems) and any("倒出" in p for p in problems)
    prompt = koubo.system_prompt(28, tea)
    assert "拆袋、倒出、冲泡" not in prompt and "开盖、拧开、挤出、倒出" in prompt
    data = koubo.extras(full_koubo(), tea)
    assert "use" not in data and data["on_desk"] is True
    assert "on_desk" not in koubo.extras(full_koubo(), {**tea, "target": 35})


def koubo_script(**changes: Any) -> dict[str, Any]:
    """存好的 full 口播稿（出首帧、出视频用）。"""
    raw = full_koubo()
    lines, shots = [], []
    for spec in raw["shots"]:
        indexes = []
        for line in spec["lines"]:
            indexes.append(len(lines))
            at = len(lines) * 2.0
            lines.append({**line, "index": len(lines), "start": at, "end": at + 1.8})
        shots.append({**spec, "lines": indexes})
    for spec, beat in zip(shots, koubo.FULL, strict=True):
        spec.update(kind=beat.kind, scale=beat.scale)
    script = {
        **raw,
        "plan": "full",
        "scene": {"text": raw["scene"]},
        "shots": shots,
        "lines": lines,
        "on_desk": True,
    }
    script.update(changes)
    return script


def test_koubo_full_talk_shots_keep_the_product_on_the_desk():
    found = {**FOUND, "target": 28}
    talks = [n for n, beat in enumerate(koubo.FULL) if beat.kind == koubo.TALK]
    prompt = koubo.system_prompt(28, found)
    assert "不拿起、不碰商品" in prompt and "第一个举在胸前" not in prompt
    assert "手里拿着商品对着手机镜头讲" in koubo.system_prompt(35, FOUND)  # 旧规格
    # 主播镜头拿起、碰商品（12-06 起）不打回，由代码改成指向或手势示意；只指着讲照旧
    for action, fixed in (
        ("把杯子拿起来给镜头看", koubo.TALK_GESTURE),
        ("手指轻点杯盖", koubo.TALK_POINT),
        ("双手捧着杯子", koubo.TALK_GESTURE),
        ("手摸了摸杯身", koubo.TALK_POINT),
        ("把杯子往前送到镜头前", koubo.TALK_GESTURE),
    ):
        raw = full_koubo()
        raw["shots"][talks[0]]["lines"][0]["action"] = action
        problems = koubo.script_problems(raw, 28, found)[1]
        assert problems == [], action
        assert raw["shots"][talks[0]]["lines"][0]["action"] == fixed, action
        assert raw["action_fixes"] == 1
        assert koubo.extras(raw, found)["action_fixes"] == 1
    raw = full_koubo()
    assert koubo.script_problems(raw, 28, found)[1] == []
    assert "action_fixes" not in raw and "action_fixes" not in koubo.extras(raw, found)
    # 上手不再是主播镜头的 shows
    raw = full_koubo()
    raw["shots"][talks[0]]["lines"][0]["shows"] = lines_kit.HANDS_ON
    assert any("shows 只能是" in p for p in koubo.script_problems(raw, 28, found)[1])
    # 旧规格（35 秒）主播照旧可以拿着、摸
    assert koubo.TALK_SHOWS == (
        koubo.SEND,
        lines_kit.HANDS_ON,
        lines_kit.HOLDING,
        koubo.JUST_TALK,
    )


def test_koubo_on_desk_prompts_fix_the_camera_and_leave_the_product_alone():
    script = koubo_script()
    at_talk, at_insert = 0, 1
    frame = koubo.frame_prompt(script, at_talk)
    assert "坐在桌后" in frame and "不拿、不碰商品" in frame
    assert koubo.HOLD_STEADY not in frame
    clip = koubo.beat_prompt(script, at_talk, 8)
    assert koubo.FIXED in clip and "不拿起、不碰它" in clip
    assert "手里拿着这件商品" not in clip and koubo.STEADY not in clip
    assert koubo.HANDS_OFF_CLIP in koubo.beat_prompt(script, at_insert, 6)
    assert "不推近、不拉远" in koubo.beat_prompt(script, at_insert, 6)
    who = koubo._pronoun(script)
    assert koubo.FULL_INSERT.format(who=who) in koubo.frame_prompt(script, at_insert)
    # 第三轮的稿子（没有 on_desk，带 use）照旧：主播拿稳在胸前，插入按品类放开
    old = koubo_script(on_desk=None, use=use_kit.WIPES)
    assert koubo.HOLD_STEADY in koubo.frame_prompt(old, at_talk)
    assert koubo.STEADY in koubo.beat_prompt(old, at_talk, 8)
    assert koubo.HANDS_OFF_CLIP_USE in koubo.beat_prompt(old, at_insert, 6)


def test_koubo_on_desk_frame_check_says_the_product_is_on_the_desk(
    monkeypatch, tmp_path
):
    seen: list[str] = []

    def chat(_settings, system, _text, _images):
        seen.append(system)
        return "{}"

    monkeypatch.setattr(provider, "chat", chat)
    frame = tmp_path / "frame.png"
    koubo.frame_check(None, koubo_script(), 0, [], frame)  # type: ignore[arg-type]
    koubo.frame_check(None, koubo_script(on_desk=None), 0, [], frame)  # type: ignore[arg-type]
    assert "商品摆在面前的桌上" in seen[0] and "手里拿着这件商品" in seen[1]


def tea_found(**changes: Any) -> dict[str, Any]:
    found = {
        "admit": {"mode": desk.STANDARD, "ops": [{"op": "steps"}, {"op": "result"}]},
        "category": "饮料冲调",
        "product": {"name": "冻干柠檬蜂蜜茶"},
    }
    found.update(changes)
    return found


def test_brewed_drinks_need_two_steps_shots():
    one = {
        "shots": [
            {"op": "hold", "state": "盒子立在桌上", "lines": []},
            {"op": "steps", "state": "小袋撕开，料已在杯底", "lines": []},
            {"op": "result", "state": "两杯冲好并排", "lines": []},
        ]
    }
    problems = desk.full_script_problems(one, 35, tea_found())[1]
    assert any("至少 2 镜用 steps" in p for p in problems)
    two = {
        "shots": [
            *one["shots"][:2],
            {"op": "steps", "state": "冲上水，勺子正在搅", "lines": []},
            one["shots"][2],
        ]
    }
    assert not any(
        "steps" in p for p in desk.full_script_problems(two, 35, tea_found())[1]
    )
    same = {"shots": [*one["shots"][:2], one["shots"][1]]}
    assert any(
        "state 要不一样" in p
        for p in desk.full_script_problems(same, 35, tea_found())[1]
    )
    # 准入里没有 steps（例如零食）、不是食品，都不要求
    snack = tea_found(admit={"mode": desk.STANDARD, "ops": [{"op": "result"}]})
    assert desk.steps_problems(one, snack) == []
    cup = tea_found(category="厨具餐具", product={"name": "保温杯"})
    assert desk.steps_problems(one, cup) == []


def test_steps_shots_are_not_merged_into_one():
    tea = stored_desk(
        [
            ("近景", "hold", 0, [12]),
            ("近景", "steps", 1, [12]),
            ("近景", "steps", 1, [12]),
            ("近景", "steps", 1, [12]),
        ]
    )
    # 第三轮柠檬茶：相邻两步同一个 stage 被并成一镜，只画出了第一步
    assert desk.merge(tea)["merged"] == [[0], [1], [2], [3]]


def test_switch_off_and_old_plans_keep_the_old_rules():
    tea = {**FOUND, "category": "饮料冲调"}
    # 旧规格（开关关时的口播 35 秒）：不放开
    old = koubo.system_prompt(35, tea)
    assert "开盖、拧开、挤出、倒出" in old and "拆袋、倒出、冲泡" not in old
    found = {"admit": {"mode": desk.STANDARD}, "category": "饮料冲调"}
    assert "拆袋、倒出、冲泡" not in desk.system_prompt(35, found)
    assert "use" not in features.DESK.extras({}, {**found, "product": {}})
    # 没被标记的片段、不是讲解项目：视频预扣照常出片就结算
    assert not gen_project_billing.drift_held(None, None, None, None)  # type: ignore[arg-type]


def test_redo_cap_is_half_the_planned_seconds():
    shots = [
        flow.EcomVideoShotRecord(seconds=5, video_status="ready"),
        flow.EcomVideoShotRecord(seconds=8, video_status=flow.SKIPPED),
        flow.EcomVideoShotRecord(seconds=10, video_status="ready"),
    ]
    assert flow.redo_cap(shots) == 11  # (5 + 8 + 10) × 0.5，跳过的按原计划也算


@needs_ffmpeg
def test_no_redo_past_the_cap_and_the_shot_is_marked(stable, monkeypatch):
    client, root, app = stable
    pid = get(client, root, create_desk(client, root).json()["id"])["id"]
    assert produce(client, root, pid).status_code == 200
    with app.state.session_factory() as session:
        shots = flow._ordered(session, pid)
        first, second = shots[1].id, shots[2].id
        seconds = {shot.id: int(shot.seconds) for shot in shots}
        planned = sum(seconds.values())
    # 上限刚好放得下第一镜的重出，第二镜就放不下了
    monkeypatch.setattr(flow, "REDO_SHARE", (seconds[first] + 0.5) / planned)
    monkeypatch.setattr(
        flow,
        "clip_problem",
        lambda _f, _s, _p, shot_id, _c, _n: (
            "主色变了" if shot_id in (first, second) else ""
        ),
    )
    run_clips(app, monkeypatch, pid)
    directory = flow.pipeline.project_dir(app.state.settings, pid)
    totals = usage.totals(directory)
    assert totals["clip_redos"] == 1 and totals["clip_redo_capped"] == 1
    assert totals["clip_redo_seconds"] == seconds[first]
    assert totals["clip_redo_seconds"] <= flow.redo_cap(shots)
    with app.state.session_factory() as session:
        redone = session.get(flow.EcomVideoShotRecord, first)
        capped = session.get(flow.EcomVideoShotRecord, second)
        assert redone.video_status == "running"  # 在重出
        assert capped.video_status == "ready"  # 没重出，直接标记
        assert (directory / f"{capped.video_file}.drift").is_file()


@needs_ffmpeg
def test_skipping_a_marked_shot_gives_its_clip_credits_back(stable, monkeypatch):
    client, root, app = stable
    pid = get(client, root, create_desk(client, root).json()["id"])["id"]
    quote = client.get(root + f"/projects/{pid}/quote").json()
    assert produce(client, root, pid).status_code == 200
    with app.state.session_factory() as session:
        shots = flow._ordered(session, pid)
        target = shots[2].id
        prices = {
            shot.id: flow._video_price(str(shot.video_model), int(shot.seconds))
            for shot in shots
        }
    held = sum(prices.values())
    saved = (
        quote["parts"]["videos"] - held
    )  # 按真实配音取档位省下的（和旧测试同一算法）
    monkeypatch.setattr(flow, "REDO_SHARE", 0.0)  # 不重出，直接标记
    monkeypatch.setattr(
        flow,
        "clip_problem",
        lambda _f, _s, _p, shot_id, _c, _n: "外形变了" if shot_id == target else "",
    )
    run_clips(app, monkeypatch, pid)
    body = get(client, root, pid)
    assert body["final_status"] == "ready" and body["shots"][2]["can_skip"]
    # 被标记的那一镜：视频预扣还扣着、没结算；别的都结了
    assert [h[1:] for h in live(app)] == [("gen_video", "active", prices[target])]
    assert account(app, root) == (
        START - quote["credits"] + saved + prices[target],
        prices[target],
    )
    skipped = client.post(root + f"/projects/{pid}/shots/{target}/skip")
    assert skipped.status_code == 200, skipped.text
    assert live(app) == []
    # 结算 = 报价 - 省下的 - 跳过这一镜的视频
    assert account(app, root) == (
        START - quote["credits"] + saved + prices[target],
        0,
    )
    assert get(client, root, pid)["final_status"] == "ready"


@needs_ffmpeg
def test_a_marked_clip_not_skipped_is_charged_later_or_on_delete(stable, monkeypatch):
    client, root, app = stable
    pid = get(client, root, create_desk(client, root).json()["id"])["id"]
    assert produce(client, root, pid).status_code == 200
    with app.state.session_factory() as session:
        shots = flow._ordered(session, pid)
        target = shots[1].id
        price = flow._video_price(str(shots[1].video_model), int(shots[1].seconds))
    monkeypatch.setattr(flow, "REDO_SHARE", 0.0)
    monkeypatch.setattr(
        flow,
        "clip_problem",
        lambda _f, _s, _p, shot_id, _c, _n: "外形变了" if shot_id == target else "",
    )
    run_clips(app, monkeypatch, pid)
    assert len(live(app)) == 1
    balance = account(app, root)[0]
    # 兜底扫描：还在等用户决定，不动
    gen_project_billing.sweep(app.state.session_factory, app.state.settings)
    assert len(live(app)) == 1
    # 过了决定期：扫描时结算
    monkeypatch.setattr(gen_project_billing, "DRIFT_DECIDE", flow.timedelta(0))
    gen_project_billing.sweep(app.state.session_factory, app.state.settings)
    assert live(app) == [] and account(app, root) == (balance - price, 0)


@needs_ffmpeg
def test_deleting_a_project_charges_a_marked_clip(stable, monkeypatch):
    client, root, app = stable
    pid = get(client, root, create_desk(client, root).json()["id"])["id"]
    assert produce(client, root, pid).status_code == 200
    with app.state.session_factory() as session:
        shots = flow._ordered(session, pid)
        target = shots[1].id
        price = flow._video_price(str(shots[1].video_model), int(shots[1].seconds))
    monkeypatch.setattr(flow, "REDO_SHARE", 0.0)
    monkeypatch.setattr(
        flow,
        "clip_problem",
        lambda _f, _s, _p, shot_id, _c, _n: "外形变了" if shot_id == target else "",
    )
    run_clips(app, monkeypatch, pid)
    balance, reserved = account(app, root)
    assert reserved == price
    assert client.delete(root + f"/projects/{pid}").status_code == 204
    assert live(app) == [] and account(app, root) == (balance - price, 0)


# 12-06 dev 走查：项目 a0fb3afc（绵禾婴儿手口柔湿巾 80 抽）写稿时，模型在人物镜头 1、3
# 的动作里写了「轻点」，整篇被打回、重试 10 分钟后写稿失败。dev 日志只记了打回的原因
# （下面 DEV_REJECTED），没记稿子原文；这篇按那个项目的商品和卖点、照日志里的问题重写，
# 其余条目都合规格：改写前正好是日志里那两条，改写后整篇通过
WIPES_INFO = (
    "珍珠纹加厚，一张就能擦干净\n小羊翻盖，单手就能打开，扣紧不容易变干\n"
    "EDI 纯水，不含酒精和香精\n宝宝吃饭后擦手擦嘴，出门放包里随身带"
)
DEV_REJECTED = [
    "镜头 1 是人物口播，动作里有「轻点」：商品放在桌上，主播不拿起、不碰，"
    "只用手在旁边示意或指向它",
    "镜头 3 是人物口播，动作里有「轻点」：商品放在桌上，主播不拿起、不碰，"
    "只用手在旁边示意或指向它",
]


def wipes_draft() -> dict[str, Any]:
    def line(text: str, action: str, shows: str, point: str | None = None):
        return {"text": text, "action": action, "shows": shows, "point": point}

    held, talk_only = lines_kit.HOLDING, koubo.JUST_TALK
    lid = "小羊翻盖，单手就能打开，扣紧不容易变干"
    pearl = "珍珠纹加厚，一张就能擦干净"
    return {
        "scene": "坐在家里餐桌前，身后是浅色的墙和绿植",
        "light": "白天窗边的自然光",
        "person": "二十八九岁的妈妈，齐肩短发，穿浅灰色针织开衫",
        "hand": "年轻女性的手，浅灰开衫袖口，指甲干净",
        "product_word": "湿巾",
        "point_kinds": [
            {"point": pearl, "kind": "细节"},
            {"point": lid, "kind": "上手"},
        ],
        "shots": [
            {
                "view": "妈妈坐在餐桌后，湿巾放在面前桌上",
                "lines": [
                    line("宝宝吃完饭这包湿巾我是必备", "手指轻点桌上的湿巾包", held),
                    line("珍珠纹加厚一张就能擦干净", "看着镜头点头", talk_only),
                    line("擦小手擦小嘴都很干净", "手指轻点小羊翻盖", held),
                ],
            },
            {
                "view": "桌上湿巾包特写，手在旁边",
                "lines": [
                    line(
                        "小羊翻盖单手一按就能打开很方便",
                        "手指在旁边指着小羊翻盖",
                        "",
                        lid,
                    ),
                    line(
                        "用完扣紧以后湿巾也不容易变干", "手在翻盖旁边比划扣紧", "", lid
                    ),
                ],
            },
            {
                "view": "妈妈坐在餐桌后，湿巾在手边",
                "lines": [
                    line("用的是纯水不含酒精和香精", "手指轻点湿巾包正面", held),
                    line("宝宝小脸擦着我也放心", "看着镜头笑", talk_only),
                    line("出门塞包里随身带着很方便", "双手比划包的大小", talk_only),
                ],
            },
            {
                "view": "宝宝餐椅旁，手抽出一张湿巾",
                "lines": [
                    line(
                        "宝宝吃完饭抽一张擦擦小手小嘴",
                        "手从包里抽出一张湿巾",
                        "",
                        pearl,
                    ),
                    line(
                        "一包八十抽能用挺久的真的划算",
                        "手拿湿巾擦过宝宝小手",
                        "",
                        pearl,
                    ),
                ],
            },
        ],
    }


WIPES_FOUND = {
    **FOUND,
    "category": "母婴用品",
    "target": 28,
    "product": {"name": "绵禾婴儿手口柔湿巾 80 抽", "info": WIPES_INFO},
}


def test_the_dev_draft_with_light_taps_is_fixed_instead_of_sent_back(monkeypatch):
    # 改写之前（老行为）：正好是 dev 日志里打回的那两条
    monkeypatch.setattr(koubo, "fix_talk_actions", lambda _raw, _beats: 0)
    assert koubo.script_problems(wipes_draft(), 28, WIPES_FOUND)[1] == DEV_REJECTED
    monkeypatch.undo()
    raw = wipes_draft()
    _chars, problems = koubo.script_problems(raw, 28, WIPES_FOUND)
    assert problems == []
    actions = [line["action"] for shot in raw["shots"] for line in shot["lines"]]
    assert actions[:3] == [koubo.TALK_POINT, "看着镜头点头", koubo.TALK_POINT]
    assert actions[5] == koubo.TALK_POINT
    # 插入镜头的动作不动（这一版插入镜头不查「拿」，只查手碰表面）
    assert actions[3:5] == ["手指在旁边指着小羊翻盖", "手在翻盖旁边比划扣紧"]
    assert actions[8:] == ["手从包里抽出一张湿巾", "手拿湿巾擦过宝宝小手"]
    assert raw["action_fixes"] == 3
    assert koubo.extras(raw, WIPES_FOUND)["action_fixes"] == 3
    # 别的检查照旧：插入镜头手碰表面、人物镜头送 shows 仍打回
    other = wipes_draft()
    other["shots"][1]["lines"][0]["action"] = "手指掀开小羊翻盖"
    other["shots"][2]["lines"][1]["shows"] = koubo.SEND
    problems = koubo.script_problems(other, 28, WIPES_FOUND)[1]
    assert any("镜头 2 的动作里有「掀」" in p for p in problems)
    assert any("镜头 3 是人物口播，shows 只能是" in p for p in problems)
    assert not any("主播不拿起、不碰" in p for p in problems)


def test_old_spec_talk_shots_still_keep_their_hands_on_the_product():
    found = {**FOUND, "target": 35}
    shots = [{"lines": [{"action": "手指轻点杯盖"}]}]
    assert koubo.fix_talk_actions({"shots": shots}, koubo.STANDARD) == 1
    # 35 秒旧规格 script_problems 不改写
    raw = {"shots": [{"lines": [{"action": "手指轻点杯盖", "text": "杯子"}]}]}
    koubo.script_problems(raw, 35, found)
    assert raw["shots"][0]["lines"][0]["action"] == "手指轻点杯盖"
    assert "action_fixes" not in raw


def test_the_prompt_says_hands_off_first_with_a_right_example():
    prompt = koubo.system_prompt(28, WIPES_FOUND)
    rule = prompt.index("【最重要：人物口播镜头里不碰商品】")
    assert rule < prompt.index("【动作】")
    assert '"action": "用手指向桌上的商品"' in prompt and "- 错误：" in prompt
    assert "【最重要" not in koubo.system_prompt(35, FOUND)  # 旧规格不加


def test_fixed_actions_are_counted_in_usage(tmp_path):
    usage.note(tmp_path, "action_fix", lines=2)
    usage.note(tmp_path, "action_fix", lines=1)
    assert usage.totals(tmp_path)["action_fixes"] == 3


class WipesWriter:
    """写稿给 dev 那篇带「轻点」的稿子；认品类照常。"""

    def __init__(self) -> None:
        self.writes = 0

    def __call__(self, _settings, system, text, images=None, **_kwargs):
        if system == scripts.IDENTIFY_SYSTEM:
            return json.dumps({"category": "母婴用品", "dense_text": False})
        self.writes += 1
        return json.dumps(wipes_draft(), ensure_ascii=False)


def test_a_full_koubo_project_writes_the_dev_draft_first_time(talk, monkeypatch):  # noqa: F811
    client, root, app, _ = talk
    app.state.settings = app.state.settings.model_copy(
        update={"ecom_talk_stability": "full"}
    )
    writer = WipesWriter()
    monkeypatch.setattr(provider, "chat", writer)
    made_project = create(
        client,
        root,
        feature="koubo",
        name="绵禾婴儿手口柔湿巾 80 抽",
        points=WIPES_INFO,
    )
    assert made_project.status_code == 200, made_project.text
    body = get(client, root, made_project.json()["id"])
    assert body["plan_status"] == "planned", body.get("plan_error")
    assert writer.writes == 1  # 一次写成，没有为「轻点」重写
    with app.state.session_factory() as session:
        record = session.get(EcomVideoProjectRecord, body["id"])
        script = record.analysis["script"]
    assert script["action_fixes"] == 3
    actions = [line["action"] for line in script["lines"]]
    assert actions.count(koubo.TALK_POINT) == 3
    directory = flow.pipeline.project_dir(app.state.settings, body["id"])
    assert usage.totals(directory)["action_fixes"] == 3
