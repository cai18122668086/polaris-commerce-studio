"""口播带货：功能规则、规格检查和提示词、首帧核对、换声音与对齐、口型精修、共用的那条流程。"""

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from app import ecom_talk_dub as dubbing
from app import ecom_talk_features as features
from app import ecom_talk_flow as flow
from app import ecom_talk_koubo as koubo
from app import ecom_talk_lines as lines_kit
from app import ecom_talk_people as people
from app import ecom_talk_refs as refs_kit
from app import ecom_talk_script as scripts
from app import ecom_talk_usage as usage
from app import ecom_video_provider as provider
from app import gen_billing as billing
from app.ecom_video_models import EcomVideoProjectRecord
from app.ecom_video_provider import EcomVideoError
from app.gen_voice import media_seconds
from tests.test_ecom_talk_flow import (
    START,
    all_holds,
    clip_prices,
    get,
    live,
    produce,
    run_clips,
    saved,
)
from tests.test_ecom_talk_script import (  # noqa: F401
    _png,
    create,
    filler,
    make_script,
    talk,
)
from tests.test_ecom_video_scenarios import FFMPEG
from tests.test_gen_project_billing import account

needs_ffmpeg = pytest.mark.skipif(not FFMPEG, reason="needs ffmpeg")

POINTS = "316 不锈钢内胆\n杯盖带提手"
FOUND = {
    "category": "厨具餐具",
    "dense_text": False,
    "gender": "female",
    "target": 35,
    "product": {"name": "MORI 保温杯", "info": POINTS},
}
# 标准版 7 镜：人物 2 句 × 14 字、插入 1 句 × 18 字、收尾 1 句 × 13 字，共 151 字
STANDARD_CHARS = 151
SHORT_CHARS = 92  # 短版 4 镜：人物 2 × 28 + 插入 2 × 18


def koubo_script(seed: int = 1, target: int = 35, **changes: Any) -> dict[str, Any]:
    """模型写回来的一份口播带货稿（按 ``target`` 的镜头结构）。

    kind / scale 故意乱写（按位置写回去，不靠模型抄对）。讲卖点的句子人物镜头写
    「往镜头前送」，插入镜头的 shows 由镜头定。
    """
    shots = []
    slot = 0
    for position, beat in enumerate(koubo.plan_of(target)[1]):
        size = 14 if beat.kind == koubo.TALK and beat.lines == 2 else 18
        if beat.kind == koubo.TALK and beat.lines == 1:
            size = 13
        lines = []
        for _k in range(beat.lines):
            text = filler(seed, slot, size)
            if slot == 0:
                text = "杯子" + text[2:]
            talking = beat.kind == koubo.TALK
            lines.append(
                {
                    "text": text,
                    "action": "手指点一下杯身",
                    "point": "杯盖带提手" if slot else None,
                    "shows": koubo.SEND if talking else "随便",
                }
            )
            slot += 1
        shots.append(
            {
                "kind": "随便",
                "scale": "全景",
                "view": f"第 {position + 1} 镜的画面",
                "lines": lines,
            }
        )
    script = {
        "scene": "坐在客厅沙发上，身后是浅色的墙和靠垫",
        "light": "白天窗边的自然光",
        "person": "二十七八岁的女生，黑色低马尾，穿米白色圆领卫衣",
        "hand": "年轻女性的手，米白色卫衣袖口，指甲干净",
        "product_word": "杯子",
        "point_kinds": [
            {"point": "316 不锈钢内胆", "kind": "参数"},
            {"point": "杯盖带提手", "kind": "细节"},
        ],
        "shots": shots,
    }
    script.update(changes)
    return script


def with_line(position: int, k: int, **changes: Any) -> dict[str, Any]:
    raw = koubo_script()
    raw["shots"][position]["lines"][k].update(changes)
    return raw


def problems_of(raw: dict[str, Any], target: int = 35, **found: Any) -> list[str]:
    return koubo.script_problems(raw, target, {**FOUND, **found})[1]


class KouboWriter:
    """文字模型的替身：认品类和写稿（口播带货、手持讲解各自的稿子）。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.count = 0

    def written(self) -> list[tuple[str, str]]:
        return [call for call in self.calls if call[0] != scripts.IDENTIFY_SYSTEM]

    def __call__(self, _settings, system, text, images=None, *, timeout=240):
        self.calls.append((system, text))
        if system == scripts.IDENTIFY_SYSTEM:
            return json.dumps({"category": "厨具餐具", "dense_text": False})
        if system == refs_kit.LOOK_SYSTEM:
            look = {"person": "短发女生，穿灰色卫衣", "face": "", "wear": "灰色卫衣"}
            return json.dumps({"person": look, "scene": None}, ensure_ascii=False)
        self.count += 1
        if "真人出镜带货" in system:
            target = 18 if "恰好 4 个镜头" in system else 35
            return json.dumps(koubo_script(self.count, target))
        return json.dumps(make_script(self.count))


@pytest.fixture
def spoken(talk, monkeypatch):  # noqa: F811
    client, root, app, _ = talk
    writer = KouboWriter()
    monkeypatch.setattr(provider, "chat", writer)
    return client, root, app, writer


def create_koubo(client, root, **form):
    return create(client, root, **{"feature": "koubo", **form})


def stored(app, project_id):
    with app.state.session_factory() as session:
        record = session.get(EcomVideoProjectRecord, project_id)
        return dict(record.settings), dict(record.analysis["script"])


def assembled(target: int = 35, **extra: Any) -> dict[str, Any]:
    """规格检查过了以后存下来的稿子的样子（提示词函数吃的是这个）。"""
    raw = koubo_script(target=target)
    koubo.normalize(raw, koubo.plan_of(target)[1])
    lines, shots = [], []
    for position, shot in enumerate(raw["shots"]):
        indexes = []
        for line in shot["lines"]:
            indexes.append(len(lines))
            start = len(lines) * 3.0
            lines.append({**line, "shot": position, "start": start, "end": start + 2.8})
        shots.append({**shot, "lines": indexes})
    return {
        "feature": "koubo",
        "gender": "female",
        "scene": {"text": raw["scene"]},
        "light": raw["light"],
        "person": raw["person"],
        "hand": raw["hand"],
        "chars": STANDARD_CHARS,
        "lines": lines,
        "shots": shots,
        **extra,
    }


def old_script() -> dict[str, Any]:
    """12-03 之前的旧稿子：4 镜（人物 / 特写交替，每镜 2 句），
    没有 plan、point、shows。"""
    lines, shots = [], []
    for position, (kind, scale) in enumerate(
        [
            (koubo.TALK, "近景"),
            (koubo.CLOSE, "特写"),
            (koubo.TALK, "中景"),
            (koubo.CLOSE, "特写"),
        ]
    ):
        indexes = []
        for k in range(2):
            indexes.append(len(lines))
            start = len(lines) * 3.0
            lines.append(
                {
                    "index": len(lines),
                    "text": filler(2, position * 2 + k, 14),
                    "action": "手指点一下杯身",
                    "tag": "亮相",
                    "shot": position,
                    "start": start,
                    "end": start + 2.8,
                }
            )
        shots.append({"kind": kind, "scale": scale, "view": "画面", "lines": indexes})
    return {
        "feature": "koubo",
        "gender": "female",
        "scene": {"text": "客厅沙发上"},
        "light": "白天窗边的自然光",
        "person": "二十七八岁的女生",
        "hand": "年轻女性的手",
        "chars": 112,
        "lines": lines,
        "shots": shots,
    }


# ------------------------------------------------------------------ 规则表


def test_koubo_has_its_own_rules_and_the_last_two_are_still_coming():
    assert features.get("koubo") is features.KOUBO
    assert features.of({"feature": "koubo"}) is features.KOUBO
    assert features.get("demo") is features.HANDHELD  # 没登记规则的不会被建出来
    by_id = {item["id"]: item for item in flow.features()}
    assert by_id["koubo"]["enabled"] and by_id["koubo"]["title"] == "口播带货"
    assert by_id["koubo"]["summary"]
    # 标准版约 35 秒（7 镜，默认），短版约 18 秒（4 镜，实测约 17 秒）；页面写「约」
    assert by_id["koubo"]["seconds"] == [35, 18] and by_id["koubo"]["about_seconds"]
    assert by_id["koubo"]["default_seconds"] == 35
    assert by_id["handheld"]["seconds"] == [30]
    assert not by_id["handheld"]["about_seconds"]
    # 功能演示、开箱合进了桌拍带货，不再单列
    assert "demo" not in by_id and "unbox" not in by_id


def test_the_other_features_keep_the_plain_voice_and_frame_steps():
    script = {"shots": [{"kind": "手持展示"}], "chars": 150}
    for rules in (features.HANDHELD, features.WEAR):
        assert rules.clip_need(script, 0, 6.2) == 6.2
        assert rules.voice_limit(script, 0, 7.7) == 7.7
        assert rules.voice_target(script, 30.0) == 30.0
        assert rules.frame_check is None and rules.dub is None
        assert rules.refine is None and rules.refine_quote is None
        assert rules.ruler_rate == (5.0, 6.5)
    assert features.KOUBO.frame_check is not None and features.KOUBO.dub is not None
    assert features.KOUBO.first_follows_peer
    # 口播带货收人物照、场景照（和穿搭上身同一套 ecom_talk_refs）
    assert features.KOUBO.look is not None and features.KOUBO.frame_refs is not None
    assert features.KOUBO.refine is not None


def test_options_take_the_gender_the_cta_and_the_lip_switch():
    off = {"gender": "female", "cta": False, "lip_refine": False}
    assert koubo.options() == off
    assert koubo.options(gender="male", narration="off", cta="on", lip="on") == {
        "gender": "male",
        "cta": True,
        "lip_refine": True,
    }
    with pytest.raises(ValueError, match="女或男"):
        koubo.options(gender="robot")
    with pytest.raises(ValueError, match="下单引导"):
        koubo.options(cta="maybe")
    assert koubo.context({"gender": "male", "cta": True}) == {
        "gender": "male",
        "cta": True,
    }
    assert koubo.context({"gender": "x"}) == {"gender": "female", "cta": False}


# ------------------------------------------------------------------ 规格检查


def test_a_good_script_passes_and_the_shot_design_is_fixed_by_position():
    raw = koubo_script()
    total, problems = koubo.script_problems(raw, 35, FOUND)
    assert (total, problems) == (STANDARD_CHARS, [])
    beats = koubo.STANDARD
    assert [shot["kind"] for shot in raw["shots"]] == [beat.kind for beat in beats]
    assert [shot["scale"] for shot in raw["shots"]] == [beat.scale for beat in beats]
    assert koubo.speaking({"shots": raw["shots"]}) == [
        True,
        False,
        True,
        False,
        True,
        False,
        True,
    ]
    # 插入镜头里句子的 shows 由镜头定（共用字段 ecom_talk_lines）
    inserts = [raw["shots"][i]["lines"][0]["shows"] for i in (1, 3, 5)]
    assert inserts == [lines_kit.INSERT, lines_kit.HANDS_ON, lines_kit.RESULT]
    # 对得上的卖点改成用户写的原文
    assert raw["shots"][0]["lines"][1]["point"] == "杯盖带提手"


def test_the_short_version_has_four_shots_and_ends_on_an_insert():
    raw = koubo_script(target=18)
    total, problems = koubo.script_problems(raw, 18, {**FOUND, "target": 18})
    assert (total, problems) == (SHORT_CHARS, [])
    assert [shot["scale"] for shot in raw["shots"]] == ["近景", "特写", "中景", "效果"]
    assert (
        koubo.plan_of(18)[0] == "short"
        and koubo.plan_of(25)[0] == "short"
        and koubo.plan_of(35)[0] == "standard"
    )
    # 旧项目存的 30 秒按标准版写
    assert koubo.plan_of(30)[0] == "standard"
    assert koubo.chars_range(35) == (124, 175)
    assert koubo.chars_range(18) == (76, 106)
    wrong = koubo.script_problems(koubo_script(), 18, FOUND)[1]
    assert any("必须恰好 4 个" in p for p in wrong)


def test_the_person_may_not_read_letters_or_digits_but_the_voice_over_may():
    bad = with_line(0, 1, text="这个MORI的杯子我用了有半")
    assert any("英文字母和数字" in p for p in problems_of(bad))
    fine = with_line(1, 0, text="牌子是MORI内胆三一六不锈钢")
    assert problems_of(fine) == []


def test_the_person_says_short_lines():
    raw = koubo_script()
    raw["shots"][0]["lines"].append(dict(raw["shots"][0]["lines"][0]))
    assert any("镜头 1 有 3 句，必须 2 句" in p for p in problems_of(raw))
    long = with_line(2, 0, text=filler(3, 9, 20))
    problems = problems_of(long)
    assert any("每句必须 10–16 字" in p for p in problems)
    assert any("镜头 3 是人物口播，口播 34 字" in p for p in problems)
    insert = with_line(1, 0, text=filler(3, 9, 26))
    assert any("镜头 2 是不出脸的镜头，必须 14–22 字" in p for p in problems_of(insert))


@pytest.mark.parametrize(
    "action", ["把杯子往前送到镜头前", "把杯子举起来", "把杯子拿远一点"]
)
def test_an_insert_may_not_move_the_product_away_from_the_lens(action):
    problems = problems_of(with_line(1, 0, action=action))
    assert any("镜头 2 不出脸" in p for p in problems)
    # 人物镜头里往前送一下再收回是可以的
    assert problems_of(with_line(0, 0, action=action)) == []


@pytest.mark.parametrize("action", ["把杯子转一圈", "拧开杯盖", "翻过来看背面"])
def test_hard_actions_are_sent_back(action):
    for position in (0, 1):
        problems = problems_of(with_line(position, 0, action=action))
        assert any("做不好的动作" in p for p in problems)


@pytest.mark.parametrize("action", ["把杯子放下再拿起", "换手握住杯身", "把杯子摆正"])
def test_an_insert_keeps_one_grip(action):
    problems = problems_of(with_line(3, 0, action=action))
    assert any("镜头 4 不出脸" in p for p in problems)


def test_selling_lines_mostly_show_what_they_say():
    raw = koubo_script()
    for shot in raw["shots"]:
        for line in shot["lines"]:
            if shot["kind"] != "随便" or line["shows"] == koubo.SEND:
                line["shows"] = koubo.JUST_TALK
    problems = problems_of(raw)
    assert any("画面有配合的只占" in p and "至少 70%" in p for p in problems)
    # 人物镜头里 shows 只能是这几种
    odd = with_line(0, 1, shows=lines_kit.RESULT)
    assert any("shows 只能是" in p for p in problems_of(odd))
    assert koubo.shown_share([{"point": None}]) is None


def test_a_function_point_needs_a_hands_on_or_result_shot():
    raw = koubo_script(
        point_kinds=[{"point": "杯盖带提手", "kind": "功能"}],
    )
    problems = problems_of(raw)
    assert any("功能卖点" in p for p in problems)
    # 种类认不出的按非功能处理，不拦
    raw = koubo_script(point_kinds=[{"point": "杯盖带提手", "kind": "好用"}])
    assert problems_of(raw) == []


def test_cta_words_only_when_the_switch_is_on():
    last = with_line(6, 0, text="喜欢的可以去下单试一下哦")
    assert any("有下单引导" in p for p in problems_of(last))
    assert problems_of(last, cta=True) == []
    early = with_line(0, 1, text="点下面链接就能买到它呀")
    assert any("有下单引导" in p for p in problems_of(early, cta=True))


def test_person_and_total_chars_are_required():
    assert "缺少 person" in problems_of(koubo_script(person=" "))
    short = koubo_script()
    for position in (1, 3, 5):
        short["shots"][position]["lines"] = []
    assert any("总字数 97" in p for p in problems_of(short))


def test_extras_keep_the_plan_the_kinds_and_the_refs():
    raw = koubo_script()
    found = {**FOUND, "cta": True, "seen": {"person": {"person": "短发"}}}
    koubo.script_problems(raw, 35, found)
    data = koubo.extras(raw, found)
    assert data["plan"] == "standard" and data["cta"] is True
    assert (data["chars_min"], data["chars_max"]) == (124, 175)
    assert data["point_kinds"] == {"316 不锈钢内胆": "参数", "杯盖带提手": "细节"}
    assert data["refs"] == {"person": True, "scene": False}
    assert data["shows_share"] == 1.0
    assert koubo.product_extras(data) == {"seen": {"person": {"person": "短发"}}}
    assert koubo.known({"category": "厨具餐具", "seen": data["seen"]}) == {
        "category": "厨具餐具",
        "dense_text": False,
        "seen": data["seen"],
    }


# ------------------------------------------------------------------ 提示词


def test_system_prompt_fixes_the_seven_shots_and_follows_the_gender():
    text = koubo.system_prompt(35, {"gender": "male"})
    assert "真人出镜带货" in text and "虚构的普通男性" in text
    assert "恰好 7 个镜头" in text and "124–175 字" in text
    assert "不出现英文字母和阿拉伯数字" in text and "不为凑时长加字" in text
    assert "不单独写成一句" in text  # 拍不出来的卖点不单独占一句
    assert "point_kinds" in text and "不催单" in text
    assert "恰好 4 个镜头" in koubo.system_prompt(18, {})
    assert "虚构的普通女性" in koubo.system_prompt(35, {})
    assert "最后一句可以自然地带一句下单引导" in koubo.system_prompt(35, {"cta": True})
    real = koubo.system_prompt(35, {"seen": {"person": {"person": "短发"}}})
    assert "用户上传了人物照" in real and "虚构" not in real


def test_frame_prompts_put_the_product_first_and_keep_faces_out_of_inserts():
    script = assembled()
    person = koubo.frame_prompt(script, 0)
    assert "正面正对镜头" in person
    assert "虚构的普通人" in person and "近景：人物胸口以上入镜" in person
    assert "中景：镜头退后一点" in koubo.frame_prompt(script, 2)
    # 三个人物镜头拿法不同；收尾镜头和第一个一样
    holds = [koubo.frame_prompt(script, i) for i in (0, 2, 4, 6)]
    assert koubo.HOLDS[0] in holds[0] and koubo.HOLDS[1] in holds[1]
    assert koubo.HOLDS[2] in holds[2] and koubo.HOLDS[0] in holds[3]
    for index in (1, 3, 5):
        insert = koubo.frame_prompt(script, index)
        assert koubo.NO_FACE in insert and "第一人称视角" in insert
        assert "虚构的普通人" not in insert
    assert "低头看商品用起来的样子" in koubo.frame_prompt(script, 5)
    assert "同一个人" in koubo.FOLLOW and "同一双手" in koubo.FOLLOW
    real = koubo.frame_prompt(assembled(refs={"person": True, "scene": True}), 0)
    assert koubo.REAL in real and "场景照里的这个地方" in real


def test_video_prompts_make_the_person_say_the_lines_and_the_inserts_silent():
    script = assembled()
    lines = script["lines"]
    person = koubo.beat_prompt(script, 0, 8)
    assert f"「{lines[0]['text']}{lines[1]['text']}」" in person
    assert "每个字都照着念" in person and "说完就停" in person
    assert "0–4 秒：" in person and "4–8 秒：" in person
    assert koubo.SAME_PERSON in person
    closing = koubo.beat_prompt(script, 6, 4)
    assert "两句话之间" not in closing
    for index in (1, 3, 5):
        insert = koubo.beat_prompt(script, index, 4)
        assert "不出现人脸和人的上半身" in insert and "没有人说话" in insert
        assert "第一人称视角" in insert and scripts.HOLD in insert
        assert koubo.SAME_BACKDROP in insert  # 背景和环境保持不变
        assert lines[script["shots"][index]["lines"][0]]["text"] not in insert
    for text in (person, insert):
        assert "不转动、不翻到背面" in text and "不要字幕" in text


def test_old_four_shot_scripts_still_get_their_prompts():
    script = old_script()
    assert koubo.speaking(script) == [True, False, True, False]
    assert "近景：人物胸口以上入镜" in koubo.frame_prompt(script, 0)
    assert "景别是特写，第一人称视角" in koubo.frame_prompt(script, 1)
    assert "真实口播视频" in koubo.beat_prompt(script, 2, 8)
    assert "没有人说话" in koubo.beat_prompt(script, 3, 8)
    assert koubo.lip_shots(script) == [0, 2]


def test_inserts_do_not_take_the_person_photo(tmp_path):
    products = [tmp_path / "product-1.png"]
    refs = {"person": [tmp_path / "person-1.png"], "scene": [tmp_path / "scene-1.png"]}
    script = assembled(refs={"person": True, "scene": True})
    _, talking = koubo.frame_refs(koubo.frame_prompt(script, 0), products, refs, None)
    assert [path.name for path in talking] == [
        "product-1.png",
        "person-1.png",
        "scene-1.png",
    ]
    peer = tmp_path / "shot-0.png"
    _, insert = koubo.frame_refs(koubo.frame_prompt(script, 1), products, refs, peer)
    assert [path.name for path in insert] == [
        "product-1.png",
        "scene-1.png",
        "shot-0.png",
    ]


# ------------------------------------------------------------------ 镜头秒数和配音


def test_a_talking_shot_is_given_more_time_than_its_voice():
    script = assembled()
    # 人物镜头：模型说得比配音慢，中间还要停一下
    assert koubo.clip_need(script, 0, 5.0) == pytest.approx(6.6)
    assert koubo.clip_need(script, 1, 5.0) == pytest.approx(5.4)
    for index in (0, 1):
        room = koubo.clip_need(script, index, 5.0)
        assert koubo.voice_limit(script, index, room) == pytest.approx(5.0)
    # 配音的目标总长按字数算，不去凑成片时长
    assert koubo.voice_target(script, 35.0) == pytest.approx(
        STANDARD_CHARS / koubo.VOICE_RATE
    )
    assert koubo.voice_target({}, 30.0) == 30.0


def test_the_heard_speed_stays_between_0_9_and_1_15():
    assert dubbing.TEMPO == (0.9, 1.15) and dubbing.RESPEAK_SPEED == (0.9, 1.15)
    assert dubbing._tempo(1.3, [1.0]) == pytest.approx(1.15)
    assert dubbing._tempo(0.7, [1.0]) == pytest.approx(0.9)
    # 配音本身已经是 1.1 档：事后最多再快到 1.15 / 1.1
    assert dubbing._tempo(1.2, [1.1]) == pytest.approx(1.15 / 1.1)
    assert dubbing._tempo(1.0, [1.2]) == pytest.approx(1.15 / 1.2)
    assert dubbing._tempo(1.05, [0.8, 1.3]) == 1.0  # 范围对不上：不变速


# ------------------------------------------------------------------ 首帧核对

SAME = {
    "color": "一致",
    "shape": "一致",
    "text": "一致",
    "front": True,
    "size_ok": True,
}


def test_same_product_wants_shape_text_front_and_size():
    assert koubo.same_product(SAME)
    assert koubo.same_product({**SAME, "color": "轻微偏差"})
    assert koubo.same_product({**SAME, "text": "商品本身没有文字"})
    assert koubo.same_product({**SAME, "looks": "无法判断"})
    for change in (
        {"color": "明显不同"},
        {"shape": "轻微偏差"},
        {"text": "部分走样"},
        {"text": "看不清"},
        {"front": False},
        {"size_ok": False},
        {"looks": "有出入"},
    ):
        assert not koubo.same_product({**SAME, **change})


def test_frame_check_compares_person_shots_and_looks_for_faces_in_inserts(
    monkeypatch, tmp_path
):
    script = assembled()
    seen: list[tuple[str, list[str]]] = []
    answers: list[Any] = []

    def chat(_settings, system, _text, images=None, *, timeout=240):
        seen.append((system, [Path(image).name for image in images or []]))
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return json.dumps(answer)

    monkeypatch.setattr(provider, "chat", chat)
    products = [tmp_path / "p1.png", tmp_path / "p2.png", tmp_path / "p3.png"]
    frame = tmp_path / "frame.png"
    answers += [SAME, {**SAME, "shape": "明显不同", "note": "瓶身偏瘦长"}]
    assert koubo.frame_check(None, script, 0, products, frame) == ""
    assert koubo.frame_check(None, script, 2, products, frame) == "瓶身偏瘦长"
    assert seen[0][1] == ["p1.png", "p2.png", "frame.png"]
    assert "looks" not in seen[0][0]
    close = {"face": False, "color": "一致", "shape": "轻微偏差", "text": "看不清"}
    answers += [{**close, "face": True, "note": "露出下巴"}, close]
    assert "出现了人脸" in koubo.frame_check(None, script, 1, products, frame)
    assert koubo.frame_check(None, script, 3, products, frame) == ""
    assert seen[-1] == (koubo.CLOSE_SYSTEM, ["p1.png", "p2.png", "frame.png"])
    answers.append({**close, "shape": "明显不同", "note": "杯盖变成了翻盖款"})
    assert koubo.frame_check(None, script, 5, products, frame) == "杯盖变成了翻盖款"
    assert koubo.close_product_off({**close, "text": "明显走样"})
    assert not koubo.close_product_off({**close, "text": "部分走样"})
    # 看图本身失败不拦出片
    answers.append(EcomVideoError("ECOM_VIDEO_CHAT_FAILED", "x"))
    assert koubo.frame_check(None, script, 0, products, frame) == ""
    # 有人物照：一起带上，只比发型、发色和衣服
    (tmp_path / "person-1.png").write_bytes(b"x")
    real = assembled(refs={"person": True, "scene": False})
    answers.append({**SAME, "looks": "有出入", "note": "头发变成了长卷发"})
    assert koubo.frame_check(None, real, 0, products, frame) == "头发变成了长卷发"
    system, images = seen[-1]
    assert images == ["p1.png", "p2.png", "person-1.png", "frame.png"]
    assert "只比发型、发色和衣服" in system and "不判断是不是同一个人" in system


def _checked(tmp_path, verdicts, redraw=None):
    drawn: list[str] = []
    (tmp_path / "first.png").write_bytes(b"0")

    def draw(fix):
        drawn.append(fix)
        return f"again-{len(drawn)}".encode(), f"hosted-{len(drawn)}"

    name, hosted = flow.checked_frame(
        None,
        lambda *_args: verdicts.pop(0),
        script={},
        position=0,
        products=[],
        directory=tmp_path,
        name="first.png",
        hosted=None,
        redraw=redraw or draw,
        stem="shot-x",
    )
    return name, hosted, drawn


def test_a_frame_that_fails_its_check_is_redrawn_with_the_problem(tmp_path):
    name, hosted, drawn = _checked(tmp_path, ["瓶身偏瘦长", ""])
    assert drawn == [f"{flow.FRAME_FIX}瓶身偏瘦长。"]
    assert hosted == "hosted-1" and (tmp_path / name).read_bytes() == b"again-1"
    assert not (tmp_path / "first.png").exists()  # 没过的那张不留


def test_a_frame_is_redrawn_at_most_twice_and_the_last_one_is_used(tmp_path):
    name, hosted, drawn = _checked(tmp_path, ["一", "二", "三"])
    assert len(drawn) == flow.FRAME_REDOS == 2
    assert hosted == "hosted-2" and (tmp_path / name).read_bytes() == b"again-2"
    # 没过也用它，不卡住流程；留一个记号，成片页在这一镜上给一句提示
    assert sorted(
        path.name for path in tmp_path.iterdir() if path.name != usage.FILE
    ) == [name, f"{name}.unsure"]
    # 实际出了几张、核对了几次都记着（第一张不是这里出的）
    assert usage.totals(tmp_path)["frame_checks"] == 3
    assert flow.unsure_mark(tmp_path / name).read_text(encoding="utf-8") == "三"


def test_a_good_frame_or_a_refused_redraw_keeps_the_frame_in_hand(tmp_path):
    assert _checked(tmp_path, [""]) == ("first.png", None, [])

    def refused(_fix):
        raise EcomVideoError("ECOM_VIDEO_IMAGE_REJECTED", "x")

    name, hosted, _ = _checked(tmp_path, ["有问题"], redraw=refused)
    assert (name, hosted) == ("first.png", None)
    assert (tmp_path / "first.png").exists()


def test_shot_notes_point_at_the_shots_the_user_may_want_to_redo():
    talkers = {"kind": koubo.TALK}
    fine = {
        **talkers,
        "sync": {"speaking": True, "cut_short": False, "worst_off": 0.08},
    }
    assert koubo.shot_note(fine, False) == ""
    cut = {**talkers, "sync": {"speaking": True, "cut_short": True, "worst_off": 0.0}}
    assert koubo.shot_note(cut, False) == koubo.MOUTH_NOTE
    off = {**talkers, "sync": {"speaking": True, "cut_short": False, "worst_off": 0.4}}
    assert koubo.shot_note(off, False) == koubo.MOUTH_NOTE
    mute = {**talkers, "sync": {"speaking": False, "problem": "片段里没量到人声"}}
    assert koubo.shot_note(mute, False) == koubo.MOUTH_NOTE
    assert koubo.shot_note(fine, True) == koubo.FRAME_NOTE
    assert koubo.shot_note(cut, True) == f"{koubo.MOUTH_NOTE}；{koubo.FRAME_NOTE}"
    # 口型精修过的镜头嘴型是按配音画的：不提示口型
    assert koubo.shot_note({**cut, "lip": True}, False) == ""
    close = {"kind": koubo.CLOSE, "sync": {"speaking": False}}
    assert koubo.shot_note(close, False) == ""
    assert "口型可能没对上" in koubo.MOUTH_NOTE and "重做" in koubo.MOUTH_NOTE


# ------------------------------------------------------------------ 量人声、分句、配对


def levels(*bursts: tuple[float, float], seconds: float = 8.0) -> list[float]:
    """每 10 毫秒一格的音量：``bursts`` 里是有声的时间段，别处是很轻的底噪。"""
    return [
        0.2 if any(a <= index / 100 < b for a, b in bursts) else 0.001
        for index in range(int(seconds * 100))
    ]


def test_voiced_finds_the_speech_and_joins_short_gaps():
    found = dubbing.voiced(levels((0.5, 2.0), (2.1, 3.0), (4.0, 5.5), (6.0, 6.05)))
    assert found == [(0.5, 3.0), (4.0, 5.5)]  # 0.1 秒的空并掉，0.05 秒的声音不算
    assert dubbing.voiced(levels()) == [] and dubbing.voiced([]) == []


def test_stray_sounds_after_the_last_word_are_not_speech():
    spans = [(0.4, 2.6), (3.6, 5.8), (6.6, 6.8)]
    assert dubbing.speech(spans) == spans[:2]
    assert dubbing.speech([(0.4, 2.6), (2.8, 3.0)]) == [(0.4, 2.6), (2.8, 3.0)]


def test_sentences_are_split_at_the_pause_that_matches_the_char_share():
    spans = [(0.3, 1.2), (1.5, 2.6), (3.6, 4.4), (4.7, 5.9)]
    assert dubbing.split_sentences(spans, [0.5, 0.5]) == [spans[:2], spans[2:]]
    assert dubbing.split_sentences(spans, [1.0]) == [spans]
    # 只有一段人声、或停顿都太短：分不出来
    assert dubbing.split_sentences([(0.3, 5.0)], [0.5, 0.5]) is None
    assert dubbing.split_sentences([(0.3, 2.5), (2.7, 5.0)], [0.5, 0.5]) is None


def test_segments_inside_a_sentence_are_paired_by_their_share():
    ours = [(0.1, 1.0), (1.3, 2.1)]
    assert dubbing.pair_up(ours, [(0.5, 1.5), (1.9, 2.8)]) == [([0], [0]), ([1], [1])]
    assert dubbing.pair_up(ours, [(0.5, 2.3)]) == [([0, 1], [0])]
    assert dubbing.pair_up([(0.1, 2.0)], [(0.5, 1.3), (1.6, 2.6)]) == [([0], [0, 1])]
    assert dubbing.pair_up(ours, [(0.5, 6.0)]) is None  # 长度差太多，配不上
    assert dubbing.pair_up([], [(0.5, 1.0)]) is None


def said(seconds: float, *segments: tuple[float, float], speed: float = 1.0):
    return dubbing.Spoken(
        file=Path("x.mp3"), seconds=seconds, segments=list(segments), speed=speed
    )


def test_each_sentence_opens_where_the_mouth_opens():
    voice = {0: said(2.0, (0.1, 1.9)), 1: said(2.2, (0.1, 2.1))}
    heard = [(0.4, 2.3), (3.2, 5.2)]
    pieces, info = dubbing.plan_speaking([0, 1], [14, 14], voice, heard, 8.0)
    assert [piece.speech[0] for piece in pieces] == [0.4, 3.2]
    assert [item["start_off"] for item in info["sentences"]] == [0.0, 0.0]
    assert info["worst_off"] <= 0.05 and not info["cut_short"]
    assert all(dubbing.TEMPO[0] <= piece.tempo <= dubbing.TEMPO[1] for piece in pieces)
    assert dubbing.plan_speaking([0, 1], [14, 14], voice, [], 8.0) is None


def test_a_line_that_needs_too_much_stretch_is_spoken_again_at_another_speed():
    voice = {0: said(2.0, (0.1, 1.9)), 1: said(2.2, (0.1, 2.1))}
    asked: list[tuple[int, float]] = []

    def respeak(line, speed):
        asked.append((line, speed))
        return said(2.7, (0.1, 2.6), speed=speed)

    # 第一句原声说了 2.5 秒，配音只有 1.8 秒：要放慢到 0.72，超出事后变速的范围；
    # 重配也只到 0.9 档（听起来的语速不出 0.9–1.15）
    heard = [(0.4, 2.9), (3.8, 5.8)]
    pieces, info = dubbing.plan_speaking([0, 1], [14, 14], voice, heard, 8.0, respeak)
    assert asked == [(0, 0.9)]
    assert info["speeds"] == [0.9, 1.0]
    assert pieces[0].tempo == pytest.approx(1.0) and info["worst_off"] <= 0.05


def test_an_unfinished_clip_hands_the_tail_to_the_next_shot():
    voice = {0: said(2.0, (0.1, 1.9)), 1: said(2.6, (0.1, 2.5))}
    heard = [(0.4, 2.9), (3.6, 7.95)]  # 人声一直到片尾：模型的话没说完
    _pieces, info = dubbing.plan_speaking([0, 1], [14, 14], voice, heard, 8.0)
    assert info["cut_short"]
    assert info["sentences"][1]["end_off"] is None
    assert "尾巴由下一镜接" in info["sentences"][1]["how"]


def test_words_the_model_added_after_the_lines_are_left_out():
    # 两句说完（26 字用了 3.8 秒）以后隔 1.3 秒又冒出 0.4 秒：多说的字
    heard = [(0.36, 2.13), (3.92, 5.93), (7.2, 7.56)]
    assert dubbing.trailing_extra(heard, 26)
    voice = {0: said(2.0, (0.1, 1.9)), 1: said(2.2, (0.1, 2.1))}
    pieces, info = dubbing.plan_speaking([0, 1], [13, 13], voice, heard, 8.0)
    assert info["extra"] and not info["cut_short"]
    assert info["heard"] == [[0.36, 2.13], [3.92, 5.93]]
    assert info["sentences"][1]["heard"] == [3.92, 5.93]
    assert max(piece.speech[1] for piece in pieces) <= 5.93 + 0.2
    # 前面的人声装不下全部台词（26 字只用了 2.4 秒）：最后一段是台词的一部分
    assert not dubbing.trailing_extra([(0.3, 1.5), (2.0, 3.2), (4.3, 4.9)], 26)
    # 隔得不久、或这一段本身很长：照常对齐
    assert not dubbing.trailing_extra([(0.3, 2.1), (2.6, 4.6), (5.1, 5.5)], 26)
    assert not dubbing.trailing_extra([(0.3, 2.1), (2.6, 4.6), (5.8, 7.2)], 26)
    assert not dubbing.trailing_extra([(0.3, 4.0)], 26)
    assert (
        koubo.shot_note(
            {"kind": koubo.TALK, "sync": {"speaking": True, "extra": True}}, False
        )
        == koubo.MOUTH_NOTE
    )


# ------------------------------------------------------------------ 换声音：真的切一遍


def tone(target: Path, seconds: float, *bursts: tuple[float, float], video=False):
    """一段只在 ``bursts`` 里有声音的素材（带不带画面）。"""
    gate = "+".join(f"between(t,{a},{b})" for a, b in bursts) or "0"
    args = [FFMPEG, "-v", "error", "-y"]
    if video:
        args += ["-f", "lavfi", "-i", f"color=c=gray:s=180x320:r=24:d={seconds}"]
    args += ["-f", "lavfi", "-i", f"sine=frequency=320:duration={seconds}"]
    args += ["-af", f"volume='if({gate},1,0)':eval=frame"]
    if video:
        args += ["-c:v", "libx264", "-preset", "ultrafast", "-shortest"]
    subprocess.run([*args, str(target)], check=True, capture_output=True, timeout=120)


@needs_ffmpeg
def test_retime_lines_the_voice_up_with_the_speech_in_the_clips(talk):  # noqa: F811
    _client, _root, app, _ = talk
    settings = app.state.settings
    directory = Path(settings.video_media_dir) / "dub"
    directory.mkdir(parents=True)
    clips = [directory / "clip-0.mp4", directory / "clip-1.mp4"]
    tone(clips[0], 8, (0.8, 2.6), (3.6, 5.6), video=True)  # 人物说了两句
    tone(clips[1], 6, video=True)  # 特写：没有人声
    files = [directory / f"say-{index}.wav" for index in range(3)]
    tone(files[0], 2.0, (0.1, 1.9))
    tone(files[1], 2.2, (0.1, 2.1))
    tone(files[2], 3.0, (0.1, 2.9))

    def seconds_of(file):
        if file.suffix == ".mp4":
            return dubbing.picture_seconds(settings, file)
        return media_seconds(settings, file)

    voice = {
        index: dubbing.Spoken(
            file=file,
            seconds=seconds_of(file),
            segments=dubbing.voiced(dubbing.envelope(settings, file)),
            speed=1.0,
        )
        for index, file in enumerate(files)
    }
    result = dubbing.retime(
        settings,
        directory=directory,
        clips=clips,
        speaking=[True, False],
        shot_lines=[[0, 1], [2]],
        chars=[14, 14, 20],
        spoken=voice,
        seconds_of=seconds_of,
    )
    first, second = result.report
    assert first["speaking"] and first["worst_off"] <= 0.06
    # 人物镜头：开口前留 0.3 秒，人声结束 0.35 秒后切走；两句各自对上开口
    assert first["trim_head"] == pytest.approx(0.5, abs=0.03)
    assert result.clips[0][1] == pytest.approx(5.45, abs=0.05)
    assert result.lines[0][0] == pytest.approx(0.3, abs=0.04)
    assert result.lines[1][0] == pytest.approx(3.1, abs=0.04)
    assert result.lines[1][1] == pytest.approx(5.1, abs=0.08)
    # 特写：画外音接在后面顺着放
    assert not second["speaking"]
    assert result.lines[2][0] >= result.clips[0][1]
    assert result.total == pytest.approx(sum(need for _file, need in result.clips))
    for file, need in result.clips:
        assert seconds_of(file) >= need  # 裁好的片段够长，合成时不用补帧
        probe = subprocess.run(
            [FFMPEG, "-i", str(file)], capture_output=True, text=True, check=False
        )
        assert "Audio:" not in probe.stderr  # 原声整条去掉
    # 合成后的配音轨里，人声就在片段原来有人声的位置上
    mixed = directory / "mixed.wav"
    inputs: list[str] = []
    for file, _at in result.voice:
        inputs += ["-i", str(file)]
    delays = ";".join(
        f"[{index}:a]adelay={int(at * 1000)}:all=1[a{index}]"
        for index, (_file, at) in enumerate(result.voice)
    )
    names = "".join(f"[a{index}]" for index in range(len(result.voice)))
    subprocess.run(
        [
            FFMPEG,
            "-v",
            "error",
            "-y",
            *inputs,
            "-filter_complex",
            f"{delays};{names}amix=inputs={len(result.voice)}:normalize=0",
            str(mixed),
        ],
        check=True,
        capture_output=True,
        timeout=120,
    )
    heard = dubbing.voiced(dubbing.envelope(settings, mixed))
    assert heard[0][0] == pytest.approx(0.3, abs=0.06)
    assert heard[0][1] == pytest.approx(2.1, abs=0.1)
    assert heard[1][0] == pytest.approx(3.1, abs=0.06)
    assert heard[1][1] == pytest.approx(5.1, abs=0.1)
    dubbing.discard(result.made)
    assert not list(directory.glob("dubtmp-*"))


# ------------------------------------------------------------------ 共用的流程


def test_a_koubo_project_is_written_with_the_koubo_rules(spoken):
    client, root, app, writer = spoken
    response = create_koubo(client, root, gender="male")
    assert response.status_code == 200, response.text
    body = get(client, root, response.json()["id"])
    assert body["mode"] == "talk" and body["feature"] == "koubo"
    assert body["scenario_title"] == "口播带货"
    assert body["plan_status"] == "planned" and len(body["shots"]) == 7
    assert [s["kind"] for s in body["shots"]] == [b.kind for b in koubo.STANDARD]
    assert [s["scale"] for s in body["shots"]] == [b.scale for b in koubo.STANDARD]
    assert body["script"]["scene"]["key"] == "koubo_sofa"
    assert body["script"]["warnings"] == []
    options, script = stored(app, body["id"])
    assert options["feature"] == "koubo" and options["gender"] == "male"
    assert "narration" not in options
    assert script["gender"] == "male" and script["person"]
    assert (script["chars_min"], script["chars_max"]) == (124, 175)
    assert script["plan"] == "standard" and script["target_seconds"] == 35
    system, text = writer.written()[0]
    assert "真人出镜带货" in system and "虚构的普通男性" in system
    assert "出镜人物：男性，虚构的普通人。" in text and "这一条不带下单引导" in text
    assert body["shots"][0]["image_prompt"] == koubo.frame_prompt(script, 0)
    again = client.post(
        root + f"/projects/{body['id']}/script", json={"change": "scene"}
    )
    assert again.status_code == 200, again.text
    assert get(client, root, body["id"])["script"]["scene"]["key"] == "koubo_desk"


def test_gender_must_be_one_of_the_two(spoken):
    client, root, app, _ = spoken
    bad = create_koubo(client, root, gender="robot")
    assert bad.status_code == 422 and "女或男" in bad.text
    body = create_koubo(client, root).json()
    assert stored(app, body["id"])[0]["gender"] == "female"


@needs_ffmpeg
def test_koubo_runs_the_same_flow_to_the_film(spoken, monkeypatch):
    client, root, app, writer = spoken
    pid = create_koubo(client, root).json()["id"]
    quote = client.get(root + f"/projects/{pid}/quote").json()
    assert quote["credits"] == sum(quote["parts"].values()) > 0
    calls = len(writer.calls)
    started = produce(client, root, pid)
    assert started.status_code == 200, started.text
    going = started.json()
    assert going["produce"]["stage"] == "videos"
    assert [s["image_status"] for s in going["shots"]] == ["ready"] * 7
    assert not going["shots"][0]["image_prompt"].startswith(koubo.FOLLOW)
    for shot in going["shots"][1:]:
        assert shot["image_prompt"].startswith(koubo.FOLLOW)
    _options, script = stored(app, pid)
    for index, shot in enumerate(going["shots"]):
        lines = [script["lines"][i] for i in script["shots"][index]["lines"]]
        voice = sum(float(line["dur"]) for line in lines)
        if script["shots"][index]["kind"] == koubo.TALK:
            # 人物镜头：片段比配音长出一截，提示词里是让人把台词说出来
            assert shot["seconds"] >= voice * koubo.TALK_SLOWER
            assert "真实口播视频" in shot["video_prompt"]
            assert lines[0]["text"] in shot["video_prompt"]
        else:
            assert shot["seconds"] >= voice
            assert "不出现人脸" in shot["video_prompt"]
            assert lines[0]["text"] not in shot["video_prompt"]
    run_clips(app, monkeypatch, pid)
    done = get(client, root, pid)
    assert done["produce"]["stage"] == "ready" and done["final_file"]
    assert len(writer.calls) == calls
    _options, script = stored(app, pid)
    # 每镜记下了配音是怎么排的；模拟片段里没有人声，人物镜头按画外音排并记一笔
    assert [spec["sync"]["speaking"] for spec in script["shots"]] == [False] * 7
    assert script["shots"][0]["sync"]["problem"] == "片段里没量到人声"
    assert "problem" not in script["shots"][1]["sync"]
    # 成片页在这两镜上给一句提示，别的镜头没有
    mouth = koubo.MOUTH_NOTE
    assert done["script"]["shot_notes"] == [mouth, "", mouth, "", mouth, "", mouth]
    starts = [float(line["start"]) for line in script["lines"]]
    assert starts == sorted(starts) and starts[0] == 0
    ends = [float(line["end"]) for line in script["lines"]]
    assert all(a <= b for a, b in zip(ends, starts[1:], strict=False))
    directory = Path(app.state.settings.video_media_dir)
    assert not list(directory.rglob("dubtmp-*"))  # 中间文件用完就删
    with app.state.session_factory() as session:
        ruler = session.get(EcomVideoProjectRecord, pid).analysis["ruler"]
    assert ruler["program"]["shots"] == 7
    assert "语速 3.8–6.5 字每秒" in ruler["checks"]
    for name in ("至少两种景别且相邻不同", "3 秒内说出商品", "合成时没有补帧"):
        assert ruler["checks"][name], ruler["checks"]


@needs_ffmpeg
def test_the_film_uses_what_the_dub_step_returns(spoken, monkeypatch):
    client, root, app, _ = spoken
    pid = create_koubo(client, root).json()["id"]
    seen: dict[str, Any] = {}
    real = koubo.dub

    def dub(settings, directory, script, clips, voice):
        result = real(settings, directory, script, clips, voice)
        seen.update(clips=[Path(c).name for c in clips], voice=voice, result=result)
        return result

    monkeypatch.setattr(koubo, "dub", dub)
    assert produce(client, root, pid).status_code == 200
    run_clips(app, monkeypatch, pid)
    done = get(client, root, pid)
    assert done["produce"]["stage"] == "ready", done["produce"]
    result = seen["result"]
    assert len(seen["clips"]) == 7 and seen["voice"]
    _options, script = stored(app, pid)
    assert [(line["start"], line["end"]) for line in script["lines"]] == [
        tuple(span) for span in result.lines
    ]
    assert [spec["need"] for spec in script["shots"]] == [
        round(need, 2) for _file, need in result.clips
    ]
    with app.state.session_factory() as session:
        ruler = session.get(EcomVideoProjectRecord, pid).analysis["ruler"]
    assert ruler["program"]["duration"] == pytest.approx(result.total, abs=0.3)


@needs_ffmpeg
def test_a_new_first_frame_is_checked_and_redrawn_before_it_is_used(
    spoken, monkeypatch
):
    client, root, app, _ = spoken
    pid = create_koubo(client, root).json()["id"]
    assert produce(client, root, pid).status_code == 200
    run_clips(app, monkeypatch, pid)
    done = get(client, root, pid)
    assert done["produce"]["stage"] == "ready", done["produce"]
    prompts: list[str] = []
    verdicts = ["瓶身偏瘦长", ""]
    checked: list[int] = []

    def frame(_settings, prompt, references, aspect, model, fail_fast=False):
        prompts.append(prompt)
        return flow._mock_frame(None, aspect, prompt), None

    def check(_settings, _script, index, _products, _frame):
        checked.append(index)
        return verdicts.pop(0)

    monkeypatch.setattr(provider, "storyboard_image", frame)
    monkeypatch.setattr(koubo, "frame_check", check)
    monkeypatch.setattr(app.state.settings, "ecom_video_mock", False)
    third = done["shots"][2]
    redo = client.post(root + f"/projects/{pid}/shots/{third['id']}/image")
    assert redo.status_code == 200, redo.text
    monkeypatch.setattr(app.state.settings, "ecom_video_mock", True)
    assert checked == [2, 2] and len(prompts) == 2
    assert prompts[1] == prompts[0] + f"{flow.FRAME_FIX}瓶身偏瘦长。"
    again = redo.json()["shots"][2]
    assert again["image_status"] == "ready"
    assert again["image_file"] != third["image_file"]
    assert flow.FRAME_FIX not in again["image_prompt"]  # 存的是原来的提示词


@needs_ffmpeg
def test_a_frame_that_never_passes_is_used_anyway_and_the_shot_gets_a_note(
    spoken, monkeypatch
):
    client, root, app, _ = spoken
    pid = create_koubo(client, root).json()["id"]
    assert produce(client, root, pid).status_code == 200
    run_clips(app, monkeypatch, pid)
    done = get(client, root, pid)
    assert done["produce"]["stage"] == "ready", done["produce"]
    drawn: list[str] = []

    def frame(_settings, prompt, references, aspect, model, fail_fast=False):
        drawn.append(prompt)
        return flow._mock_frame(None, aspect, prompt), None

    monkeypatch.setattr(provider, "storyboard_image", frame)
    monkeypatch.setattr(koubo, "frame_check", lambda *_args: "标签上的小字走样")
    monkeypatch.setattr(app.state.settings, "ecom_video_mock", False)
    second = done["shots"][1]
    redo = client.post(root + f"/projects/{pid}/shots/{second['id']}/image")
    assert redo.status_code == 200, redo.text
    monkeypatch.setattr(app.state.settings, "ecom_video_mock", True)
    assert len(drawn) == 1 + flow.FRAME_REDOS
    assert redo.json()["shots"][1]["image_status"] == "ready"  # 没有卡住
    run_clips(app, monkeypatch, pid)
    again = get(client, root, pid)
    assert again["produce"]["stage"] == "ready", again["produce"]
    assert again["script"]["shot_notes"][1] == koubo.FRAME_NOTE
    assert again["script"]["shot_notes"][3] == ""


def test_other_features_have_no_shot_notes(talk, monkeypatch):  # noqa: F811
    client, root, app, _ = talk
    pid = create(client, root).json()["id"]
    assert get(client, root, pid)["script"]["shot_notes"] == [""] * 4
    assert features.HANDHELD.shot_note is None and features.WEAR.shot_note is None


def test_handheld_and_wear_never_reach_the_koubo_steps(talk, monkeypatch):  # noqa: F811
    client, root, app, _ = talk

    def never(*_args, **_kwargs):
        raise AssertionError("别的功能不该走到口播带货的步骤")

    monkeypatch.setattr(koubo, "dub", never)
    monkeypatch.setattr(koubo, "frame_check", never)
    monkeypatch.setattr(koubo, "clip_need", never)
    pid = create(client, root).json()["id"]
    assert produce(client, root, pid).status_code == 200
    run_clips(app, monkeypatch, pid)
    done = get(client, root, pid)
    assert done["produce"]["stage"] == "ready", done["produce"]
    with app.state.session_factory() as session:
        record = session.get(EcomVideoProjectRecord, pid)
        assert "语速 5–6.5 字每秒" in record.analysis["ruler"]["checks"]
        assert all("sync" not in spec for spec in record.analysis["script"]["shots"])


# ------------------------------------------------------------------ 打磨二轮


def test_a_respoken_line_is_logged_and_counted(tmp_path, monkeypatch, caplog):
    made = []

    def fake_speak(_settings, _voice, speed, text, target, _mock):
        made.append((speed, text))
        target.write_bytes(b"x")

    monkeypatch.setattr(koubo, "_speak", fake_speak)
    monkeypatch.setattr(koubo, "media_seconds", lambda *_a: 2.0)
    monkeypatch.setattr(dubbing, "envelope", lambda *_a: [])
    monkeypatch.setattr(dubbing, "voiced", lambda *_a: [])
    seen = {}

    def fake_retime(_settings, **kwargs):
        seen["first"] = kwargs["respeak"](0, 1.3)
        seen["again"] = kwargs["respeak"](0, 1.3)  # 同一档已经配过：不再配、不再记
        return "retimed"

    monkeypatch.setattr(dubbing, "retime", fake_retime)
    script = {
        "lines": [{"text": "这只杯子我用了很久", "audio": "a.mp3"}],
        "shots": [{"lines": [0], "kind": koubo.TALK}],
        "voice_track": {"speed": 1.2},
    }

    class Real:
        ecom_video_mock = False

    with caplog.at_level("WARNING"):
        assert (
            koubo.dub(Real(), tmp_path, script, [tmp_path / "c.mp4"], "v") == "retimed"
        )
    assert len(made) == 1 and seen["first"] is not None and seen["again"] is not None
    assert usage.totals(tmp_path)["respoken_lines"] == 1
    assert sum("ecom talk respeak dir=" in r.getMessage() for r in caplog.records) == 1


# ------------------------------------------------------------------ 第四期：两个版本


def test_a_koubo_project_defaults_to_35_seconds_and_has_a_short_version(spoken):
    client, root, app, _writer = spoken
    made = create_koubo(client, root)
    assert made.status_code == 200, made.text
    body = get(client, root, made.json()["id"])
    assert body["script"]["target_seconds"] == 35 and len(body["shots"]) == 7
    short = get(client, root, create_koubo(client, root, seconds="18").json()["id"])
    assert short["script"]["target_seconds"] == 18 and len(short["shots"]) == 4
    assert stored(app, short["id"])[1]["plan"] == "short"
    refused = create_koubo(client, root, seconds="30")
    assert refused.status_code == 422
    assert refused.json()["error"]["message"] == "目前只支持 35、18 秒。"
    assert create_koubo(client, root, seconds="25").status_code == 422
    # 手持讲解仍是 30 秒
    assert create(client, root, seconds="25").status_code == 422


def test_cta_and_lip_are_kept_off_unless_asked(spoken):
    client, root, app, writer = spoken
    pid = create_koubo(client, root).json()["id"]
    options, _ = stored(app, pid)
    assert options["cta"] is False and options["lip_refine"] is False
    assert "不催单" in writer.written()[-1][0]
    on = create_koubo(client, root, cta="on", lip="on").json()["id"]
    options, _ = stored(app, on)
    assert options["cta"] is True and options["lip_refine"] is True
    assert "最后一句可以自然地带一句下单引导" in writer.written()[-1][0]
    bad = create_koubo(client, root, cta="maybe")
    assert bad.status_code == 422 and "下单引导" in bad.text


@needs_ffmpeg
def test_an_old_four_shot_project_still_runs_to_the_film(spoken, monkeypatch):
    client, root, app, _ = spoken
    pid = create_koubo(client, root, seconds="18").json()["id"]
    with app.state.session_factory() as session:
        record = session.get(EcomVideoProjectRecord, pid)
        script = dict(record.analysis["script"])
        old = old_script()
        for key in ("plan", "point_kinds", "shows_share", "cta"):
            script.pop(key, None)
        script.update(
            lines=old["lines"], shots=old["shots"], chars=112, target_seconds=30
        )
        record.analysis = {**record.analysis, "script": script}
        options = dict(record.settings)
        options.pop("cta", None)
        options.pop("lip_refine", None)
        record.settings = options
        session.commit()
    quote = client.get(root + f"/projects/{pid}/quote").json()
    assert quote["parts"]["lip"] == 0 and quote["lip"]["shots"] == 2
    assert produce(client, root, pid).status_code == 200
    run_clips(app, monkeypatch, pid)
    done = get(client, root, pid)
    assert done["produce"]["stage"] == "ready", done["produce"]
    assert len(done["script"]["shot_notes"]) == 4


# ------------------------------------------------------------------ 口型精修


def test_lip_refine_is_quoted_before_it_is_turned_on(spoken):
    client, root, _app, _ = spoken
    pid = create_koubo(client, root).json()["id"]
    quote = client.get(root + f"/projects/{pid}/quote").json()
    # 没开：不算进总额，只告诉页面开了要多少（4 个人物镜头 × 30 积分）
    assert quote["parts"]["lip"] == 0
    assert quote["lip"] == {"credits": 120, "shots": 4, "minutes": koubo.LIP_MINUTES}
    assert quote["credits"] == sum(quote["parts"].values())
    turned = client.patch(root + f"/projects/{pid}/talk", json={"lip_refine": True})
    assert turned.status_code == 200, turned.text
    quote = client.get(root + f"/projects/{pid}/quote").json()
    assert quote["parts"]["lip"] == 120
    assert quote["credits"] == sum(quote["parts"].values())
    # 手持讲解没有这一项
    plain = create(client, root).json()["id"]
    assert client.get(root + f"/projects/{plain}/quote").json().get("lip") is None
    refused = client.patch(root + f"/projects/{plain}/talk", json={"lip_refine": True})
    assert refused.status_code == 422


@needs_ffmpeg
def test_lip_refine_charges_the_shots_it_made_and_reuses_them(spoken, monkeypatch):
    client, root, app, _ = spoken
    pid = create_koubo(client, root, lip="on").json()["id"]
    quote = client.get(root + f"/projects/{pid}/quote").json()
    assert quote["parts"]["lip"] == 120
    assert produce(client, root, pid).status_code == 200
    assert ("ecom_lip", "gen_video", "active", 120) in all_holds(app)
    calls: list[int] = []
    real = koubo.refine

    def counted(settings, directory, script, clips, **kwargs):
        files, made = real(settings, directory, script, clips, **kwargs)
        calls.append(made)
        return files, made

    monkeypatch.setattr(koubo, "refine", counted)
    run_clips(app, monkeypatch, pid)
    done = get(client, root, pid)
    assert done["produce"]["stage"] == "ready", done["produce"]
    assert not live(app) and calls == [4]
    # 模拟通道 4 镜都「做成」：按 4 镜扣，和报价一样
    assert account(app, root) == (START - quote["credits"] + saved(app, pid, quote), 0)
    _options, script = stored(app, pid)
    refined = [bool(spec.get("lip")) for spec in script["shots"]]
    assert refined == [True, False, True, False, True, False, True]
    # 精修过的人物镜头不再提示口型
    assert done["script"]["shot_notes"][0] == ""
    directory = Path(app.state.settings.video_media_dir)
    assert len(list(directory.rglob("lip-*.mp4"))) == 4
    # 只关字幕：重新合成，精修结果直接用上一次的，不再扣
    before = account(app, root)
    off = client.patch(root + f"/projects/{pid}/talk", json={"subtitles": False})
    assert off.status_code == 200, off.text
    again = get(client, root, pid)
    assert again["produce"]["stage"] == "ready", again["produce"]
    assert account(app, root) == before and not live(app)
    assert len(list(directory.rglob("lip-*.mp4"))) == 4
    # 关掉精修：只重新合成，不扣
    closed = client.patch(root + f"/projects/{pid}/talk", json={"lip_refine": False})
    assert closed.status_code == 200, closed.text
    assert account(app, root) == before
    _options, script = stored(app, pid)
    assert not any(spec.get("lip") for spec in script["shots"])


@needs_ffmpeg
def test_a_failed_refine_charges_nothing_and_keeps_the_clips(spoken, monkeypatch):
    client, root, app, _ = spoken
    pid = create_koubo(client, root, lip="on").json()["id"]
    quote = client.get(root + f"/projects/{pid}/quote").json()

    def broken(*_args, **_kwargs):
        raise RuntimeError("供应商挂了")

    monkeypatch.setattr(koubo, "refine", broken)
    assert produce(client, root, pid).status_code == 200
    run_clips(app, monkeypatch, pid)
    done = get(client, root, pid)
    assert done["produce"]["stage"] == "ready", done["produce"]
    assert not live(app)
    lip = quote["parts"]["lip"]
    assert account(app, root) == (
        START - quote["credits"] + saved(app, pid, quote) + lip,
        0,
    )


class FakeQuanyu:
    """视频数字人的替身：登记形象、提交、查询、下载、删形象都记下来。"""

    def __init__(self, states: dict[int, str]) -> None:
        self.states = states  # 第几个提交的任务 → 最后的状态
        self.calls: list[tuple[str, str]] = []
        self.uploads: list[str] = []
        self.models = 0
        self.tasks = 0

    def upload(self, path, mime, purpose):
        assert Path(path).is_file()
        self.uploads.append(purpose)
        return f"https://files/{Path(path).name}"

    def request(self, vendor, method, path, json=None):
        assert vendor == "quanyu"
        self.calls.append((method, path))
        if path == "/api/digital_human/models":
            self.models += 1
            return {"model": {"id": 100 + self.models}}
        if path == "/api/digital_human/submit":
            self.tasks += 1
            return {"task_id": f"t{self.tasks}"}
        if path.startswith("/api/status/"):
            number = int(path.rsplit("t", 1)[1])
            return {"status": self.states.get(number, "processing")}
        return {}

    def download(self, url, target, vendor):
        assert url.startswith(koubo.LIP_HOST) and vendor == "quanyu"
        Path(target).write_bytes(b"lip")


@needs_ffmpeg
def test_refine_submits_each_talking_shot_and_cleans_up(tmp_path):
    class Settings:
        ecom_video_mock = False
        video_editing_ffmpeg = FFMPEG

    clips = []
    for index in range(3):
        clip = tmp_path / f"clip-{index}.mp4"
        tone(clip, 2.0, (0.2, 1.5), video=True)
        clips.append(clip)
    for index in range(3):
        tone(tmp_path / f"line-{index}.mp3", 1.0, (0.1, 0.9))
    script = {
        "lines": [{"audio": f"line-{index}.mp3"} for index in range(3)],
        "shots": [
            {"kind": koubo.TALK, "lines": [0]},
            {"kind": koubo.CLOSE, "lines": [1]},
            {"kind": koubo.TALK, "lines": [2]},
        ],
    }
    vendor = FakeQuanyu({1: "completed", 2: "failed"})
    files, made = koubo.refine(
        Settings(),
        tmp_path,
        script,
        clips,
        vendor_of=lambda _s: vendor,
        sleep=lambda _s: None,
    )
    assert made == 1 and files[1] is None and files[2] is None
    assert files[0] is not None and files[0].read_bytes() == b"lip"
    assert vendor.uploads == ["digital_human_model", "digital_human_audio"] * 2
    deleted = [path for method, path in vendor.calls if method == "DELETE"]
    assert deleted == ["/api/digital_human/models/101", "/api/digital_human/models/102"]
    assert not list(tmp_path.glob("liptmp-*"))
    # 片段和配音都没变：再来一次直接用上次的结果，不提交、不计数
    again = FakeQuanyu({1: "failed"})
    files, made = koubo.refine(
        Settings(),
        tmp_path,
        script,
        clips,
        vendor_of=lambda _s: again,
        sleep=lambda _s: None,
    )
    assert files[0] is not None and files[0].read_bytes() == b"lip"
    # 第 3 镜上次失败了：只重交这一镜（这里也没做成），第 1 镜不再提交
    assert made == 0 and again.models == again.tasks == 1


# ------------------------------------------------------------------ 出镜人物从形象库选


def test_person_sources_start_empty_and_bad_choices_are_refused(spoken):
    client, root, _app, _ = spoken
    listed = client.get(root + "/talk/person-sources")
    assert listed.status_code == 200 and listed.json() == []
    odd = create_koubo(client, root, person_from="someone")
    assert odd.status_code == 422 and "出镜人物没有选对" in odd.text
    gone = create_koubo(client, root, person_from="avatar:own-avatar-x")
    assert gone.status_code == 404 and "没找到这个形象" in gone.text
    public = create_koubo(client, root, person_from="avatar:quanyu-public-1")
    assert public.status_code == 404
    plain = create(client, root, person_from="persona:p1")
    assert plain.status_code == 422 and "不能从形象库选" in plain.text


def test_a_library_person_becomes_the_person_photo(spoken, monkeypatch, tmp_path):
    client, root, app, writer = spoken
    cover = tmp_path / "cover.png"
    cover.write_bytes(_png())
    asked: list[tuple[str, str]] = []

    def cover_of(_session, _workspace, kind, key):
        asked.append((kind, key))
        return cover

    monkeypatch.setattr(people, "cover_of", cover_of)
    made = create_koubo(client, root, person_from="persona:p1")
    assert made.status_code == 200, made.text
    assert asked == [("persona", "p1")]
    pid = made.json()["id"]
    directory = Path(app.state.settings.video_media_dir) / "ecom-video" / pid
    assert (directory / "person-1.png").read_bytes() == _png()
    _options, script = stored(app, pid)
    assert script["refs"] == {"person": True, "scene": False}
    assert "用户上传了人物照" in writer.written()[-1][0]
    # 和上传的人物照只能二选一
    files = [
        ("images", ("p.png", _png(), "image/png")),
        ("images", ("q.png", _png(), "image/png")),
    ]
    data = {
        "feature": "koubo",
        "name": "MORI 保温杯",
        "points": POINTS,
        "roles": "product,person",
        "person_from": "persona:p1",
    }
    both = client.post(root + "/talk/projects", data=data, files=files)
    assert both.status_code == 422 and "两样只留一样" in both.text


def test_people_parse_and_store(tmp_path):
    assert people.parse("") is None
    assert people.parse(" avatar:own-avatar-1 ") == ("avatar", "own-avatar-1")
    assert people.parse("persona:p9") == ("persona", "p9")
    cover = tmp_path / "c.JPG"
    cover.write_bytes(b"x")
    (tmp_path / "proj").mkdir()
    assert people.store(cover, tmp_path / "proj") == "person-1.jpg"


@needs_ffmpeg
def test_redoing_a_talking_shot_holds_its_refine_again(spoken, monkeypatch):
    client, root, app, _ = spoken
    pid = create_koubo(client, root, lip="on").json()["id"]
    assert produce(client, root, pid).status_code == 200
    run_clips(app, monkeypatch, pid)
    done = get(client, root, pid)
    assert done["produce"]["stage"] == "ready", done["produce"]
    directory = Path(app.state.settings.video_media_dir)
    assert len(list(directory.rglob("lip-*.mp4"))) == 4
    each = koubo.LIP_CREDITS
    made: list[int] = []
    real = koubo.refine

    def counted(settings, folder, script, clips, **kwargs):
        files, count = real(settings, folder, script, clips, **kwargs)
        made.append(count)
        return files, count

    monkeypatch.setattr(koubo, "refine", counted)
    # 重做第 3 镜（人物镜头）的视频：补扣这一镜的精修，合成时只重修这一镜
    before, _ = account(app, root)
    third = done["shots"][2]
    redo = client.post(root + f"/projects/{pid}/shots/{third['id']}/video")
    assert redo.status_code == 200, redo.text
    assert ("ecom_lip", "gen_video", "active", each) in all_holds(app)
    clip = clip_prices(app, pid)[2]
    run_clips(app, monkeypatch, pid)
    again = get(client, root, pid)
    assert again["produce"]["stage"] == "ready", again["produce"]
    assert made == [1] and not live(app)
    assert account(app, root) == (before - clip - each, 0)
    # 重做插入镜头（第 2 镜）：不是人物镜头，不扣精修，也不重修
    before, _ = account(app, root)
    second = again["shots"][1]
    redo = client.post(root + f"/projects/{pid}/shots/{second['id']}/video")
    assert redo.status_code == 200, redo.text
    assert not [hold for hold in live(app) if hold[0] == "ecom_lip"]
    run_clips(app, monkeypatch, pid)
    assert get(client, root, pid)["produce"]["stage"] == "ready"
    assert made == [1, 0]
    clip = clip_prices(app, pid)[1]
    assert account(app, root) == (before - clip, 0)


@needs_ffmpeg
def test_a_redone_frame_holds_the_refine_and_a_failed_one_refunds_it(
    spoken, monkeypatch
):
    client, root, app, _ = spoken
    pid = create_koubo(client, root, lip="on").json()["id"]
    assert produce(client, root, pid).status_code == 200
    run_clips(app, monkeypatch, pid)
    done = get(client, root, pid)
    assert done["produce"]["stage"] == "ready", done["produce"]

    def broken(*_args, **_kwargs):
        raise RuntimeError("供应商挂了")

    monkeypatch.setattr(koubo, "refine", broken)
    first = done["shots"][0]
    redo = client.post(root + f"/projects/{pid}/shots/{first['id']}/image")
    assert redo.status_code == 200, redo.text
    holds = [hold for hold in live(app) if hold[0] == "ecom_lip"]
    assert holds == [("ecom_lip", "gen_video", "active", koubo.LIP_CREDITS)]
    run_clips(app, monkeypatch, pid)
    assert get(client, root, pid)["produce"]["stage"] == "ready"
    # 精修失败：这一镜的精修全退，成片照常出
    assert not live(app)
    lip_rows = [hold for hold in all_holds(app) if hold[0] == "ecom_lip"]
    assert lip_rows[-1][2] == billing.RELEASED


def test_add_lip_merges_into_one_hold_and_never_passes_the_full_price(
    spoken, monkeypatch
):
    client, root, app, _ = spoken
    pid = create_koubo(client, root, lip="on").json()["id"]
    with app.state.session_factory() as session:
        project = session.get(EcomVideoProjectRecord, pid)
        for position in (0, 2, 4, 6, 0, 2):
            flow.add_lip(session, project, position)
        flow.add_lip(session, project, 1)  # 插入镜头：不动
        session.commit()
        assert flow._lip_held(session, pid) == 4 * koubo.LIP_CREDITS
    holds = [hold for hold in live(app) if hold[0] == "ecom_lip"]
    assert holds == [("ecom_lip", "gen_video", "active", 4 * koubo.LIP_CREDITS)]


@needs_ffmpeg
def test_retrying_a_failed_shot_holds_every_talking_shot_not_refined_yet(
    spoken, monkeypatch
):
    # dev 实测（12-04）：第一轮第 3 镜视频失败，精修预扣随出片失败全退；重试这一镜时
    # 只补扣了这一镜，合成时第 1 镜也是第一次精修，结果少收了一镜
    client, root, app, _ = spoken
    pid = create_koubo(client, root, seconds="18", lip="on").json()["id"]
    assert produce(client, root, pid).status_code == 200
    run_clips(app, monkeypatch, pid, fail=(2,))
    failed = get(client, root, pid)
    assert failed["produce"]["stage"] == "failed", failed["produce"]
    # 出片失败后精修预扣还挂着；挂久了兜底扫描会退掉（dev 上就是这样），这里直接退
    with app.state.session_factory() as session:
        flow.release_lip(session, pid)
        session.commit()
    assert not [hold for hold in live(app) if hold[0] == "ecom_lip"]
    third = failed["shots"][2]
    redo = client.post(root + f"/projects/{pid}/shots/{third['id']}/video")
    assert redo.status_code == 200, redo.text
    each = koubo.LIP_CREDITS
    holds = [hold for hold in live(app) if hold[0] == "ecom_lip"]
    assert holds == [("ecom_lip", "gen_video", "active", 2 * each)]
    before, _ = account(app, root)
    clip = clip_prices(app, pid)[2]
    run_clips(app, monkeypatch, pid)
    done = get(client, root, pid)
    assert done["produce"]["stage"] == "ready", done["produce"]
    assert not live(app)
    # 两个人物镜头都精修了，两镜都收（加上这一镜的视频）
    assert account(app, root) == (before - clip - 2 * each, 0)
    _options, script = stored(app, pid)
    assert [bool(spec.get("lip")) for spec in script["shots"]] == [
        True,
        False,
        True,
        False,
    ]
