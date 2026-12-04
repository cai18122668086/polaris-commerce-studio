"""共用的逐句字段与规则检查（``ecom_talk_lines``）。"""

from __future__ import annotations

from typing import Any

from app import ecom_talk_lines as lines

POINTS = ("格子大小不一，笔、胶带、便利贴都能分开放", "奶油白，放桌上很干净")


def _line(text: str, shows: str, point: str | None = None) -> dict[str, Any]:
    return {"text": text, "action": "手指轻点", "shows": shows, "point": point}


def _shot(op: str, stage: int, *items: dict[str, Any]) -> dict[str, Any]:
    return {"op": op, "state": "桌上的状态", "stage": stage, "lines": list(items)}


def _desk_rules(**extra: Any) -> lines.LineRules:
    base: dict[str, Any] = {
        "points": POINTS,
        "function_points": frozenset({POINTS[0]}),
        "need_op": True,
        "ops": frozenset({"hold", "point", "detail", "put_in", "result"}),
        "generic_ops": frozenset({"hold", "point", "detail", "pinch"}),
        "generic_max": 3,
        "no_repeat_op": True,
        "progress": True,
        "done_tail": 2,
        "no_count_ops": frozenset({"lay_out"}),
    }
    base.update(extra)
    return lines.LineRules(**base)


def _good() -> dict[str, Any]:
    return {
        "shots": [
            _shot("hold", 0, _line("这个收纳盒看着普通", "拿着展示")),
            _shot("detail", 0, _line("格子有大有小", "插入特写")),
            _shot("put_in", 1, _line("笔和胶带分开放", "上手", POINTS[0])),
            _shot("result", 2, _line("放好就是这样", "效果", POINTS[0])),
            _shot("point", 2, _line("奶油白很干净", "拿着展示", POINTS[1])),
            _shot("result", 2, _line("桌上一下清爽了", "效果", POINTS[1])),
        ]
    }


def test_koubo_only_checks_points_and_shows() -> None:
    raw = {
        "shots": [
            {
                "lines": [
                    _line("这瓶身体乳", "拿着展示"),
                    _line("吸收快", "效果", "吸收快"),
                ]
            },
            {"lines": [_line("按一下就出来", "上手", "吸收快")]},
        ]
    }
    assert lines.check(raw, lines.LineRules(points=("吸收快",))) == []


def test_good_desk_script_passes_and_points_are_normalised() -> None:
    raw = _good()
    raw["shots"][2]["lines"][0]["point"] = "格子大小不一"  # 只写了一半
    assert lines.check(raw, _desk_rules()) == []
    assert raw["shots"][2]["lines"][0]["point"] == POINTS[0]


def test_bad_shows_and_function_point_not_demonstrated() -> None:
    raw = _good()
    raw["shots"][2]["lines"][0]["shows"] = "随便"
    raw["shots"][3]["lines"][0]["shows"] = "拿着展示"
    problems = lines.check(raw, _desk_rules())
    assert any("shows「随便」" in p for p in problems)
    assert any("功能卖点" in p for p in problems)


def test_generic_cap_and_repeat_op() -> None:
    raw = _good()
    raw["shots"][2]["op"] = "point"
    raw["shots"][3]["op"] = "hold"
    problems = lines.check(raw, _desk_rules())
    assert any("通用动作用了 5 镜" in p for p in problems)
    raw = _good()
    raw["shots"][4]["op"] = "result"
    assert any("同一个动作 result" in p for p in lines.check(raw, _desk_rules()))


def test_state_cannot_go_back_and_tail_must_be_done() -> None:
    raw = _good()
    raw["shots"][4]["stage"] = 0  # 收纳盒又画成空的
    problems = lines.check(raw, _desk_rules())
    assert any("退回去" in p for p in problems)
    assert any("镜头 5 是结尾" in p for p in problems)


def test_forced_ops_unknown_op_and_missing_state() -> None:
    raw = _good()
    raw["shots"][1]["op"] = "rotate"
    raw["shots"][2]["state"] = ""
    problems = lines.check(raw, _desk_rules(forced_ops={0: "open_box"}))
    assert any("镜头 1 的 op 必须是 open_box" in p for p in problems)
    assert any("op「rotate」不在可用动作里" in p for p in problems)
    assert any("镜头 3 缺少 state" in p for p in problems)


def test_lay_out_must_not_count() -> None:
    raw = _good()
    raw["shots"][4] = _shot("lay_out", 2, _line("一盒里面是十袋", "拿着展示"))
    rules = _desk_rules(
        ops=frozenset({"hold", "point", "detail", "put_in", "result", "lay_out"})
    )
    assert any("不要报具体数量" in p for p in lines.check(raw, rules))


def test_shown_share() -> None:
    raw = _good()
    for shot in raw["shots"]:
        for line in shot["lines"]:
            if line["point"]:
                line["shows"] = "只讲"
    rules = _desk_rules(function_points=frozenset())
    assert any("至少要 70%" in p for p in lines.check(raw, rules))


def test_stored_fields() -> None:
    shot = {"op": "put_in", "state": "放了一半", "stage": "1", "role": "上手1"}
    line = {"text": "x", "shows": "上手", "point": None}
    assert lines.shot_fields(shot) == {
        "op": "put_in",
        "state": "放了一半",
        "role": "上手1",
        "stage": 1,
    }
    assert lines.line_fields(line, shot) == {
        "point": None,
        "shows": "上手",
        "op": "put_in",
    }
    assert lines.line_fields({"text": "旧稿子"}, {}) == {}


def test_point_kinds() -> None:
    raw = {
        "point_kinds": [
            {"point": "格子大小不一", "kind": "功能"},
            {"point": POINTS[1], "kind": "体验"},
            {"point": "不存在的卖点", "kind": "功能"},
            {"point": POINTS[1], "kind": "乱写"},
        ]
    }
    assert lines.point_kinds(raw, POINTS) == {POINTS[0]: "功能", POINTS[1]: "体验"}
    assert lines.function_points(raw, POINTS) == frozenset({POINTS[0]})
    assert lines.function_points({}, POINTS) == frozenset()
