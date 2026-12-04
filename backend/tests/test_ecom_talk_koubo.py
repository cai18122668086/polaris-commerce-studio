"""口播带货：功能规则、规格检查和提示词、首帧核对、换声音与对齐、共用的那条流程。"""

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from app import ecom_talk_dub as dubbing
from app import ecom_talk_features as features
from app import ecom_talk_flow as flow
from app import ecom_talk_koubo as koubo
from app import ecom_talk_script as scripts
from app import ecom_talk_usage as usage
from app import ecom_video_provider as provider
from app.ecom_video_models import EcomVideoProjectRecord
from app.ecom_video_provider import EcomVideoError
from app.gen_voice import media_seconds
from tests.test_ecom_talk_flow import get, produce, run_clips
from tests.test_ecom_talk_script import create, filler, make_script, talk  # noqa: F401
from tests.test_ecom_video_scenarios import FFMPEG

needs_ffmpeg = pytest.mark.skipif(not FFMPEG, reason="needs ffmpeg")

FOUND = {"category": "厨具餐具", "dense_text": False, "gender": "female", "target": 30}


def koubo_script(seed: int = 1, **changes: Any) -> dict[str, Any]:
    """模型写回来的一份口播带货稿：人物镜头 2 句 × 14 字，特写 2 句 × 16 字，共 120 字。

    kind / scale 故意乱写（按位置写回去，不靠模型抄对）。
    """
    shots = []
    for position in range(4):
        size = 14 if position % 2 == 0 else 16
        lines = []
        for k in range(2):
            slot = position * 2 + k
            text = filler(seed, slot, size)
            if slot == 0:
                text = "杯子" + text[2:]
            lines.append({"text": text, "action": "手指点一下杯身", "tag": "亮相"})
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
        "shots": shots,
    }
    script.update(changes)
    return script


def with_line(position: int, k: int, **changes: Any) -> dict[str, Any]:
    raw = koubo_script()
    raw["shots"][position]["lines"][k].update(changes)
    return raw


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
        self.count += 1
        if "口播带货" in system:
            return json.dumps(koubo_script(self.count))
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


def assembled() -> dict[str, Any]:
    """规格检查过了以后存下来的稿子的样子（提示词函数吃的是这个）。"""
    raw = koubo_script()
    koubo.normalize(raw)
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
        "chars": 120,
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
    # 口播带货成片约 25 秒（人物镜头 8 秒档装不下更多字），页面写「约」
    assert by_id["koubo"]["seconds"] == [25] and by_id["koubo"]["about_seconds"]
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
        assert rules.ruler_rate == (5.0, 6.5)
    assert features.KOUBO.frame_check is not None and features.KOUBO.dub is not None
    assert features.KOUBO.first_follows_peer


def test_options_take_only_the_gender():
    assert koubo.options() == {"gender": "female"}
    assert koubo.options(gender="male", narration="off") == {"gender": "male"}
    with pytest.raises(ValueError, match="女或男"):
        koubo.options(gender="robot")
    assert koubo.context({"gender": "male"}) == {"gender": "male"}
    assert koubo.context({"gender": "x"}) == {"gender": "female"}


# ------------------------------------------------------------------ 规格检查


def test_a_good_script_passes_and_the_shot_design_is_fixed_by_position():
    raw = koubo_script()
    total, problems = koubo.script_problems(raw, 30, FOUND)
    assert (total, problems) == (120, [])
    assert [shot["kind"] for shot in raw["shots"]] == list(koubo.KINDS)
    assert [shot["scale"] for shot in raw["shots"]] == list(koubo.SCALES)
    assert koubo.speaking({"shots": raw["shots"]}) == [True, False, True, False]


def test_the_person_may_not_read_letters_or_digits_but_the_voice_over_may():
    bad = with_line(0, 1, text="这个MORI的杯子我用了有半年")
    assert any("英文字母和数字" in p for p in koubo.script_problems(bad, 30, FOUND)[1])
    fine = with_line(1, 0, text="牌子是MORI内胆三一六不锈钢")
    assert koubo.script_problems(fine, 30, FOUND)[1] == []


def test_the_person_says_two_short_lines():
    raw = koubo_script()
    raw["shots"][0]["lines"].append(dict(raw["shots"][0]["lines"][0]))
    problems = koubo.script_problems(raw, 30, FOUND)[1]
    assert any("人物口播，有 3 句" in p for p in problems)
    long = with_line(2, 0, text=filler(3, 9, 20))
    problems = koubo.script_problems(long, 30, FOUND)[1]
    assert any("每句必须 10–16 字" in p for p in problems)
    assert any("镜头 3 是人物口播，口播 34 字" in p for p in problems)


@pytest.mark.parametrize(
    "action", ["把杯子往前送到镜头前", "把杯子举起来", "把杯子拿远一点"]
)
def test_a_close_up_may_not_move_the_product_away_from_the_lens(action):
    problems = koubo.script_problems(with_line(1, 0, action=action), 30, FOUND)[1]
    assert any("镜头 2 是手持特写，动作里" in p for p in problems)
    # 人物镜头里往前送一下再收回是可以的
    assert koubo.script_problems(with_line(0, 0, action=action), 30, FOUND)[1] == []


@pytest.mark.parametrize("action", ["把杯子转一圈", "拧开杯盖", "翻过来看背面"])
def test_turning_or_opening_the_product_is_sent_back(action):
    for position in (0, 1):
        problems = koubo.script_problems(
            with_line(position, 0, action=action), 30, FOUND
        )[1]
        assert any("转动、翻面或开盖" in p for p in problems)


def test_person_and_total_chars_are_required():
    problems = koubo.script_problems(koubo_script(person=" "), 30, FOUND)[1]
    assert "缺少 person" in problems
    short = koubo_script()
    for position in (1, 3):
        short["shots"][position]["lines"] = short["shots"][position]["lines"][:1]
    problems = koubo.script_problems(short, 30, FOUND)[1]
    assert any("总字数 88" in p for p in problems)
    assert koubo.chars_range(30) == (103, 136)


# ------------------------------------------------------------------ 提示词


def test_system_prompt_fixes_the_four_shots_and_follows_the_gender():
    text = koubo.system_prompt(30, {"gender": "male"})
    assert "口播带货" in text and "虚构的普通男性" in text
    assert "103–136 字" in text and "不出现英文字母和阿拉伯数字" in text
    assert "他对着镜头把这个镜头的话说出来" in text
    assert "虚构的普通女性" in koubo.system_prompt(30, {})


def test_frame_prompts_put_the_product_first_and_keep_faces_out_of_close_ups():
    script = assembled()
    person = koubo.frame_prompt(script, 0)
    assert "第一张参考图是商品图" in person and "正面正对镜头" in person
    assert "至少占画面高度的三分之一" in person and "虚构的普通人" in person
    assert "近景：人物胸口以上入镜" in person
    assert "中景：镜头退后一点" in koubo.frame_prompt(script, 2)
    close = koubo.frame_prompt(script, 1)
    assert "画面里没有人脸" in close and "第一张参考图是商品图" in close
    assert "虚构的普通人" not in close
    assert "同一个人" in koubo.FOLLOW and "同一双手" in koubo.FOLLOW


def test_video_prompts_make_the_person_say_the_lines_and_the_close_up_silent():
    script = assembled()
    lines = script["lines"]
    person = koubo.beat_prompt(script, 0, 8)
    assert f"「{lines[0]['text']}{lines[1]['text']}」" in person
    assert "每个字都照着念" in person and "说完就停" in person
    assert "0–4 秒：" in person and "4–8 秒：" in person
    close = koubo.beat_prompt(script, 1, 6)
    assert "不出现人脸和人的上半身" in close and "没有人说话" in close
    assert lines[2]["text"] not in close
    for text in (person, close):
        assert "不转动、不翻到背面" in text and "不要字幕" in text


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
    assert koubo.voice_target(script, 30.0) == pytest.approx(120 / koubo.VOICE_RATE)
    assert koubo.voice_target({}, 30.0) == 30.0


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
    for change in (
        {"color": "明显不同"},
        {"shape": "轻微偏差"},
        {"text": "部分走样"},
        {"text": "看不清"},
        {"front": False},
        {"size_ok": False},
    ):
        assert not koubo.same_product({**SAME, **change})


def test_frame_check_compares_person_shots_and_looks_for_faces_in_close_ups(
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
    assert seen[0] == (koubo.SAME_SYSTEM, ["p1.png", "p2.png", "frame.png"])
    close = {"face": False, "color": "一致", "shape": "轻微偏差", "text": "看不清"}
    answers += [{**close, "face": True, "note": "露出下巴"}, close]
    assert "出现了人脸" in koubo.frame_check(None, script, 1, products, frame)
    assert koubo.frame_check(None, script, 3, products, frame) == ""
    assert seen[-1] == (koubo.CLOSE_SYSTEM, ["p1.png", "p2.png", "frame.png"])
    # 特写里的商品明显换了样子（小样里杯盖被画成了另一款）也要重出；轻微的放过
    answers.append({**close, "shape": "明显不同", "note": "杯盖变成了翻盖款"})
    assert koubo.frame_check(None, script, 3, products, frame) == "杯盖变成了翻盖款"
    assert koubo.close_product_off({**close, "text": "明显走样"})
    assert koubo.close_product_off({**close, "color": "明显不同"})
    assert not koubo.close_product_off({**close, "text": "部分走样"})
    # 看图本身失败不拦出片
    answers.append(EcomVideoError("ECOM_VIDEO_CHAT_FAILED", "x"))
    assert koubo.frame_check(None, script, 0, products, frame) == ""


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

    # 第一句原声说了 2.5 秒，配音只有 1.8 秒：要放慢到 0.72，超出事后变速的范围
    heard = [(0.4, 2.9), (3.8, 5.8)]
    pieces, info = dubbing.plan_speaking([0, 1], [14, 14], voice, heard, 8.0, respeak)
    assert asked == [(0, 0.75)]
    assert info["speeds"] == [0.75, 1.0]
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
    assert body["plan_status"] == "planned" and len(body["shots"]) == 4
    assert [s["kind"] for s in body["shots"]] == list(koubo.KINDS)
    assert [s["scale"] for s in body["shots"]] == list(koubo.SCALES)
    assert body["script"]["scene"]["key"] == "koubo_sofa"
    assert body["script"]["warnings"] == []
    options, script = stored(app, body["id"])
    assert options["feature"] == "koubo" and options["gender"] == "male"
    assert "narration" not in options
    assert script["gender"] == "male" and script["person"]
    assert (script["chars_min"], script["chars_max"]) == (103, 136)
    system, text = writer.written()[0]
    assert "口播带货" in system and "虚构的普通男性" in system
    assert "出镜人物：男性。" in text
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
    assert [s["image_status"] for s in going["shots"]] == ["ready"] * 4
    assert [s["seconds"] for s in going["shots"]] == [8] * 4
    assert not going["shots"][0]["image_prompt"].startswith(koubo.FOLLOW)
    for shot in going["shots"][1:]:
        assert shot["image_prompt"].startswith(koubo.FOLLOW)
    _options, script = stored(app, pid)
    for index, shot in enumerate(going["shots"]):
        lines = [script["lines"][i] for i in script["shots"][index]["lines"]]
        voice = sum(float(line["dur"]) for line in lines)
        if index % 2 == 0:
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
    assert [spec["sync"]["speaking"] for spec in script["shots"]] == [False] * 4
    assert script["shots"][0]["sync"]["problem"] == "片段里没量到人声"
    assert "problem" not in script["shots"][1]["sync"]
    # 成片页在这两镜上给一句提示，别的镜头没有
    assert done["script"]["shot_notes"] == [koubo.MOUTH_NOTE, "", koubo.MOUTH_NOTE, ""]
    starts = [float(line["start"]) for line in script["lines"]]
    assert starts == sorted(starts) and starts[0] == 0
    ends = [float(line["end"]) for line in script["lines"]]
    assert all(a <= b for a, b in zip(ends, starts[1:], strict=False))
    directory = Path(app.state.settings.video_media_dir)
    assert not list(directory.rglob("dubtmp-*"))  # 中间文件用完就删
    with app.state.session_factory() as session:
        ruler = session.get(EcomVideoProjectRecord, pid).analysis["ruler"]
    assert ruler["total"] == 8 and ruler["program"]["shots"] == 4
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
    assert len(seen["clips"]) == 4 and seen["voice"]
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

    def frame(_settings, prompt, references, aspect, model):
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

    def frame(_settings, prompt, references, aspect, model):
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


@pytest.mark.parametrize("action", ["把杯子放下再拿起", "换手握住杯身", "把杯子摆正"])
def test_a_close_up_keeps_one_grip(action):
    problems = koubo.script_problems(with_line(1, 1, action=action), 30, FOUND)[1]
    assert any("镜头 2 是手持特写" in p and "同一种握法" in p for p in problems)
    assert "不要写放下、换手、松开重新抓、摆正这类动作" in koubo.system_prompt(
        25, FOUND
    )


def test_the_close_up_video_prompt_holds_the_grip_to_the_last_frame():
    script = assembled()
    for line in script["lines"]:
        line.update(start=0.0, end=3.0)
    close = koubo.beat_prompt(script, 1, 8)
    assert scripts.HOLD in close and scripts.KEEP_ON in close
    assert scripts.HOLD not in koubo.beat_prompt(script, 0, 8)


def test_koubo_is_about_25_seconds_and_the_char_range_does_not_move():
    assert koubo.SECONDS == (25,) and features.KOUBO.seconds == (25,)
    assert features.KOUBO.about and not features.HANDHELD.about
    assert features.HANDHELD.seconds == features.WEAR.seconds == (30,)
    # 旧项目存的目标是 30：字数范围一样（103–136），重写不会突然要更多字
    assert koubo.chars_range(25) == koubo.chars_range(30) == (103, 136)
    assert "成片约 25 秒" in koubo.system_prompt(25, FOUND)


def test_a_koubo_project_defaults_to_25_seconds_and_refuses_30(spoken):
    client, root, _app, _writer = spoken
    made = create(client, root, feature="koubo")
    assert made.status_code == 200, made.text
    assert get(client, root, made.json()["id"])["script"]["target_seconds"] == 25
    refused = create(client, root, feature="koubo", seconds="30")
    assert refused.status_code == 422
    assert refused.json()["error"]["message"] == "目前只支持 25 秒。"
    # 手持讲解仍是 30 秒，不认 25
    assert create(client, root, seconds="25").status_code == 422
    plain = create(client, root).json()
    assert get(client, root, plain["id"])["script"]["target_seconds"] == 30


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
