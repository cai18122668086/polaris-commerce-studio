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
from app import ecom_talk_usage as usage
from app import ecom_video_provider as provider
from app import gen_compose, gen_retry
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


# ------------------------------------------------------------ 正式接入（12-05 第二轮）


def test_a_refused_white_standard_is_sent_once_more_as_is(made, monkeypatch):
    calls, directory = made
    calls["answer"] = answer(*MESSY[:3], item("front", 6), MESSY[4])
    monkeypatch.setattr(canon_kit, "MAKE_RETRY_WAIT", 0)
    prompts: list[str] = []

    def refuse(_settings, prompt, _references, _aspect, _model):
        prompts.append(prompt)
        raise provider.ImageRejected("ECOM_VIDEO_IMAGE_REJECTED", "审核", final=True)

    monkeypatch.setattr(provider, "storyboard_image", refuse)
    with pytest.raises(provider.ImageRejected):
        canon_kit.prepare(None, directory, NAMES, model="m")  # type: ignore[arg-type]
    # 原样再发 1 次，不改提示词；还不行就照旧报错
    assert len(prompts) == 2 and prompts[0] == prompts[1]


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


def test_the_clip_check_only_fails_on_a_changed_product(monkeypatch, tmp_path):
    seen: dict[str, Any] = {}

    def chat(_settings, system, _text, images=None, **_kwargs):
        seen["system"], seen["images"] = system, [Path(p).name for p in images]
        return seen["reply"]

    monkeypatch.setattr(provider, "chat", chat)
    same = {"shape": "一致", "color": "一致", "parts": "看不清", "text": "没有文字"}
    seen["reply"] = json.dumps({"frames": [same, same, same], "note": "无"})
    frames = [tmp_path / f"{k}.jpg" for k in ("head", "mid", "tail")]
    standard = [tmp_path / "front.png"]
    assert canon_kit.clip_check(None, standard, frames) == ""  # type: ignore[arg-type]
    assert seen["system"] == canon_kit.CLIP_SYSTEM
    assert seen["images"] == ["front.png", "head.jpg", "mid.jpg", "tail.jpg"]
    flat = {**same, "parts": "变了"}
    seen["reply"] = json.dumps(
        {"frames": [same, flat, same], "note": "第 2 帧浮雕变平"}
    )
    assert canon_kit.clip_check(None, standard, frames) == "第 2 帧浮雕变平"  # type: ignore[arg-type]
    # 看图失败不拦
    monkeypatch.setattr(
        provider,
        "chat",
        lambda *a, **k: (_ for _ in ()).throw(EcomVideoError("X", "x")),
    )
    assert canon_kit.clip_check(None, standard, frames) == ""  # type: ignore[arg-type]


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
