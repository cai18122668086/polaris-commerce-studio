"""穿搭上身：功能规则表、穿搭的规格检查和提示词、和手持讲解共用的那条流程。"""

import dataclasses
import json
import re
from typing import Any

import pytest

from app import ecom_talk_features as features
from app import ecom_talk_flow as flow
from app import ecom_talk_script as scripts
from app import ecom_talk_wear as wear
from app import ecom_video_provider as provider
from app.ecom_video_models import EcomVideoProjectRecord
from tests.test_ecom_talk_flow import finished, get, produce, run_clips
from tests.test_ecom_talk_script import builtin, create, filler, talk  # noqa: F401
from tests.test_ecom_video_scenarios import FFMPEG

needs_ffmpeg = pytest.mark.skipif(not FFMPEG, reason="needs ffmpeg")

BODY = {"category": "女装", "dense_text": False, "part": "上装", "gender": "female"}
FEET = {"category": "鞋靴", "dense_text": False, "part": "鞋", "gender": "female"}


def wear_script(seed: int = 1, **changes: Any) -> dict[str, Any]:
    """模型写回来的一份穿搭稿（4 镜，每镜 2 句 × 20 字）；kind / scale 故意乱写。"""
    shots = []
    for position in range(4):
        lines = []
        for k in range(2):
            slot = position * 2 + k
            text = filler(seed, slot, 20)
            if slot == 0:
                text = "开衫" + text[2:]
            lines.append({"text": text, "action": "整理一下衣摆", "tag": "亮相"})
        shots.append(
            {
                "kind": "随便",
                "scale": "近景",
                "view": f"第 {position + 1} 镜的画面",
                "lines": lines,
            }
        )
    script = {
        "scene": "卧室里站在白色衣柜前，旁边是床",
        "light": "白天窗边的自然光",
        "person": "二十五岁左右的女生，黑色齐肩短发，中等身材",
        "outfit": "白色圆领打底衫和浅蓝色直筒牛仔裤",
        "hand": "年轻女性的手，指甲干净",
        "product_word": "开衫",
        "shots": shots,
    }
    script.update(changes)
    return script


class WearWriter:
    """文字模型的替身：认品类（两个功能各自的提示词）和写稿。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.category = "女装"
        self.part = "上装"
        self.count = 0

    @property
    def identified(self) -> int:
        return sum(1 for system, _ in self.calls if system == wear.IDENTIFY_SYSTEM)

    def written(self) -> list[tuple[str, str]]:
        skip = {wear.IDENTIFY_SYSTEM, scripts.IDENTIFY_SYSTEM}
        return [call for call in self.calls if call[0] not in skip]

    def __call__(self, _settings, system, text, images=None, *, timeout=240):
        self.calls.append((system, text))
        if system == wear.IDENTIFY_SYSTEM:
            return json.dumps({"category": self.category, "part": self.part})
        if system == scripts.IDENTIFY_SYSTEM:
            return json.dumps({"category": "厨具餐具", "dense_text": False})
        self.count += 1
        if "穿搭上身" in system:
            return json.dumps(wear_script(self.count))
        from tests.test_ecom_talk_script import make_script

        return json.dumps(make_script(self.count))


@pytest.fixture
def worn(talk, monkeypatch):  # noqa: F811
    client, root, app, _ = talk
    writer = WearWriter()
    monkeypatch.setattr(provider, "chat", writer)
    return client, root, app, writer


def create_wear(client, root, **form):
    data = {
        "feature": "wear",
        "name": "燕麦色粗针织开衫",
        "points": "粗针织，摸起来软糯不扎\nV 领配五颗深棕色纽扣",
        **form,
    }
    return create(client, root, **data)


def stored(app, project_id):
    with app.state.session_factory() as session:
        record = session.get(EcomVideoProjectRecord, project_id)
        return (
            dict(record.settings),
            dict(record.product),
            dict(record.analysis["script"]),
        )


# ------------------------------------------------------------------ 规则表


def test_each_feature_id_has_its_own_rules_and_unknown_ids_are_handheld():
    assert features.get("handheld") is features.HANDHELD
    assert features.get("wear") is features.WEAR
    assert features.get(None) is features.HANDHELD
    assert features.get("demo") is features.HANDHELD  # 没登记规则的不会被建出来
    assert features.of({"feature": "wear"}) is features.WEAR
    assert features.of(None) is features.HANDHELD


def test_wear_is_open_and_the_last_two_are_still_coming():
    by_id = {item["id"]: item for item in flow.features()}
    assert by_id["wear"]["enabled"] and by_id["wear"]["title"] == "穿搭上身"
    assert by_id["wear"]["summary"]
    assert by_id["wear"]["seconds"] == by_id["handheld"]["seconds"] == [30]
    assert "demo" not in by_id and "unbox" not in by_id


def test_handheld_rules_are_the_functions_it_always_used(monkeypatch):
    rules = features.HANDHELD
    assert rules.system_prompt(30, {}) == scripts.system_prompt(30)
    assert rules.follow() == scripts.FOLLOW and rules.guides() is scripts.GUIDES
    assert rules.options(gender="male") == {} and rules.context({"gender": "x"}) == {}
    assert not rules.general_combo(builtin()) and not rules.first_follows_peer
    # 转接在调用时才取模块属性：对 scripts 打桩照常生效
    monkeypatch.setattr(scripts, "script_problems", lambda raw, target: (7, ["x"]))
    assert rules.problems({}, 30, {}) == (7, ["x"])


# ------------------------------------------------------------------ 规格检查


def test_a_good_wear_script_passes_and_the_shot_design_is_fixed_by_position():
    raw = wear_script()
    assert wear.script_problems(raw, 30, {**BODY, "product": {}}) == (160, [])
    assert [s["kind"] for s in raw["shots"]] == [
        "全身亮相",
        "细节特写",
        "侧身走动",
        "正面收尾",
    ]
    scales = [s["scale"] for s in raw["shots"]]
    assert scales == ["全景", "特写", "全景", "中景"]
    assert all(a != b for a, b in zip(scales, scales[1:], strict=False))
    shoes = wear_script()
    assert wear.script_problems(shoes, 30, {**FEET, "product": {}})[1] == []
    assert [s["kind"] for s in shoes["shots"]] == list(wear.SHOE_KINDS)
    assert [s["scale"] for s in shoes["shots"]] == ["近景", "特写", "中景", "近景"]


def _acted(action: str) -> dict[str, Any]:
    raw = wear_script()
    raw["shots"][2]["lines"][1]["action"] = action
    return raw


@pytest.mark.parametrize(
    "action",
    [
        "原地转一圈",
        "转过去展示背面",
        "背对镜头站一下",
        "把开衫脱下来搭在手上",
        "拉开拉链看里面",
    ],
)
def test_turning_the_back_or_taking_it_off_is_sent_back(action):
    _chars, problems = wear.script_problems(_acted(action), 30, BODY)
    assert any("不展示背面" in p for p in problems), problems


@pytest.mark.parametrize(
    "action", ["慢慢转到侧身再转回正面", "朝镜头走两步后站定", "手插进口袋"]
)
def test_side_turns_and_small_moves_are_fine(action):
    assert wear.script_problems(_acted(action), 30, BODY)[1] == []


@pytest.mark.parametrize("action", ["对着镜头说话", "对镜头打招呼", "一边讲解一边摸"])
def test_the_person_may_not_talk(action):
    _chars, problems = wear.script_problems(_acted(action), 30, BODY)
    assert any("人不说话" in p for p in problems), problems


def test_fabric_content_and_sizes_the_seller_did_not_give_are_sent_back():
    raw = wear_script()
    base = raw["shots"][1]["lines"][0]["text"]
    raw["shots"][1]["lines"][0]["text"] = "纯棉" + base[2:]
    raw["shots"][3]["lines"][0]["text"] = "均码" + base[2:]
    product = {"name": "粗针织开衫", "info": "软糯不扎"}
    _chars, problems = wear.script_problems(raw, 30, {**BODY, "product": product})
    text = "；".join(problems)
    assert "「纯棉」" in text and "面料成分" in text
    assert "「均码」" in text and "尺码" in text
    # 用户自己写了的可以说
    given = {"name": "纯棉开衫", "info": "均码，软糯不扎"}
    assert wear.script_problems(raw, 30, {**BODY, "product": given})[1] == []


def test_person_outfit_and_counts_are_required():
    raw = wear_script(person="", outfit=" ")
    raw["shots"][0]["lines"].append({"text": filler(5, 5, 20), "action": "站好"})
    raw["shots"][0]["lines"].append({"text": filler(5, 6, 20), "action": "站好"})
    _chars, problems = wear.script_problems(raw, 30, BODY)
    text = "；".join(problems)
    for expected in ("缺少 person", "缺少 outfit", "镜头 1 有 4 句", "总字数 200"):
        assert expected in text, (expected, problems)
    assert wear.script_problems({"shots": "x"}, 30, BODY) == (0, ["没有 shots 数组"])


# ------------------------------------------------------------------ 场景


def test_clothes_get_a_standing_scene_from_the_pool_and_shoes_a_floor_scene():
    lib = builtin()  # 内置小表没有「靠穿上身」池
    first = wear.pick_scene(lib, "女装", [], 0, BODY)
    assert first["key"] == "wear_bedroom" and first["choices"] == 4
    assert first["use_candidates"] == []
    # 用过的排后面；点「换场景」跳到下一个
    assert wear.pick_scene(lib, "女装", [first["ref"]], 0, BODY)["key"] == "wear_entry"
    assert wear.pick_scene(lib, "女装", [], 1, BODY)["key"] == "wear_entry"
    keys = {wear.pick_scene(lib, "女装", [], n, BODY)["key"] for n in range(4)}
    assert keys == {s["key"] for s in wear.BODY_SCENES}
    feet = wear.pick_scene(lib, "鞋靴", [], 0, FEET)
    assert feet["key"] == "wear_rug" and feet["choices"] == 3
    assert "小腿以下" in feet["scene"]


def test_the_scene_pool_is_used_when_it_has_standing_scenes():
    lib = builtin()
    pool = {
        **lib.scene_pool,
        "pools": {
            **lib.scene_pool["pools"],
            "靠穿上身": {
                "scenes": [
                    {
                        "key": "stand_mirror",
                        "name": "穿衣镜前自拍",
                        "prompt": "对着穿衣镜自拍",
                    },
                    {
                        "key": "stand_door",
                        "name": "门前、走廊或墙前站立",
                        "prompt": "站在房门前展示上身效果",
                        "props": ["房门和门框"],
                        "variants": ["白墙和深色房门前", "只拍下半身上脚"],
                    },
                    {
                        "key": "stand_bedroom",
                        "name": "卧室或宿舍里站立上身",
                        "prompt": "卧室里站着展示上身效果",
                    },
                ]
            },
        },
    }
    lib = dataclasses.replace(lib, scene_pool=pool)
    picks = [wear.pick_scene(lib, "女装", [], n, BODY) for n in range(2)]
    assert [p["key"] for p in picks] == ["stand_bedroom", "stand_door"]
    assert picks[0]["choices"] == 2  # 穿衣镜前自拍不用
    assert picks[1]["variant"] == "白墙和深色房门前"  # 只拍下半身的变体不给衣服用
    # 鞋不看场景池
    assert wear.pick_scene(lib, "鞋靴", [], 0, FEET)["key"] == "wear_rug"


def test_few_clothing_samples_fall_back_to_the_general_patterns():
    lib = builtin()
    assert wear.group_samples(lib) == {"patterns": 0, "examples": 0}
    assert wear.general_combo(lib) is True
    assert wear.examples(lib, "女装", {}, []) == []
    combo = scripts.choose_combo(
        "女装", {}, [], library=lib, seed="s", general=True, guides=wear.GUIDES
    )
    assert combo["structure"] in wear.STRUCTURE_GUIDE
    assert set(combo["selling"]) <= set(wear.SELLING_GUIDE)
    brief, _quoted = scripts.combo_brief(lib, combo, [], wear.GUIDES)
    assert wear.STRUCTURE_GUIDE[combo["structure"]] in brief


# ------------------------------------------------------------------ 提示词


def _assembled(found: dict[str, Any]) -> dict[str, Any]:
    raw = wear_script()
    chars, problems = wear.script_problems(raw, 30, found)
    assert problems == []
    pick = wear.pick_scene(builtin(), found["category"], [], 0, found)
    script = scripts._assemble(
        raw, chars, target=30, category=found["category"], dense=False, pick=pick
    )
    script.update(wear.extras(raw, found))
    at = 0.0
    for line in script["lines"]:
        line["start"], line["end"] = at, at + 3.4
        at += 3.52
    for spec in script["shots"]:
        spec["need"] = 7.0
    return script


def test_system_prompt_follows_the_part_and_the_gender():
    body = wear.system_prompt(30, BODY)
    assert "穿搭上身" in body and "全身亮相" in body and "虚构的普通女性" in body
    assert "不编面料成分" in body and "不编尺码" in body and "画外音" in body
    assert "背对镜头" in body and "不超过 90 度" in body
    assert "虚构的普通男性" in wear.system_prompt(30, {**BODY, "gender": "male"})
    feet = wear.system_prompt(30, FEET)
    assert "上脚亮相" in feet and "只拍小腿以下" in feet and "全身亮相" not in feet
    lower = wear.system_prompt(30, {**BODY, "part": "下装"})
    assert "从腰部往上一点到脚入镜" in lower


def test_frame_prompts_put_the_garment_on_a_fictional_person():
    script = _assembled(BODY)
    first = wear.frame_prompt(script, 0)
    assert "身上穿着参考图里的这件开衫" in first and script["person"] in first
    assert script["outfit"] in first and "从头到脚完整入镜" in first
    assert wear.FICT in first and wear.MOUTH in first and "纽扣的数量" in first
    assert not first.startswith(wear.FOLLOW)
    detail = wear.frame_prompt(script, 1)
    assert "不拍到脸" in detail and wear.MOUTH not in detail
    assert "周围有" not in detail and "周围有" in first
    feet = _assembled(FEET)
    for index in range(4):
        prompt = wear.frame_prompt(feet, index)
        assert "脚上穿着参考图里的这双" in prompt and "不出现脸" in prompt
        assert wear.MOUTH not in prompt and "鞋底的厚度" in prompt
    assert "只拍小腿以下" in wear.frame_prompt(feet, 0)
    lower = _assembled({**BODY, "part": "下装"})
    assert "不拍到脸" in wear.frame_prompt(lower, 3)
    assert wear.MOUTH in wear.frame_prompt(lower, 0)


def test_video_prompts_keep_the_mouth_shut_and_never_show_the_back():
    script = _assembled(BODY)
    for index in range(4):
        prompt = wear.beat_prompt(script, index, 8)
        assert "不背对镜头" in prompt and "不露出后背" in prompt
        assert "没有人说话" in prompt and "不要字幕" in prompt
        ends = [int(end) for end in re.findall(r"–(\d+) 秒：", prompt)]
        assert ends and max(ends) <= 8
        assert ("嘴闭着" in prompt) is (index != 1)
    assert "第 0 秒人就已经在动" in wear.beat_prompt(script, 0, 8)
    assert "结束时正面站稳" in wear.beat_prompt(script, 3, 8)
    feet = wear.beat_prompt(_assembled(FEET), 2, 8)
    assert "不翻过来露出鞋底" in feet and "全程不出现脸" in feet
    assert "嘴闭着" not in feet


def test_options_take_the_model_gender_and_the_narration_switch():
    assert wear.options() == {"gender": "female", "narration": True}
    assert wear.options(gender="male") == {"gender": "male", "narration": True}
    assert wear.options(narration="on")["narration"] is True
    assert wear.options(narration="off")["narration"] is False
    with pytest.raises(ValueError, match="女或男"):
        wear.options(gender="robot")
    with pytest.raises(ValueError, match="加或不加"):
        wear.options(narration="maybe")
    assert wear.context({"gender": "male"}) == {"gender": "male", "narration": True}
    assert wear.context({"gender": "?"}) == {"gender": "female", "narration": True}
    assert wear.context({"narration": False})["narration"] is False


# ------------------------------------------------------------------ 同一条流程


def test_a_wear_project_is_written_with_the_wear_rules(worn):
    client, root, app, writer = worn
    response = create_wear(client, root, gender="male")
    assert response.status_code == 200, response.text
    body = get(client, root, response.json()["id"])
    assert body["mode"] == "talk" and body["feature"] == "wear"
    assert body["scenario_title"] == "穿搭上身"
    assert body["plan_status"] == "planned" and len(body["shots"]) == 4
    assert [s["kind"] for s in body["shots"]] == list(wear.KINDS)
    assert [s["scale"] for s in body["shots"]] == list(wear.SCALES)
    # 模特选了男：页面上的品类跟着显示男装；存下来的（选场景、选话术用的）不动
    assert body["script"]["category"] == "男装"
    assert body["script"]["scene"]["key"] == "wear_bedroom"
    assert body["script"]["scene"]["can_change"] is True
    assert body["script"]["warnings"] == []
    options, product, script = stored(app, body["id"])
    assert options["feature"] == "wear" and options["gender"] == "male"
    assert product["part"] == "上装" and script["part"] == "上装"
    assert script["gender"] == "male" and script["person"] and script["outfit"]
    assert script["category"] == "女装"
    system, text = writer.written()[0]
    assert "穿搭上身" in system and "虚构的普通男性" in system
    assert "这件商品穿戴在：上装。模特：男性。" in text
    assert body["shots"][0]["image_prompt"] == wear.frame_prompt(script, 0)
    # 重写不再看图认一次
    assert writer.identified == 1
    again = client.post(
        root + f"/projects/{body['id']}/script", json={"change": "scene"}
    )
    assert again.status_code == 200, again.text
    changed = get(client, root, body["id"])
    assert changed["script"]["scene"]["key"] == "wear_entry"
    assert writer.identified == 1
    # 手持讲解才有的操作，穿搭上身同样不开放，提示里是自己的名字
    refused = client.post(root + f"/projects/{body['id']}/plan", json={})
    assert refused.status_code == 422
    assert "穿搭上身不支持这个操作" in refused.text


def test_gender_must_be_one_of_the_two_and_handheld_ignores_it(worn):
    client, root, app, _ = worn
    bad = create_wear(client, root, gender="robot")
    assert bad.status_code == 422 and "女或男" in bad.text
    default = create_wear(client, root).json()
    assert stored(app, default["id"])[0]["gender"] == "female"
    hand = create(client, root, gender="male").json()
    options, product, script = stored(app, hand["id"])
    assert options["feature"] == "handheld" and "gender" not in options
    assert "part" not in product and "person" not in script


def test_a_product_that_is_not_worn_is_written_anyway_with_a_note(worn):
    client, root, _app, writer = worn
    writer.category, writer.part = "厨具餐具", "其他"
    response = create_wear(client, root, name="MORI 保温杯")
    assert response.status_code == 200, response.text
    body = get(client, root, response.json()["id"])
    assert body["plan_status"] == "planned"
    assert body["script"]["warnings"][0] == wear.FIT_NOTE


def test_shoes_are_recognised_and_shot_below_the_calf(worn):
    client, root, app, writer = worn
    writer.category, writer.part = "鞋靴", "鞋"
    body = get(client, root, create_wear(client, root, name="小白鞋").json()["id"])
    assert [s["kind"] for s in body["shots"]] == list(wear.SHOE_KINDS)
    assert body["script"]["scene"]["key"] == "wear_rug"
    assert "只拍小腿以下" in body["shots"][0]["image_prompt"]
    assert stored(app, body["id"])[1]["part"] == "鞋"


def test_recent_scripts_are_kept_apart_by_feature(worn):
    client, root, _app, writer = worn
    hand = get(client, root, create(client, root).json()["id"])
    first_line = hand["script"]["lines"][0]["text"]
    create_wear(client, root)
    _system, text = writer.written()[-1]
    assert first_line not in text and "最近几条稿子" not in text
    # 同一个功能的第二条才会看到上一条
    create_wear(client, root)
    assert "最近几条稿子的第一句" in writer.written()[-1][1]
    # 手持讲解的下一条只看手持讲解的
    before = len(writer.written())
    create(client, root)
    hand_text = writer.written()[before][1]
    assert first_line in hand_text and "开衫" not in hand_text


@needs_ffmpeg
def test_wear_runs_the_same_flow_to_the_film_at_the_same_price(worn, monkeypatch):
    client, root, app, writer = worn
    hand = get(client, root, create(client, root).json()["id"])
    body = get(client, root, create_wear(client, root).json()["id"])
    pid = body["id"]
    quote = client.get(root + f"/projects/{pid}/quote").json()
    # 字数一样时，报价和手持讲解一样（同一套计价）
    assert quote == client.get(root + f"/projects/{hand['id']}/quote").json()
    calls = len(writer.calls)
    started = produce(client, root, pid)
    assert started.status_code == 200, started.text
    going = started.json()
    assert going["produce"]["stage"] == "videos"
    assert [s["image_status"] for s in going["shots"]] == ["ready"] * 4
    assert not going["shots"][0]["image_prompt"].startswith(wear.FOLLOW)
    for shot in going["shots"][1:]:
        assert shot["image_prompt"].startswith(wear.FOLLOW)
    for shot in going["shots"]:
        assert "真实穿搭视频" in shot["video_prompt"]
        assert "不背对镜头" in shot["video_prompt"]
        ends = [int(end) for end in re.findall(r"–(\d+) 秒：", shot["video_prompt"])]
        assert ends and max(ends) <= shot["seconds"]
    with app.state.session_factory() as session:
        record = session.get(EcomVideoProjectRecord, pid)
        assert record.settings["video_model"] == flow.pick_model()
    run_clips(app, monkeypatch, pid)
    done = get(client, root, pid)
    assert done["produce"]["stage"] == "ready" and done["final_file"]
    assert len(writer.calls) == calls
    with app.state.session_factory() as session:
        ruler = session.get(EcomVideoProjectRecord, pid).analysis["ruler"]
    # 尺子还是那 8 项；穿搭的镜头设计也满足「相邻景别不同」。
    # 模拟片段是静止的，不看静止那项。
    assert ruler["total"] == 8 and ruler["program"]["shots"] == 4
    for name in ("至少两种景别且相邻不同", "3 秒内说出商品", "合成时没有补帧"):
        assert ruler["checks"][name], ruler["checks"]


@needs_ffmpeg
def test_redoing_the_first_frame_keeps_the_same_person(worn, monkeypatch):
    client, root, app, _ = worn
    body = get(client, root, create_wear(client, root).json()["id"])
    pid = body["id"]
    assert produce(client, root, pid).status_code == 200
    run_clips(app, monkeypatch, pid)
    done = get(client, root, pid)
    assert done["produce"]["stage"] == "ready"
    seen: list[list[str]] = []

    def frame(_settings, prompt, references, aspect, model, fail_fast=False):
        seen.append([path.name for path in references])
        return flow._mock_frame(None, aspect, prompt), None

    monkeypatch.setattr(provider, "storyboard_image", frame)
    monkeypatch.setattr(app.state.settings, "ecom_video_mock", False)
    first = done["shots"][0]
    redo = client.post(root + f"/projects/{pid}/shots/{first['id']}/image")
    assert redo.status_code == 200, redo.text
    monkeypatch.setattr(app.state.settings, "ecom_video_mock", True)
    again = redo.json()["shots"][0]
    assert again["image_file"] != first["image_file"]
    # 带上了第 3 镜（全身、看得到脸）的首帧，而不是只有商品图
    assert again["image_prompt"].startswith(wear.FOLLOW)
    assert seen == [["product-1.png", done["shots"][2]["image_file"]]]


@needs_ffmpeg
def test_redoing_the_first_frame_of_a_handheld_film_is_unchanged(
    talk,  # noqa: F811
    monkeypatch,
):
    client, root, app, _ = talk
    done = finished(client, root, app, monkeypatch)
    first = done["shots"][0]
    redo = client.post(root + f"/projects/{done['id']}/shots/{first['id']}/image")
    assert redo.status_code == 200, redo.text
    again = redo.json()["shots"][0]
    assert again["image_file"] != first["image_file"]
    assert not again["image_prompt"].startswith(scripts.FOLLOW)


# ------------------------------------------------------------------ 不加配音


def silent_script(**changes: Any) -> dict[str, Any]:
    """模型写回来的一份不配音的分镜：4 镜，每镜 2 条画面说明，没有口播。"""
    script = wear_script()
    for position, shot in enumerate(script["shots"]):
        del shot["lines"]
        shot["actions"] = [f"第 {position + 1} 镜先整理衣摆", "再轻轻晃一下身体"]
    script.update(changes)
    return script


class SilentWriter(WearWriter):
    def __call__(self, _settings, system, text, images=None, *, timeout=240):
        if "这一条不配音" in system:
            self.calls.append((system, text))
            self.count += 1
            return json.dumps(silent_script())
        return super().__call__(_settings, system, text, images, timeout=timeout)


@pytest.fixture
def mute(talk, monkeypatch):  # noqa: F811
    client, root, app, _ = talk
    writer = SilentWriter()
    monkeypatch.setattr(provider, "chat", writer)
    return client, root, app, writer


SILENT = {**BODY, "narration": False}


def test_silent_prompt_designs_shots_without_any_narration():
    system = wear.system_prompt(30, SILENT)
    assert "这一条不配音、没有旁白、没有字幕" in system and "口播" in system
    assert "口播总字数" not in system and "text" not in system
    # 镜头设计和加配音时是同一套：亮相、细节、侧身走动、正面收尾
    for kind in wear.KINDS:
        assert kind in system
    assert "恰好 2 条 actions" in system and "成片约 22 秒" in system
    assert "背对镜头" in system and "虚构的普通女性" in system
    assert "上脚亮相" in wear.system_prompt(30, {**FEET, "narration": False})
    # 加配音的提示词没有变
    assert "口播总字数" in wear.system_prompt(30, BODY)


def test_silent_spec_wants_four_shots_of_two_actions_and_no_back_views():
    raw = silent_script()
    assert wear.script_problems(raw, 30, SILENT) == (0, [])
    # 画面说明改成了和口播稿一样的形状，口播是空的；用途和景别按位置写回
    assert [len(shot["lines"]) for shot in raw["shots"]] == [2, 2, 2, 2]
    assert all(line["text"] == "" for shot in raw["shots"] for line in shot["lines"])
    assert [shot["kind"] for shot in raw["shots"]] == list(wear.KINDS)
    bad = silent_script()
    bad["shots"][0]["actions"] = ["只有一条"]
    bad["shots"][2]["actions"] = ["转过去背对镜头", "再转回来"]
    bad["shots"][3]["actions"] = ["对镜头打招呼", "站好"]
    text = "；".join(wear.script_problems(bad, 30, SILENT)[1])
    assert "镜头 1 有 1 条画面说明" in text and "镜头 3" in text and "镜头 4" in text
    assert "背对镜头" in text and "人不说话" in text
    assert wear.action_problem("转一圈给镜头看") and wear.action_problem("讲解面料")
    assert wear.action_problem("手插进口袋再拿出来") == ""


def test_narration_off_writes_a_shot_design_instead_of_a_script(mute):
    client, root, app, writer = mute
    response = create_wear(client, root, narration="off")
    assert response.status_code == 200, response.text
    body = get(client, root, response.json()["id"])
    assert body["plan_status"] == "planned" and body["feature"] == "wear"
    script = body["script"]
    assert script["silent"] is True and script["subtitles"] is False
    assert script["chars"] == 0 and script["target_seconds"] == 22
    assert script["warnings"] == []
    assert len(script["lines"]) == 8
    assert all(line["text"] == "" and line["action"] for line in script["lines"])
    assert [s["kind"] for s in body["shots"]] == list(wear.KINDS)
    # 每镜固定 6 秒档
    assert [s["seconds"] for s in body["shots"]] == [scripts.SILENT_CLIP] * 4
    options, _product, saved_script = stored(app, body["id"])
    assert options["narration"] is False and options["subtitles"] is False
    assert saved_script["silent"] is True
    system, text = writer.written()[0]
    assert "这一条不配音" in system and "这一条不加配音" in text
    assert "【这一条的写法】" not in text  # 话术写法用不上
    # 报价里没有配音
    quote = client.get(root + f"/projects/{body['id']}/quote").json()
    assert quote["parts"]["voice"] == 0
    assert quote["parts"]["videos"] == sum(
        flow._video_price(flow.pick_model(), scripts.SILENT_CLIP) for _ in range(4)
    )
    assert quote["credits"] == quote["parts"]["images"] + quote["parts"]["videos"]


def test_narration_is_on_by_default_and_must_be_on_or_off(mute):
    client, root, app, _ = mute
    default = get(client, root, create_wear(client, root).json()["id"])
    assert default["script"]["silent"] is False and default["script"]["chars"] > 0
    assert stored(app, default["id"])[0]["narration"] is True
    assert create_wear(client, root, narration="maybe").status_code == 422
    # 手持讲解没有这个选项：传了也照常配音
    hand = get(client, root, create(client, root, narration="off").json()["id"])
    assert hand["script"]["silent"] is False and hand["script"]["chars"] > 0
    assert "narration" not in stored(app, hand["id"])[0]


def test_silent_actions_can_be_edited_and_the_first_frame_follows(mute):
    client, root, app, _ = mute
    body = get(client, root, create_wear(client, root, narration="off").json()["id"])
    pid = body["id"]
    url = root + f"/projects/{pid}/script/lines/0"
    changed = client.patch(url, json={"action": "双手插进口袋站好"})
    assert changed.status_code == 200, changed.text
    after = changed.json()
    assert after["script"]["lines"][0]["action"] == "双手插进口袋站好"
    assert "双手插进口袋站好" in after["shots"][0]["image_prompt"]
    assert after["shots"][1]["image_prompt"] == body["shots"][1]["image_prompt"]
    # 不能改成背面或说话；不能改口播（没有口播）；不能是空的
    back = client.patch(url, json={"action": "转过去背对镜头"})
    assert back.status_code == 422 and "背对镜头" in back.text
    assert client.patch(url, json={"text": "加一句口播"}).status_code == 422
    assert client.patch(url, json={"action": "   "}).status_code == 422
    assert client.patch(url, json={}).status_code == 422
    # 有配音的片子不开放改画面说明，改口播照旧
    voiced = get(client, root, create_wear(client, root).json()["id"])
    line = root + f"/projects/{voiced['id']}/script/lines/0"
    assert client.patch(line, json={"action": "站好"}).status_code == 422
    assert client.patch(line, json={"text": "开衫我换了一句"}).status_code == 200


@needs_ffmpeg
def test_silent_film_has_no_voice_no_captions_and_costs_no_voice(mute, monkeypatch):
    client, root, app, writer = mute
    body = get(client, root, create_wear(client, root, narration="off").json()["id"])
    pid = body["id"]
    quote = client.get(root + f"/projects/{pid}/quote").json()
    spoke: list[Any] = []
    real_speak, line_type = flow.voice_api()
    monkeypatch.setattr(
        flow,
        "voice_api",
        lambda: (lambda *a, **k: spoke.append(k) or real_speak(*a, **k), line_type),
    )
    composed: list[dict[str, Any]] = []
    real_compose, clip_type = flow.compose_api()

    def compose(settings, **kwargs):
        composed.append(kwargs)
        return real_compose(settings, **kwargs)

    monkeypatch.setattr(flow, "compose_api", lambda: (compose, clip_type))
    started = produce(client, root, pid)
    assert started.status_code == 200, started.text
    going = started.json()
    # 没有配音这一步：点生成就直接出首帧、排视频
    assert going["produce"]["stage"] == "videos" and spoke == []
    assert [s["seconds"] for s in going["shots"]] == [scripts.SILENT_CLIP] * 4
    for shot in going["shots"]:
        prompt = shot["video_prompt"]
        assert "没有旁白" in prompt and "没有任何人声" in prompt
        assert "0–3 秒：" in prompt and "3–6 秒：" in prompt
    lines = going["script"]["lines"]
    assert lines[0]["start"] == 0 and lines[2]["start"] == scripts.SILENT_NEED
    held = [row for row in _holds(app) if row[1] == flow.VOICE_ACTION]
    assert held == []
    run_clips(app, monkeypatch, pid)
    done = get(client, root, pid)
    assert done["produce"]["stage"] == "ready" and done["final_file"]
    # 合成：没有配音轨、没有字幕，只留环境声
    assert len(composed) == 1
    assert composed[0]["voice"] == [] and composed[0]["captions"] is None
    assert composed[0]["ambient_only"] is True
    assert [clip.need for clip in composed[0]["clips"]] == [scripts.SILENT_NEED] * 4
    with app.state.session_factory() as session:
        record = session.get(EcomVideoProjectRecord, pid)
        ruler = record.analysis["ruler"]
        track = record.analysis["script"]["voice_track"]
    assert track["silent"] is True and track["total"] == 22.0
    assert abs(ruler["program"]["duration"] - 22.0) < 0.5
    # 尺子不查开口、说出商品、语速这三项
    assert "0.5 秒内开口" not in ruler["checks"] and ruler["total"] == 5
    assert ruler["checks"]["时长与目标相差不超过 3 秒"]
    # 扣的就是报价（首帧 + 视频），没有配音那一笔
    settled = [row for row in _holds(app) if row[2] == "settled"]
    assert sum(row[3] for row in settled) == quote["credits"]
    assert not any(row[1] == flow.VOICE_ACTION for row in settled)
    # 成片后：换音色、开关字幕都不开放；单镜重做照常
    for change in ({"voice": flow.VOICE_IDS[1]}, {"subtitles": True}):
        refused = client.patch(root + f"/projects/{pid}/talk", json=change)
        assert refused.status_code == 422 and "没有配音" in refused.text
    locked = client.patch(
        root + f"/projects/{pid}/script/lines/0", json={"action": "站好"}
    )
    assert locked.status_code == 409
    redo = client.post(root + f"/projects/{pid}/shots/{done['shots'][1]['id']}/video")
    assert redo.status_code == 200, redo.text
    run_clips(app, monkeypatch, pid)
    again = get(client, root, pid)
    assert again["produce"]["stage"] == "ready"
    assert again["final_file"] != done["final_file"]
    assert composed[-1]["voice"] == [] and spoke == []


def _holds(app):
    from tests.test_ecom_talk_flow import all_holds

    return all_holds(app)


def test_the_shown_category_follows_the_model_gender_only_for_wear():
    shown = scripts.shown_category
    assert shown({"feature": "wear", "gender": "male", "category": "女装"}) == "男装"
    assert shown({"feature": "wear", "gender": "female", "category": "男装"}) == "女装"
    assert shown({"feature": "wear", "gender": "female", "category": "女装"}) == "女装"
    assert shown({"feature": "wear", "gender": "male", "category": "鞋靴"}) == "鞋靴"
    # 口播带货的出镜人物和商品给谁穿无关；手持讲解没有性别
    assert shown({"feature": "koubo", "gender": "male", "category": "女装"}) == "女装"
    assert shown({"category": "女装"}) == "女装"
    assert shown({}) == ""
