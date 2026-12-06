"""桌拍带货：准入、分镜表、写稿规格（含共用的逐句检查）、开箱头、标题条，以及
和别的功能同一条流程走到成片。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app import ecom_talk_desk as desk
from app import ecom_talk_features as features
from app import ecom_talk_flow as flow
from app import ecom_talk_refs as refs_kit
from app import ecom_talk_script as scripts
from app import ecom_video_provider as provider
from app import gen_compose
from app.ecom_video_models import EcomVideoProjectRecord
from tests.test_ecom_talk_flow import get, produce, run_clips
from tests.test_ecom_talk_script import builtin, create, filler, talk  # noqa: F401
from tests.test_ecom_video_scenarios import FFMPEG, _png
from tests.test_gen_round6 import (  # noqa: F401
    GOOD_IMAGE,
    Answer,
    no_sleep,
    storyboard,
)

needs_ffmpeg = pytest.mark.skipif(not FFMPEG, reason="needs ffmpeg")

POINTS = (
    "格子大小不一，笔、胶带、便利贴都能分开放",
    "格子够深，笔放进去不会倒",
    "底部有防滑垫",
)
PRODUCT = {"name": "奶油白桌面分格收纳盒", "info": "\n".join(POINTS), "price": ""}

ADMIT_RAW = {
    "category": "家居日用",
    "dense_text": False,
    "ops": [
        {
            "point": POINTS[0],
            "op": "put_in",
            "state": "收纳盒里已经放了一半的笔和胶带",
            "action": "把最后一支笔放进格子",
        },
        {
            "point": "格子够深",
            "op": "result",
            "state": "笔都竖着插在深格里",
            "action": "手指轻点笔帽",
        },
        {"point": POINTS[2], "op": "flip", "state": "", "action": "翻过来看底"},
    ],
    "cant": [],
    "fixed_parts": ["隔板"],
}

# 标准版 8 镜 / 短版 6 镜：(景别, op, stage, shows, 卖点下标)
# 手只是拿着、指的镜头只有开头 hold 和一镜 point；其余是过程（put_in）和结果，
# 两个不同的结果画面可以挨着
STANDARD = (
    ("近景", "hold", 0, "拿着展示", None),
    ("特写", "put_in", 1, "上手", 0),
    ("近景", "result", 2, "效果", 0),
    ("特写", "put_in", 2, "上手", 1),
    ("中景", "result", 2, "效果", 1),
    ("近景", "result", 2, "效果", None),
    ("中景", "point", 2, "只讲", 2),
    ("近景", "result", 2, "效果", None),
)
# 短版只用每件商品都能用的动作（没有准入动作时也能过）
SHORT = (
    ("近景", "hold", 0, "拿着展示", None),
    ("特写", "result", 2, "效果", 0),
    ("近景", "result", 2, "效果", None),
    ("特写", "result", 2, "效果", 1),
    ("中景", "result", 2, "效果", None),
    ("近景", "point", 2, "拿着展示", None),
)
UNBOX = (
    ("近景", "hold", 0, "拿着展示", None),
    ("特写", "open_box", 0, "上手", None),
    *STANDARD[2:],
)


def desk_script(rows=STANDARD, seed: int = 1, **changes: Any) -> dict[str, Any]:
    """模型写回来的一份桌拍稿：每镜 2 句 × 12 字（标准版 192 字、短版 144 字）。"""
    shots = []
    for position, (scale, op, stage, shows, point) in enumerate(rows):
        lines = []
        for k in range(2):
            slot = position * 2 + k
            text = filler(seed, slot, 12)
            if slot == 0:
                text = "收纳盒" + text[3:]
            lines.append(
                {
                    "text": text,
                    "action": "手指轻点格子边缘",
                    "shows": shows if k == 0 else "拿着展示",
                    "point": POINTS[point] if point is not None and k == 0 else None,
                }
            )
        shots.append(
            {
                "scale": scale,
                "op": op,
                "state": f"第 {position + 1} 镜的桌面状态",
                "check": f"第 {position + 1} 镜商品的关键状态",
                "stage": stage,
                "view": f"第 {position + 1} 镜的画面",
                "lines": lines,
            }
        )
    raw = {
        "title": ["桌面收纳盒", "笔和胶带分开放"],
        "point_kinds": [
            {"point": POINTS[0], "kind": "功能"},
            {"point": POINTS[1], "kind": "功能"},
            {"point": POINTS[2], "kind": "细节"},
        ],
        "product_word": "收纳盒",
        "scene": "浅木色书桌，旁边有台灯和笔记本",
        "light": "白天窗边的自然光",
        "hand": "年轻女性的双手，浅色短美甲",
        "shots": shots,
    }
    raw.update(changes)
    return raw


def found(mode: str = desk.STANDARD, unbox: bool = False) -> dict[str, Any]:
    admitted = desk.admit(ADMIT_RAW, POINTS)
    admitted["mode"] = mode
    return {"product": PRODUCT, "admit": admitted, "unbox": unbox}


# ------------------------------------------------------------------ 准入


def test_admission_keeps_table_ops_and_lists_what_can_only_be_said():
    admitted = desk.admit(ADMIT_RAW, POINTS)
    assert [(item["point"], item["op"]) for item in admitted["ops"]] == [
        (POINTS[0], "put_in"),
        (POINTS[1], "result"),  # 只写了一半的卖点对回原文
    ]
    # 表外动作（翻面）的卖点只能讲
    assert [item["point"] for item in admitted["cant"]] == [POINTS[2]]
    assert admitted["mode"] == desk.STANDARD
    assert admitted["fixed_parts"] == ["隔板"]


def test_fewer_than_two_shown_points_drop_to_the_short_version():
    raw = {"ops": [{"point": POINTS[0], "op": "hold"}], "cant": []}
    admitted = desk.admit(raw, POINTS)
    assert admitted["mode"] == desk.SHORT  # 通用动作不算能演示
    assert {item["point"] for item in admitted["cant"]} == {POINTS[1], POINTS[2]}
    assert desk.admit({}, POINTS)["mode"] == desk.SHORT
    short = found(desk.SHORT)
    assert desk.target_of(short) == desk.SHORT_SECONDS
    assert len(desk.plan(short)) == 6 and len(desk.plan(found())) == 8


# ------------------------------------------------------------------ 写稿规格


@pytest.mark.parametrize(
    ("rows", "mode"), [(STANDARD, desk.STANDARD), (SHORT, desk.SHORT)]
)
def test_good_scripts_pass(rows, mode):
    raw = desk_script(rows)
    chars, problems = desk.script_problems(raw, 35, found(mode))
    assert problems == []
    assert chars == 24 * len(rows)
    # 每镜写回分镜表里的用途，每句带上这镜的 op
    assert raw["shots"][2]["role"] == desk.PLANS[mode][2][2]
    assert all(line["op"] == rows[2][1] for line in raw["shots"][2]["lines"])


def test_state_going_back_and_an_unfinished_ending_are_sent_back():
    raw = desk_script()
    raw["shots"][6]["stage"] = 0  # 收纳盒又画成空的（护手霜第 4 镜那种倒退）
    problems = desk.script_problems(raw, 35, found())[1]
    assert any("退回去" in item for item in problems)
    assert any("镜头 7 是结尾" in item for item in problems)


def test_generic_ops_are_capped_and_neighbours_differ():
    raw = desk_script()
    raw["shots"][3]["op"] = "pinch"
    raw["shots"][5]["op"] = "point"
    problems = desk.script_problems(raw, 35, found())[1]
    assert any("通用动作用了 4 镜" in item for item in problems)
    raw = desk_script()
    raw["shots"][1]["scale"] = "近景"
    raw["shots"][1]["op"] = "hold"
    problems = desk.script_problems(raw, 35, found())[1]
    assert "镜头 1 和镜头 2 景别相同" in problems
    assert any("同一个动作 hold" in item for item in problems)


def test_function_points_come_from_point_kinds():
    raw = desk_script()
    raw["shots"][2]["lines"][0]["shows"] = "拿着展示"  # 功能卖点没在演示
    assert any("功能卖点" in p for p in desk.script_problems(raw, 35, found())[1])
    # 模型把它标成了「参数」：不再按功能卖点拦
    raw = desk_script(point_kinds=[{"point": POINTS[0], "kind": "参数"}])
    raw["shots"][2]["lines"][0]["shows"] = "拿着展示"
    assert not any("功能卖点" in p for p in desk.script_problems(raw, 35, found())[1])


def test_lay_out_lines_do_not_count_things():
    raw = desk_script()
    raw["shots"][6]["op"] = "lay_out"
    raw["shots"][6]["lines"][0]["text"] = "一共有十二个格子随便放的"
    admitted = found()
    admitted["admit"]["ops"].append(
        {"point": POINTS[2], "op": "lay_out", "state": "", "action": ""}
    )
    problems = desk.script_problems(raw, 35, admitted)[1]
    assert any("不要报具体数量" in item for item in problems)


def test_price_title_and_shot_count():
    raw = desk_script(title=["这个桌面收纳盒真的太好用", "好"])
    raw["shots"] = raw["shots"][:7]
    raw["shots"][1]["lines"][0]["text"] = "价格也不贵真的划算哦"
    problems = desk.script_problems(raw, 35, found())[1]
    assert "镜头数是 7，必须恰好 8 个" in problems
    assert any("title 要两行" in item for item in problems)
    assert "镜头 2 提到了价格，用户没给价格" in problems


def test_prompt_asks_for_point_kinds_at_the_top_level():
    text = desk.system_prompt(35, found())
    kinds = '{"point": "卖点原文", "kind": "功能|体验|细节|参数|场景|价格"}'
    assert f'"point_kinds": [{kinds}]' in text
    assert "恰好 8 个镜头" in text
    assert "恰好 6 个镜头" in desk.system_prompt(25, found(desk.SHORT))


def test_extras_store_mode_speak_only_title_and_kinds():
    raw = desk_script()
    extra = desk.extras(raw, found())
    assert extra["feature"] == desk.FEATURE
    assert extra["mode"] == desk.STANDARD
    assert extra["speak_only"] == [POINTS[2]]
    assert extra["title"] == ["桌面收纳盒", "笔和胶带分开放"]
    assert extra["point_kinds"] == {
        POINTS[0]: "功能",
        POINTS[1]: "功能",
        POINTS[2]: "细节",
    }
    assert extra["target_seconds"] == 35
    assert desk.extras(raw, found(desk.SHORT))["target_seconds"] == 25


def test_title_bar_setting():
    assert desk.options() == {"title_bar": True}
    assert desk.options(title="off") == {"title_bar": False}
    with pytest.raises(ValueError):
        desk.options(title="maybe")
    script = {"title": ["桌面收纳盒", "笔和胶带分开放"]}
    assert desk.title_rows(script, {"title_bar": True}) == script["title"]
    assert desk.title_rows(script, {"title_bar": False}) == []
    assert desk.title_rows({}, {}) == []
    # 别的功能没有标题条
    assert features.HANDHELD.title_rows(script, {}) == []


# ------------------------------------------------------------------ 开箱头


def test_package_photo_makes_the_first_two_shots_an_unboxing():
    rows = desk.plan(found(unbox=True))
    assert [row.get("op") for row in rows[:2]] == ["hold", desk.OPEN_BOX]
    raw = desk_script(UNBOX)
    raw["shots"][1]["op"] = "detail"  # 模型乱写：按分镜表改回开箱
    raw["shots"][1]["state"] = ""
    problems = desk.script_problems(raw, 35, found(unbox=True))[1]
    assert problems == []
    assert raw["shots"][1]["op"] == desk.OPEN_BOX
    assert raw["shots"][1]["state"] == desk.UNBOX_HEAD[1][5]


def _stored(raw: dict[str, Any], unbox: bool) -> dict[str, Any]:
    """存进项目的稿子（_assemble 之后的样子，够首帧和出视频用的那几项）。"""
    lines: list[dict[str, Any]] = []
    shots: list[dict[str, Any]] = []
    for shot in raw["shots"]:
        indexes = []
        for line in shot["lines"]:
            indexes.append(len(lines))
            at = 2.0 * len(lines)
            lines.append(
                {
                    "text": line["text"],
                    "action": line["action"],
                    "start": at,
                    "end": at + 2.0,
                }
            )
        shots.append(
            {
                "scale": shot["scale"],
                "lines": indexes,
                "view": shot["view"],
                "op": shot["op"],
                "state": shot["state"],
                "check": shot.get("check"),
                "stage": shot["stage"],
            }
        )
    return {
        "lines": lines,
        "shots": shots,
        "scene": {"text": "书桌"},
        "light": "自然光",
        "hand": "一双手",
        "unbox": unbox,
        "admit": {"fixed_parts": ["隔板"], "structure": "5 个格子，两端的更宽"},
    }


def test_frames_keep_the_state_moving_forward_and_the_unbox_cut():
    script = _stored(desk_script(UNBOX), unbox=True)
    closed = desk.frame_prompt(script, 0)
    opened = desk.frame_prompt(script, 1)
    later = desk.frame_prompt(script, 3)
    assert desk.PACKAGE_CLOSED in closed and desk.PACKAGE_OPEN not in closed
    assert desk.PACKAGE_OPEN in opened
    assert "前一个镜头里已经是" in later and "不能变回空的" in later
    assert "盒子始终合着" in desk.beat_prompt(script, 0, 5)
    assert "隔板" in desk.beat_prompt(script, 3, 5)
    # 合着的那一镜只带包装照；打开的那一镜带商品图 + 包装照 + 第 1 镜
    products = [Path("p1.png"), Path("p2.png")]
    refs = {refs_kit.PACKAGE: [Path("box.png")]}
    _, first = desk.frame_refs(closed, products, refs, None)
    assert first == [Path("box.png")]
    text, second = desk.frame_refs(desk.FOLLOW + opened, products, refs, Path("f0.png"))
    assert second == [*products, Path("box.png"), Path("f0.png")]
    assert text.startswith(refs_kit.REFS_HEAD) and "第 3 张是包装照" in text
    _, third = desk.frame_refs(desk.FOLLOW + later, products, refs, Path("f0.png"))
    assert third == [*products, Path("f0.png")]


def test_close_ups_and_the_ending_are_checked_against_the_product():
    script = _stored(desk_script(UNBOX), unbox=True)
    checked = [i for i in range(8) if desk.checks_frame(script, i)]
    assert checked == [1, 3, 6, 7]  # 特写 + 最后两镜；合着的包装不核对


# ------------------------------------------------------------------ 整条流程


class DeskWriter:
    """文字模型的替身：桌拍的认品类 + 准入、写稿。"""

    def __init__(self, admit: dict[str, Any] | None = None) -> None:
        self.calls: list[tuple[str, str]] = []
        self.admit = admit or ADMIT_RAW
        self.count = 0

    def __call__(self, _settings, system, text, images=None, *, timeout=240):
        self.calls.append((system, text))
        if system == desk.IDENTIFY_SYSTEM.format(table=desk._table()):
            return json.dumps(self.admit)
        if system == scripts.IDENTIFY_SYSTEM:
            return json.dumps({"category": "厨具餐具", "dense_text": False})
        self.count += 1
        if "桌拍带货" in system:
            rows = SHORT if "恰好 6 个镜头" in system else STANDARD
            if "op 固定用 open_box" in text:
                rows = UNBOX
            return json.dumps(desk_script(rows, self.count))
        from tests.test_ecom_talk_script import make_script

        return json.dumps(make_script(self.count))


@pytest.fixture
def desked(talk, monkeypatch):  # noqa: F811
    client, root, app, _ = talk
    writer = DeskWriter()
    monkeypatch.setattr(provider, "chat", writer)
    return client, root, app, writer


def create_desk(client, root, *, package: bool = False, **form):
    data = {
        "feature": "desk",
        "name": PRODUCT["name"],
        "points": PRODUCT["info"],
        **form,
    }
    if not package:
        return create(client, root, **data)
    files = [
        ("images", ("p.png", _png(), "image/png")),
        ("images", ("box.png", _png(), "image/png")),
    ]
    data["roles"] = "product,package"
    return client.post(root + "/talk/projects", data=data, files=files)


def test_catalog_has_desk_first_and_handheld_only_for_old_projects():
    by_id = {item["id"]: item for item in flow.features()}
    assert [item["id"] for item in flow.features()][:3] == ["desk", "koubo", "wear"]
    assert by_id["desk"]["title"] == "桌拍带货" and by_id["desk"]["enabled"]
    assert by_id["desk"]["seconds"] == [35]
    assert by_id["handheld"]["legacy"] is True and not by_id["desk"]["legacy"]
    assert "demo" not in by_id and "unbox" not in by_id
    assert features.get("desk") is features.DESK
    assert features.DESK.ref_roles == (refs_kit.PACKAGE,)


def test_a_desk_script_shows_its_mode_points_and_title(desked):
    client, root, app, writer = desked
    made = create_desk(client, root)
    assert made.status_code == 200, made.text
    body = get(client, root, made.json()["id"])
    script = body["script"]
    assert script["mode"] == "standard"
    assert script["speak_only"] == [POINTS[2]]
    assert script["title"] == ["桌面收纳盒", "笔和胶带分开放"] and script["title_bar"]
    assert len(body["shots"]) == 8
    second = [line for line in script["lines"] if line["shot"] == 1][0]
    assert (second["point"], second["shows"], second["op"]) == (
        POINTS[0],
        "上手",
        "put_in",
    )
    with app.state.session_factory() as session:
        record = session.get(EcomVideoProjectRecord, body["id"])
        stored = record.analysis["script"]
        assert [shot["stage"] for shot in stored["shots"]] == [0, 1, 2, 2, 2, 2, 2, 2]
        assert record.product["desk_admit"]["mode"] == "standard"
        assert record.settings["title_bar"] is True
    # 重写不再看图：准入结果存在商品上
    looked = sum(1 for system, _ in writer.calls if "桌拍带货」短视频做准备" in system)
    assert (
        client.post(
            root + f"/projects/{body['id']}/script", json={"change": "rewrite"}
        ).status_code
        == 200
    )
    assert (
        sum(1 for system, _ in writer.calls if "桌拍带货」短视频做准备" in system)
        == looked
    )


def test_a_product_with_little_to_show_gets_the_short_version(talk, monkeypatch):  # noqa: F811
    client, root, *_ = talk
    monkeypatch.setattr(
        provider, "chat", DeskWriter({"category": "家居日用", "ops": [], "cant": []})
    )
    body = get(client, root, create_desk(client, root, title="off").json()["id"])
    assert body["script"]["mode"] == "short"
    assert body["script"]["speak_only"] == list(POINTS)
    assert body["script"]["title_bar"] is False
    assert len(body["shots"]) == 6


def test_package_photo_is_only_taken_by_desk(desked):
    client, root, *_ = desked
    made = create_desk(client, root, package=True)
    assert made.status_code == 200, made.text
    body = get(client, root, made.json()["id"])
    assert len(body["product_images"]) == 1 and len(body["package_images"]) == 1
    assert body["script"]["lines"][2]["op"] == "open_box"
    wear = client.post(
        root + "/talk/projects",
        data={
            "feature": "wear",
            "name": "开衫",
            "points": "软",
            "roles": "product,package",
        },
        files=[
            ("images", ("p.png", _png(), "image/png")),
            ("images", ("b.png", _png(), "image/png")),
        ],
    )
    assert wear.status_code == 422
    bad = create_desk(client, root, roles="product,person")
    assert bad.status_code == 422
    assert create_desk(client, root, title="maybe").status_code == 422


@needs_ffmpeg
def test_desk_runs_the_same_flow_to_the_film_with_a_title_bar(desked, monkeypatch):
    client, root, app, _ = desked
    pid = create_desk(client, root).json()["id"]
    titles: list[Any] = []
    real = gen_compose.compose_talk

    def spy(*args, **kwargs):
        titles.append(kwargs.get("title"))
        return real(*args, **kwargs)

    monkeypatch.setattr(gen_compose, "compose_talk", spy)
    started = produce(client, root, pid)
    assert started.status_code == 200, started.text
    going = started.json()
    assert [s["image_status"] for s in going["shots"]] == ["ready"] * 8
    for shot in going["shots"][1:]:
        assert shot["image_prompt"].startswith(desk.FOLLOW)
    for shot in going["shots"]:
        assert "不出现人脸" in shot["video_prompt"]
    run_clips(app, monkeypatch, pid)
    done = get(client, root, pid)
    assert done["produce"]["stage"] == "ready" and done["final_file"]
    assert titles and titles[-1] == ["桌面收纳盒", "笔和胶带分开放"]
    with app.state.session_factory() as session:
        ruler = session.get(EcomVideoProjectRecord, pid).analysis["ruler"]
    assert ruler["program"]["shots"] == 8
    assert ruler["checks"]["镜头数 2–8"]


def test_title_bar_png_fits_the_picture(tmp_path):
    width, height = gen_compose.render_title(
        ["桌面收纳盒", "笔和胶带分开放一眼就找到"], 720, tmp_path / "t.png"
    )
    assert (tmp_path / "t.png").exists()
    assert 0 < width <= 720 and 0 < height < 1280 * 0.25


# ------------------------------------------------------------- 话术组合（防太统一）


def test_combo_follows_the_group_weights_and_skips_price_and_cta():
    library = builtin()
    templates = desk.table(library)["templates"]
    assert desk.group_of(templates, "饮料冲调") == "吃喝冲泡"
    assert desk.group_of(templates, "家居日用收纳") == "日用工具"
    assert desk.group_of(templates, "宠物") == ""
    endings = [
        desk.choose_combo(library, "饮料冲调", PRODUCT, [], f"s{i}", [])["ending"]
        for i in range(200)
    ]
    # 吃喝冲泡这一组 68% 的结尾是劝试或冲
    assert endings.count("劝试或冲") > 100
    combos = [
        desk.choose_combo(library, "家居日用收纳", PRODUCT, [], f"s{i}", [])
        for i in range(200)
    ]
    keys = {c["opening"] for c in combos} | {c["ending"] for c in combos}
    assert not keys & {"价格福利", "价格收尾", desk.CTA}  # 没给价格、不带下单引导
    assert len({c["opening"] for c in combos}) >= 5  # 不是永远同一种开头
    assert all(len(c["selling"]) == 2 for c in combos)
    priced = {**PRODUCT, "price": "29.9 元"}
    assert any(
        desk.choose_combo(library, "饮料冲调", priced, [], f"s{i}", [])["opening"]
        == "价格福利"
        for i in range(200)
    )
    same = desk.choose_combo(library, "饮料冲调", PRODUCT, [], "x", [])
    assert same == desk.choose_combo(library, "饮料冲调", PRODUCT, [], "x", [])


def test_recent_desk_scripts_are_down_weighted_and_rejected_combos_change():
    library = builtin()
    last = {"opening": "直接介绍商品", "ending": "劝试或冲", "selling": ["细节"]}
    recent = [{"combo": last}] * 5
    picks = [
        desk.choose_combo(library, "家居日用收纳", PRODUCT, recent, f"s{i}", [])
        for i in range(200)
    ]
    # 开头不和上一条相同；用了 5 次的结尾几乎抽不到
    assert all(c["opening"] != "直接介绍商品" for c in picks)
    assert sum(c["ending"] == "劝试或冲" for c in picks) < 10
    first = desk.choose_combo(library, "家居日用收纳", PRODUCT, [], "x", [])
    second = desk.choose_combo(library, "家居日用收纳", PRODUCT, [], "x", [first])
    assert second["opening"] != first["opening"]
    assert second["ending"] != first["ending"]


def test_brief_gives_shapes_not_sample_lines_and_lists_recent_firsts():
    library = builtin()
    combo = {
        "group": "日用工具",
        "opening": "悬念反差",
        "ending": "总结感受",
        "selling": ["细节", "使用场景"],
    }
    recent = [{"lines": [{"text": "这个收纳盒我先说结论"}, {"text": "反正我挺满意"}]}]
    brief, quoted = desk.combo_brief(library, combo, recent)
    assert brief.startswith("【这一条的写法】")
    assert "开头：悬念反差" in brief and "看着很普通的{品类词}" in brief
    assert "「细节」「使用场景」" in brief
    assert "「这个收纳盒我先说结论」" in brief and "「反正我挺满意」" in brief
    assert quoted == []


def test_full_table_in_the_library_dir_wins(tmp_path):
    full = json.loads(desk.BUILTIN_TABLE.read_text("utf-8"))
    full["version"] = "desk-full"
    (tmp_path / desk.TABLE).write_text(json.dumps(full, ensure_ascii=False), "utf-8")
    assert desk._read_table(str(tmp_path))["version"] == "desk-full"
    assert desk._read_table("")["version"] == "desk-v1"
    (tmp_path / desk.TABLE).write_text("坏了", "utf-8")
    desk._read_table.cache_clear()
    assert desk._read_table(str(tmp_path))["version"] == "desk-v1"


def test_a_desk_script_uses_the_desk_combo_and_the_next_one_differs(desked):
    client, root, app, writer = desked
    ids = [create_desk(client, root).json()["id"] for _ in range(2)]
    with app.state.session_factory() as session:
        combos = [
            session.get(EcomVideoProjectRecord, pid).analysis["script"]["combo"]
            for pid in ids
        ]
    assert combos[0]["group"] == "" or combos[0]["group"] in {
        "抹涂试色",
        "吃喝冲泡",
        "电器数码",
        "日用工具",
        "穿戴配饰",
    }
    assert combos[1]["opening"] != combos[0]["opening"]
    written = [
        text
        for system, text in writer.calls
        if system.startswith("你在给一条「桌拍带货」短视频写口播稿")
    ]
    assert written and "【这一条的写法】" in written[-1]
    assert "最近几条桌拍的第一句是" in written[-1]


def test_too_similar_desk_scripts_are_rewritten_with_another_combo(talk, monkeypatch):  # noqa: F811
    client, root, app, _ = talk
    writer = DeskWriter()
    same = writer.__call__

    def always_the_same(settings, system, text, images=None, *, timeout=240):
        answer = same(settings, system, text, images, timeout=timeout)
        if "桌拍带货" in system and "写口播稿" in system:
            writer.count = 0  # 每次都写同一份
        return answer

    monkeypatch.setattr(provider, "chat", always_the_same)
    create_desk(client, root)
    pid = create_desk(client, root).json()["id"]
    with app.state.session_factory() as session:
        script = session.get(EcomVideoProjectRecord, pid).analysis["script"]
    assert script["similarity"]["too_similar"]
    assert script["similarity"]["rounds"] == scripts.SIMILAR_ROUNDS


def test_package_photos_are_recognised(monkeypatch):
    monkeypatch.setattr(
        provider, "chat", lambda *a, **k: json.dumps({"roles": ["product", "package"]})
    )
    roles = refs_kit.classify_images(None, [Path("a.png"), Path("b.png")])  # type: ignore[arg-type]
    assert roles == ["product", "package"]
    assert "package" in refs_kit.CLASSIFY_SYSTEM


def _touch_and_neighbours_ok(ops: list[str]) -> None:
    assert sum(op in desk.TOUCH for op in ops) <= desk.GENERIC_MAX == 2
    assert all(a != b or a in desk.SAME_OK for a, b in zip(ops, ops[1:], strict=False))


def test_suggested_ops_touch_twice_at_most_and_neighbours_apart():
    for mode in (desk.STANDARD, desk.SHORT):
        for unbox in (False, True):
            ops = desk.suggested_ops(found(mode, unbox))
            assert len(ops) == len(desk.plan(found(mode, unbox)))
            _touch_and_neighbours_ok(ops)
            assert ops[0] == "hold" and ops[-1] == "point"  # 开头亮相、结尾推荐
    bare = {"product": PRODUCT, "admit": desk.admit({}, POINTS), "unbox": False}
    ops = desk.suggested_ops(bare)
    assert ops == ["hold", "result", "result", "result", "result", "point"]
    assert "op 用 put_in" in desk.user_text(
        PRODUCT, "家居日用收纳", found(), {"name": "书桌", "scene": "书桌"}, "", []
    )
    # 只有 result 一种演示动作：排不出 8 镜，走短版
    only = {
        "ops": [
            {"point": POINTS[0], "op": "result"},
            {"point": POINTS[1], "op": "result"},
        ]
    }
    assert desk.admit(only, POINTS)["mode"] == desk.SHORT


def test_touching_more_than_twice_is_sent_back():
    raw = desk_script()
    raw["shots"][4]["op"] = "lay_out"  # 摆开、手指点着包装：也算摸表面
    problems = desk.script_problems(raw, 35, found())[1]
    assert any("用了 3 镜" in item and "最多 2 镜" in item for item in problems)
    # 两个不同的结果画面、过程的下一步可以挨着；别的动作不行
    raw = desk_script()
    raw["shots"][2]["op"] = "put_in"
    problems = desk.script_problems(raw, 35, found())[1]
    assert any("同一个动作 put_in" in item for item in problems)
    assert not any("同一个动作 result" in item for item in problems)


def test_admission_prompt_steers_to_usage_ops():
    text = desk.IDENTIFY_SYSTEM.format(table=desk._table())
    assert (
        "result（只拍用完的结果）只给「结果本身就是卖点、而且画得出来」的那条用" in text
    )
    # 冷热两杯并排不是前后对比，不要挤进只能讲
    assert "冷水冲的一杯、热水冲的一杯都已冲好" in text and "不要放进 cant" in text


# ------------------------------------------------------------ 降重出率（12-04 第二轮）


def test_each_shot_needs_a_short_product_only_check():
    total, problems = desk.script_problems(desk_script(), 35, found())
    assert not problems, problems
    raw = desk_script()
    raw["shots"][3]["check"] = ""
    raw["shots"][5]["check"] = "盒" * (desk.CHECK_MAX + 1)
    _, problems = desk.script_problems(raw, 35, found())
    assert [p for p in problems if "check" in p] == [
        f"镜头 4 的 check 要写，只说商品本身的关键状态，不超过 {desk.CHECK_MAX} 个字",
        f"镜头 6 的 check 要写，只说商品本身的关键状态，不超过 {desk.CHECK_MAX} 个字",
    ]
    # 开箱头两镜的 check 是固定的
    unboxed = desk_script(UNBOX)
    for shot in unboxed["shots"][:2]:
        del shot["check"]
    _, problems = desk.script_problems(unboxed, 35, found(unbox=True))
    assert not problems, problems
    assert [s["check"] for s in unboxed["shots"][:2]] == list(desk.UNBOX_CHECK)
    prompt = desk.system_prompt(35, found())
    assert '"check": "商品本身的关键状态"' in prompt
    assert "不写手指的位置和姿势" in prompt and "冻干" in prompt


def test_the_check_only_asks_about_the_key_state_and_the_counted_structure(
    monkeypatch, tmp_path
):
    script = _stored(desk_script(), unbox=False)
    asked: list[tuple[str, str]] = []

    def look(_settings, system, text, _images):
        asked.append((system, text))
        return json.dumps({"face": False, "state_ok": True, "note": "无"})

    monkeypatch.setattr(provider, "chat", look)
    frame = tmp_path / "f.png"
    assert desk.frame_check(None, script, 7, [Path("p.png")], frame) == ""  # type: ignore[arg-type]
    system, text = asked[0]
    assert text.startswith("这一镜商品的关键状态：第 8 镜商品的关键状态。")
    assert "商品的结构：5 个格子，两端的更宽" in text
    assert "第 8 镜的桌面状态" not in text  # 整段 state 不给核对员
    assert "包装盒开没开" in system and "不算 state_ok 的理由" in system
    # 12-04 之前的稿子没有 check：退回整段 state
    del script["shots"][7]["check"]
    desk.frame_check(None, script, 7, [Path("p.png")], frame)  # type: ignore[arg-type]
    assert asked[-1][1].startswith("这一镜商品的关键状态：第 8 镜的桌面状态。")


def test_desk_redraws_a_frame_at_most_once(tmp_path):
    (tmp_path / "first.png").write_bytes(b"0")
    drawn: list[str] = []

    def draw(fix):
        drawn.append(fix)
        return b"again", None

    verdicts = ["一", "二", "三"]
    name, _ = flow.checked_frame(
        None,  # type: ignore[arg-type]
        lambda *_args: verdicts.pop(0),
        script={},
        position=0,
        products=[],
        directory=tmp_path,
        name="first.png",
        hosted=None,
        redraw=draw,
        stem="shot-x",
        redos=features.DESK.frame_redos,
    )
    assert features.DESK.frame_redos == desk.FRAME_REDOS == 1 and len(drawn) == 1
    assert flow.unsure_mark(tmp_path / name).read_text(encoding="utf-8") == "二"
    # 别的功能不变
    assert features.KOUBO.frame_redos == flow.FRAME_REDOS == 2
    assert features.KOUBO.frame_anchor is None and features.DESK.frame_anchor


def test_no_overhead_shots_and_frames_count_the_structure():
    # 俯拍去掉了：图片模型不听「正俯拍」
    assert "俯拍" not in desk.SCALES
    for rows in desk.PLANS.values():
        assert all(row[0] != "俯拍" for row in rows)
    assert "俯拍" not in desk.system_prompt(35, found())
    script = _stored(desk_script(), unbox=False)
    assert "商品的结构照商品图数清楚：5 个格子，两端的更宽" in desk.frame_prompt(
        script, 5
    )
    assert "前面的一个镜头" in desk.FOLLOW and "第一个镜头" not in desk.FOLLOW


def test_admission_keeps_the_structure_and_offers_steps():
    raw = {**ADMIT_RAW, "structure": "5 个格子，两端的更宽"}
    assert desk.admit(raw, POINTS)["structure"] == "5 个格子，两端的更宽"
    assert desk.admit(ADMIT_RAW, POINTS)["structure"] == ""
    text = desk.IDENTIFY_SYSTEM.format(table=desk._table())
    assert "steps" in text and "structure" in text and "不写手指的位置和姿势" in text


def test_steps_put_the_brewing_process_up_front():
    tea_points = ("一袋冲一杯", "冷水热水都能冲")
    raw = {
        "ops": [
            {"point": tea_points[0], "op": "steps", "state": "小袋撕开放在空杯旁"},
            {"point": tea_points[1], "op": "stir", "state": "两杯都冲好了"},
        ]
    }
    admitted = desk.admit(raw, tea_points)
    assert admitted["mode"] == desk.STANDARD
    tea = {"product": {"name": "茶", "info": "\n".join(tea_points)}, "admit": admitted}
    # 撕开 → 粉在杯底 → 水加一半，接着搅拌、杯子、两杯，最后推荐
    ops = desk.suggested_ops(tea)
    assert ops == [
        "hold",
        "steps",
        "steps",
        "steps",
        "stir",
        "result",
        "result",
        "point",
    ]
    # 别的演示动作只排 1 镜（tea4 两镜 take_out 都画成手按着小袋）
    assert ops.count("stir") == 1
    only = {
        "ops": [
            {"point": tea_points[0], "op": "steps"},
            {"point": tea_points[1], "op": "result"},
        ]
    }
    lone = {"product": tea["product"], "admit": desk.admit(only, tea_points)}
    lone["admit"]["mode"] = desk.STANDARD
    for row in (ops, desk.suggested_ops(lone)):
        _touch_and_neighbours_ok(row)
    # 两条卖点选了同一个动作：第二个演示动作用下一个不同的
    # （12-04 柠檬茶 stir 用了 3 镜）；lay_out 是手指点着包装，不排进中间
    twice = desk.admit(
        {
            "ops": [
                {"point": POINTS[0], "op": "put_in"},
                {"point": POINTS[1], "op": "lay_out"},
                {"point": POINTS[2], "op": "take_out"},
            ]
        },
        POINTS,
    )
    ops = desk.suggested_ops({"product": PRODUCT, "admit": twice})
    assert ops == [
        "hold",
        "put_in",
        "result",
        "take_out",
        "result",
        "put_in",
        "result",
        "point",
    ]
    prompt = desk.system_prompt(35, found())
    assert "「粉已在杯底」→「水加了一半" in prompt and "最多 2 镜" in prompt


def _frames_by_hand(app, monkeypatch, queue):
    """一个一个跑排队的任务；首帧不走模拟，记下每次带的参考图。"""
    seen: dict[int, list[str]] = {}

    def draw(
        _settings, _directory, position, _why, prompt, references, aspect, _model, **_kw
    ):
        seen[position] = [path.name for path in references]
        return flow._mock_frame(None, aspect, prompt), None

    monkeypatch.setattr(flow, "draw_frame", draw)
    most = 0
    while queue:
        most = max(most, sum(1 for job, _ in queue if job is flow.run_frame))
        job, args = queue.pop(0)
        real = job is flow.run_frame
        monkeypatch.setattr(app.state.settings, "ecom_video_mock", not real)
        job(*args)
    monkeypatch.setattr(app.state.settings, "ecom_video_mock", True)
    return seen, most


@needs_ffmpeg
def test_desk_frames_wait_only_where_the_state_changes(desked, monkeypatch):
    client, root, app, _ = desked
    pid = create_desk(client, root).json()["id"]
    queue: list[tuple[Any, tuple[Any, ...]]] = []
    monkeypatch.setattr(flow, "submit", lambda job, *args: queue.append((job, args)))
    assert produce(client, root, pid).status_code == 200
    seen, most = _frames_by_hand(app, monkeypatch, queue)
    # stage 0、1、2、2、2、2、2、2：第 2 镜等第 1 镜，第 3 镜等第 2 镜，
    # 第 4–8 镜都等第 3 镜，然后一起出
    assert most == 5
    shots = get(client, root, pid)["shots"]
    assert [s["image_status"] for s in shots] == ["ready"] * 8
    assert seen[0] == ["product-1.png"]
    anchors = {1: 0, 2: 1, 3: 2, 4: 2, 5: 2, 6: 2, 7: 2}
    for position, anchor in anchors.items():
        assert seen[position] == ["product-1.png", shots[anchor]["image_file"]]


def test_frame_anchor_is_the_latest_shot_where_the_state_changed():
    def script(stages, ops=None):
        ops = ops or ["result"] * len(stages)
        return {
            "shots": [
                {"stage": stage, "op": op}
                for stage, op in zip(stages, ops, strict=True)
            ]
        }

    tea = script([0, 1, 1, 2, 2, 2, 2, 2])
    assert [desk.frame_anchor(tea, i) for i in range(8)] == [
        None,
        0,
        1,
        1,
        3,
        3,
        3,
        3,
    ]
    # 开箱：打开的那一镜 stage 没变，也算状态变了
    unbox = script(
        [0, 0, 1, 1, 1, 2, 2, 2],
        [
            "hold",
            "open_box",
            "squeeze_spread",
            "result",
            "put_in",
            "point",
            "result",
            "result",
        ],
    )
    assert [desk.frame_anchor(unbox, i) for i in range(1, 8)] == [0, 1, 2, 2, 2, 5, 5]


QUEUE_FULL = Answer(
    488,
    text='{"error":{"message":"queue_full","type":"invalid_request_error",'
    '"param":"","code":"queue_full"}}',
)


def test_a_full_image_queue_says_busy_instead_of_asking_for_a_new_prompt(
    monkeypatch,
    tmp_path,
    no_sleep,  # noqa: F811
):
    channel, run = storyboard(monkeypatch, tmp_path, QUEUE_FULL, GOOD_IMAGE)
    assert run() == (b"img", "https://cdn/frame.png")
    assert len(channel.calls) == 2
    channel, run = storyboard(monkeypatch, tmp_path, QUEUE_FULL)
    with pytest.raises(provider.EcomVideoError) as caught:
        run()
    assert caught.value.code == "ECOM_VIDEO_IMAGE_UNAVAILABLE"
    assert caught.value.message == "图片服务繁忙，请稍后再试。"
    assert "画面描述" not in caught.value.message
    # 首帧那一层把它当成「服务不可用」，隔一会儿原样再发一次
    assert caught.value.code in flow.FRAME_RETRY_CODES
