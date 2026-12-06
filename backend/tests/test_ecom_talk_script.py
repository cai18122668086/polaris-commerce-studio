"""手持讲解 · E3-A：规格检查、场景轮换、选组合、相似度重写、话术库缺席的退路、接口。"""

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import ecom_library as library
from app import ecom_talk_flow as flow
from app import ecom_talk_routes
from app import ecom_talk_script as scripts
from app import ecom_video_provider as provider
from app.main import create_app
from app.models import WorkspaceCreditAccountRecord
from tests.test_auth_external import (
    FakeExternalAuthBackend,
    external_settings,
    verified_identity,
)
from tests.test_ecom_video_scenarios import FFMPEG, InlineEngine, _png

PLAN = [
    ("近景", "手持展示", "主场景"),
    ("特写", "细节特写", "主场景"),
    ("中景", "使用场景", "使用场景"),
    ("近景", "手持展示", "主场景"),
]


def filler(seed: int, slot: int, count: int) -> str:
    """Deterministic text without punctuation; different seeds share almost nothing."""
    return "".join(
        chr(0x4E00 + (seed * 997 + slot * 131 + i * 37) % 2500) for i in range(count)
    )


def make_script(seed: int = 1, **changes: Any) -> dict[str, Any]:
    """Passes ``script_problems`` (4 镜，每镜 2 句 × 20 字，共 160 字)。"""
    shots = []
    for position, (scale, kind, where) in enumerate(PLAN):
        lines = []
        for k in range(2):
            slot = position * 2 + k
            text = filler(seed, slot, 20)
            if slot == 0:
                text = "杯子" + text[2:]
            lines.append({"text": text, "action": "手扶住杯身平移一点", "tag": "亮相"})
        shots.append(
            {
                "scale": scale,
                "kind": kind,
                "where": where,
                "view": f"第 {position + 1} 镜的画面",
                "lines": lines,
            }
        )
    script = {
        "scene": "白色书桌上放着键盘和水杯",
        "use_scene_key": "living",
        "use_scene": "客厅茶几上放着遥控器和纸巾盒",
        "light": "白天窗边的自然光",
        "hand": "年轻女性的右手",
        "product_word": "杯子",
        "shots": shots,
    }
    script.update(changes)
    return script


class Writer:
    """Stands in for the text model: 认品类 and 写稿 (queue = special answers)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.queue: list[Any] = []
        self.category = "厨具餐具"
        self.dense = False
        self.count = 0

    @property
    def scripts_written(self) -> list[str]:
        return [
            text for system, text in self.calls if system != scripts.IDENTIFY_SYSTEM
        ]

    def __call__(self, _settings, system, text, images=None, *, timeout=240):
        self.calls.append((system, text))
        if system == scripts.IDENTIFY_SYSTEM:
            return json.dumps({"category": self.category, "dense_text": self.dense})
        if self.queue:
            item = self.queue.pop(0)
            if isinstance(item, Exception):
                raise item
            return item if isinstance(item, str) else json.dumps(item)
        self.count += 1
        return json.dumps(make_script(self.count))


@pytest.fixture
def talk(tmp_path, monkeypatch):
    monkeypatch.delenv(library.ENV_DIR, raising=False)
    library.reset()
    auth = FakeExternalAuthBackend(
        identity=verified_identity(email="1474953130@qq.com")
    )
    settings = external_settings(tmp_path).model_copy(
        update={
            "ecom_video_enabled": True,
            "ecom_video_mock": True,
            "video_media_dir": tmp_path / "media",
            "video_editing_ffmpeg": FFMPEG or "ffmpeg",
            "ecom_video_mock_seconds": 0,
        }
    )
    writer = Writer()
    monkeypatch.setattr(provider, "chat", writer)

    def no_image(*_args, **_kwargs):
        raise AssertionError("模拟通道下不应该调真实生图")

    monkeypatch.setattr(provider, "storyboard_image", no_image)
    monkeypatch.setattr(flow, "submit", lambda job, *args: job(*args))
    app = create_app(settings, auth)
    if not any(getattr(r, "path", "").endswith("/talk/projects") for r in app.routes):
        app.include_router(ecom_talk_routes.router)  # 总控在 main.py 注册之前
    with TestClient(app) as client:
        real = getattr(app.state, "ecom_video_engine", None)
        if real is not None:
            real.stop()
        app.state.ecom_video_engine = InlineEngine()
        ws = client.get("/api/v1/workspaces").json()[0]["id"]
        with app.state.session_factory() as session:
            session.get(WorkspaceCreditAccountRecord, ws).balance_credits = 100_000
            session.commit()
        root = f"/api/v1/ecom-video/workspaces/{ws}"
        yield client, root, app, writer
    library.reset()


def create(client, root, **form):
    files = [("images", ("p.png", _png(), "image/png"))]
    data = {"name": "MORI 保温杯", "points": "316 不锈钢内胆\n杯盖带提手", **form}
    return client.post(root + "/talk/projects", data=data, files=files)


def builtin() -> library.Library:
    library.reset()
    return library._load("")


# ------------------------------------------------------------------ 规格检查


def test_a_good_script_has_no_problems():
    chars, problems = scripts.script_problems(make_script(), 30)
    assert (chars, problems) == (160, [])


def _with_action(action: str) -> dict[str, Any]:
    script = make_script()
    script["shots"][0]["lines"][1]["action"] = action
    return script


@pytest.mark.parametrize(
    "action", ["杯身向左转十五度后回正", "把杯子翻过来看底部", "杯子稍微倾斜一点"]
)
def test_any_product_may_not_turn_flip_or_tilt(action):
    _chars, problems = scripts.script_problems(_with_action(action), 30)
    assert any("转动、翻面或倾斜" in p for p in problems), problems


def test_part_names_with_turn_characters_are_not_rotation():
    # 翻盖包的「翻盖」是部件名，不是动作
    _chars, problems = scripts.script_problems(_with_action("手指轻点翻盖上的方扣"), 30)
    assert problems == []


def test_spec_problems_are_all_reported():
    script = make_script()
    script["shots"][1]["scale"] = "近景"  # 相邻相同 + 没有特写
    script["shots"][2]["kind"] = "手持展示"  # 没有使用场景
    script["shots"][0]["lines"][0]["action"] = "把杯子拿近镜头"
    script["shots"][3]["lines"].append({"text": filler(9, 9, 20), "action": "停稳"})
    script["shots"][3]["lines"].append({"text": filler(9, 8, 20), "action": "停稳"})
    _chars, problems = scripts.script_problems(script, 30)
    text = "；".join(problems)
    for expected in (
        "镜头 1 和镜头 2 景别相同",
        "缺少特写镜头",
        "缺少使用场景镜头",
        "不能有拿近",
        "镜头 4 有 4 句",
        "镜头 4 口播 80 字",
        "总字数 200",
    ):
        assert expected in text, (expected, problems)
    _chars, few = scripts.script_problems({**make_script(), "shots": []}, 30)
    assert "镜头数是 0，必须恰好 4 个" in few


def test_copied_sample_sentences_are_caught():
    script = make_script()
    script["shots"][2]["lines"][0]["text"] = "我真的觉得这个杯子拿在手里特别舒服不骗你"
    hits = scripts.copied_lines(script, ["这个杯子拿在手里特别舒服，颜色也好看"])
    assert len(hits) == 1 and "第 5 句" in hits[0]
    assert scripts.copied_lines(make_script(), ["这个杯子拿在手里特别舒服"]) == []


# ------------------------------------------------------------------ 取场景


def test_scene_rotates_across_recent_projects_and_with_change_scene():
    data = builtin()
    first = scripts.pick_scene(data, "厨具餐具", [])
    assert first["key"] == "desk_plain" and first["ref"] == "desk_plain#0"
    assert first["props"] and first["choices"] == 4
    # 最近的片子用过书桌：这次换下一个推荐的
    second = scripts.pick_scene(data, "厨具餐具", [first["ref"]])
    assert second["key"] == "living"
    # 都用过一遍：回到用得最少的，并换一个具体样子
    used = ["desk_plain#0", "living#0", "kitchen#0", "table_cloth#0"]
    third = scripts.pick_scene(data, "厨具餐具", used)
    assert third["ref"] == "desk_plain#1" and third["variant"] != first["variant"]
    # 用户点「换场景」：同样的历史，取下一个
    changed = scripts.pick_scene(data, "厨具餐具", [], skip=1)
    assert changed["key"] == "living"
    # 使用场景候选不含主场景自己
    assert first["key"] not in {item["key"] for item in first["use_candidates"]}
    # 不认识的品类按「其他」
    assert scripts.pick_scene(data, "没有的品类", [])["key"] == "desk_plain"


def test_scene_types_unfit_for_handheld_are_skipped(tmp_path):
    pool = json.loads((library.BUILTIN_DIR / "scene_pool.json").read_text("utf-8"))
    scenes = pool["pools"]["内置"]["scenes"]
    scenes.append({**scenes[0], "key": "face_room", "name": "人物出镜"})
    pool["categories"]["女装"]["recommended"] = [
        {"key": "face_room", "from": "category", "count": 5},
        {"key": "bed", "from": "category", "count": 1},
    ]
    (tmp_path / "scene_pool.json").write_text(json.dumps(pool), "utf-8")
    library.reset()
    data = library._load(str(tmp_path))
    picked = scripts.pick_scene(data, "女装", [])
    assert picked["key"] == "bed"
    assert "face_room" not in {item["key"] for item in picked["use_candidates"]}
    library.reset()


# ------------------------------------------------------------------ 选组合


def test_combo_is_stable_and_never_uses_price_without_a_price():
    data = builtin()
    product = {"name": "杯子", "price": ""}
    one = scripts.choose_combo("厨具餐具", product, [], library=data, seed="p:0:0")
    assert one == scripts.choose_combo(
        "厨具餐具", product, [], library=data, seed="p:0:0"
    )
    assert set(one) == {"opening", "structure", "ending", "persona", "selling"}
    assert len(one["selling"]) == 2 and len(set(one["selling"])) == 2
    seen = set()
    for n in range(60):
        combo = scripts.choose_combo(
            "厨具餐具", product, [], library=data, seed=f"p:{n}:0"
        )
        assert combo["opening"] != "price" and "value" not in combo["selling"]
        seen.add(combo["opening"])
    assert seen == {"result_first", "introduce", "question"}  # 都抽得到
    priced = {
        scripts.choose_combo(
            "厨具餐具", {"price": "59 元"}, [], library=data, seed=f"p:{n}:0"
        )["opening"]
        for n in range(80)
    }
    assert "price" in priced


def test_combo_avoids_the_last_opening_and_what_was_just_rejected():
    data = builtin()
    product = {"price": ""}
    for n in range(40):
        recent = [{"combo": {"opening": "introduce", "ending": "urge_try"}}]
        combo = scripts.choose_combo(
            "厨具餐具", product, recent, library=data, seed=f"x:{n}"
        )
        assert combo["opening"] != "introduce"
        again = scripts.choose_combo(
            "厨具餐具", product, recent, library=data, seed=f"x:{n}", avoid=[combo]
        )
        assert again["opening"] not in {"introduce", combo["opening"]}
        assert again["ending"] != combo["ending"]


def test_combo_skips_thin_and_unusable_pattern_classes(tmp_path):
    patterns = json.loads((library.BUILTIN_DIR / "script_patterns.json").read_text())

    def item(key, share, thin=False, categories=()):
        return {
            "key": key,
            "name": key,
            "share": share,
            "thin": thin,
            "categories": list(categories),
            "examples": ["别人的一句原话示例文本"],
            "sample_ids": ["1"],
        }

    patterns["opening"] = [
        item("greeting", 0.5),  # 打招呼：不用
        item("other", 0.3),  # 其他：没有统一写法
        item("suspense", 0.1, thin=True),  # 样本不足 3 条
        item("scene", 0.05, categories=["厨具餐具"]),
        item("question", 0.05),
    ]
    (tmp_path / "script_patterns.json").write_text(json.dumps(patterns), "utf-8")
    library.reset()
    data = library._load(str(tmp_path))
    seen = {
        scripts.choose_combo("厨具餐具", {}, [], library=data, seed=f"s:{n}")["opening"]
        for n in range(60)
    }
    assert seen == {"scene", "question"}
    brief, quoted = scripts.combo_brief(
        data, {"opening": "scene", "ending": "sum_up", "selling": ["detail"]}, []
    )
    assert "一个字都不要照抄" in brief and quoted == ["别人的一句原话示例文本"]
    library.reset()


# ------------------------------------------------------------------ 相似度


def texts(script: dict[str, Any]) -> list[str]:
    return [line["text"] for shot in script["shots"] for line in shot["lines"]]


def test_similarity_separates_same_pattern_from_different_scripts():
    same = scripts.similarity(texts(make_script(1)), [texts(make_script(1))])
    assert same["score"] == 1.0 and same["too_similar"] and same["opening_same"]
    different = scripts.similarity(texts(make_script(1)), [texts(make_script(2))])
    assert different["score"] < scripts.SIMILAR and not different["too_similar"]
    # 两轮小样的毛病：字面不同，但都是「今天分享…」开头、「…可以去试一下」结尾
    a = ["今天分享我手里这副奶白色的耳机", "耳罩这一圈做得挺厚", "喜欢的可以去试一下"]
    b = ["今天分享我手上这只雾蓝色杯子", "杯身是这种哑光的", "喜欢这种的可以去试一下"]
    alike = scripts.similarity(a, [texts(make_script(3)), b], ("耳机", "杯子"))
    assert alike["most_similar"] == 1 and alike["too_similar"]
    assert alike["opening_same"] and alike["ending_same"]
    assert scripts.similarity(a, [])["score"] == 0.0


# ------------------------------------------------------------------ 写稿


def write(writer, monkeypatch, recent=(), **kwargs):
    monkeypatch.setattr(provider, "chat", writer)
    return scripts.write_script(
        None,  # type: ignore[arg-type]
        builtin(),
        project_id="proj",
        product={"name": "保温杯", "info": "316 内胆；带提手", "price": ""},
        images=[],
        target=30,
        recent=list(recent),
        **kwargs,
    )


def test_write_script_retries_with_the_problems_until_it_fits(monkeypatch):
    writer = Writer()
    bad = make_script(5)
    bad["shots"][0]["lines"][0]["action"] = "把杯子转一圈"
    writer.queue = [bad, make_script(6)]
    script = write(writer, monkeypatch)
    assert len(writer.scripts_written) == 2
    assert "上一版有这些问题" in writer.scripts_written[1]
    assert "全片不能转动商品" in writer.scripts_written[1]
    assert script["chars"] == 160 and len(script["lines"]) == 8
    assert [spec["scale"] for spec in script["shots"]] == [
        "近景",
        "特写",
        "中景",
        "近景",
    ]
    assert script["lines"][3] == {
        "index": 3,
        "shot": 1,
        "text": filler(6, 3, 20),
        "action": "手扶住杯身平移一点",
        "tag": "亮相",
    }
    # 话术库缺席：走内置小表，记下版本、组合、签名
    assert script["patterns_version"] == "builtin-0" and script["exemplars"] == []
    assert script["combo"]["opening"] in scripts.OPENING_GUIDE
    assert script["signature"]["first_words"] == "杯子" + filler(6, 0, 20)[2:4]
    assert script["category"] == "厨具餐具" and script["dense_text"] is False
    assert script["scene"]["key"] == "desk_plain" and script["scene"]["can_change"]
    assert script["props"]["main"] and script["props"]["use"]  # 场景池的周围物品


def test_write_script_gives_up_after_three_out_of_spec_drafts(monkeypatch):
    writer = Writer()
    writer.queue = [{"shots": []}] * 9
    with pytest.raises(provider.EcomVideoError) as caught:
        write(writer, monkeypatch)
    assert caught.value.code == "ECOM_TALK_SCRIPT_SPEC"
    assert len(writer.scripts_written) == 9  # 3 个组合 × 3 次


def test_too_similar_draft_is_rewritten_with_another_combo(monkeypatch):
    writer = Writer()
    old = scripts._assemble(
        make_script(7),
        160,
        target=30,
        category="厨具餐具",
        dense=False,
        pick=scripts.pick_scene(builtin(), "厨具餐具", []),
    )
    old["combo"] = {"opening": "introduce", "ending": "urge_try"}
    writer.queue = [make_script(7), make_script(8)]  # 第一版和旧稿一模一样
    script = write(writer, monkeypatch, recent=[old])
    assert len(writer.scripts_written) == 2
    assert script["lines"][0]["text"].endswith(filler(8, 0, 20)[2:])
    assert script["similarity"]["rounds"] == 2
    assert script["similarity"]["score"] < scripts.SIMILAR
    first_brief, second_brief = (
        text.split("【这一条的写法】")[1].split("\n\n")[0]
        for text in writer.scripts_written
    )
    assert first_brief != second_brief  # 换了组合
    assert "最近几条稿子的第一句是" in first_brief
    # 场景也轮换：旧稿用了书桌，这次不再是书桌
    assert script["scene"]["key"] != old["scene"]["key"]


def test_when_every_draft_is_similar_the_least_similar_one_is_kept(monkeypatch):
    writer = Writer()
    old = scripts._assemble(
        make_script(7),
        160,
        target=30,
        category="厨具餐具",
        dense=False,
        pick=scripts.pick_scene(builtin(), "厨具餐具", []),
    )
    near = make_script(7)
    near["shots"][3]["lines"][1]["text"] = filler(70, 1, 20)  # 只有结尾不一样
    writer.queue = [make_script(7), near, make_script(7)]
    script = write(writer, monkeypatch, recent=[old])
    assert len(writer.scripts_written) == 3
    assert script["lines"][-1]["text"] == filler(70, 1, 20)
    assert script["similarity"]["too_similar"]


def test_prompts_carry_the_five_planning_rules():
    system = scripts.system_prompt(30)
    assert "156–171 字" in system
    assert "全片不转动、不翻面、不倾斜商品" in system and "不超过 30 度" not in system
    assert "转动或翻面展示" not in scripts.TAGS
    assert "至少写进两三件，可以有点乱" in system  # 场景保留杂物
    assert "包装正面始终正对镜头" in system  # 满版文字包装
    assert "不要每条都写成「今天分享…」开头" in system  # 话术多样
    script = scripts._assemble(
        make_script(1),
        160,
        target=30,
        category="宠物",
        dense=True,
        pick=scripts.pick_scene(builtin(), "宠物", []),
    )
    near, close, middle = (scripts.frame_prompt(script, i) for i in range(3))
    assert "东西不必摆整齐" in near and "周围有：显示器或笔记本电脑、键盘" in near
    assert "周围有：" not in close  # 特写只露一点虚化的环境
    assert "周围有：沙发靠垫" in middle  # 使用场景用它自己那个场景的物品
    assert "正面正对镜头，占画面高度的一半左右" in middle  # 满版文字的中景
    for line, (start, end) in zip(
        script["lines"], [(0, 3.7), (3.82, 7.52)] * 4, strict=True
    ):
        line.update(start=start, end=end)
    for spec in script["shots"]:
        spec["need"] = 7.76
    first = scripts.beat_prompt(script, 0, 8)
    assert (
        "第 0 秒手就已经在动" in first and "0–4 秒：" in first and "4–8 秒：" in first
    )
    assert "不转动、不倾斜、不翻面" in first and "每一个字保持原样" in first
    assert "画面不要静止" in first
    last = scripts.beat_prompt({**script, "dense_text": False}, 3, 8)
    assert "第 0 秒手就已经在动" not in last and "结束时手停在原来的位置" in last
    assert "不转动、不倾斜、不翻面" in last and "每一个字保持原样" not in last
    # 修复轮：不转动的硬规则每一镜都带，放在动作之前（靠前），结尾再说一次
    assert "换个角度" in system and "侧过来" in system and "转一圈" in system
    assert "不要去指它、不要去展示它" in system  # 讲到图上看不见的部位时不转过去
    for index in range(4):
        prompt = scripts.beat_prompt(script, index, 8)
        assert prompt.count("不转动") == 2 and "正面始终朝镜头" in prompt
        assert prompt.index(scripts.FACING) < prompt.index("按时间依次做这些动作")
        assert prompt.index(scripts.FACING) < len(prompt) // 2
        assert "不露出侧面和背面" in prompt[prompt.index("按时间依次做这些动作") :]


@pytest.mark.parametrize(
    "action",
    [
        "把耳机转一圈给镜头看",
        "换个角度展示充电口",
        "把杯子侧过来看杯底",
        "换一面给镜头看",
        "露出背面的接口",
        "把瓶子倒过来",
        "把包立起来",
        "手机壳侧面朝镜头",
        "把盒子放倒",
    ],
)
def test_actions_that_would_turn_the_product_are_rejected(action):
    _chars, problems = scripts.script_problems(_with_action(action), 30)
    assert any("转动、翻面或倾斜" in problem for problem in problems), action


@pytest.mark.parametrize(
    "action",
    [
        "双手从一侧伸入，扶住桌上耳机两侧",
        "右手沿头梁边缘缓慢抚过",
        "手指轻点翻盖上的方扣",
        "左手托稳，右手指点正面的按键",
        "手从画面右侧伸进来，平移到画面中央",
    ],
)
def test_actions_that_keep_the_facing_are_allowed(action):
    _chars, problems = scripts.script_problems(_with_action(action), 30)
    assert not any("转动" in problem for problem in problems), action


# ---- 打磨轮：切到使用场景时商品走样（出在出视频这一步：商品小、被拿起、换握法）


@pytest.mark.parametrize(
    "action",
    [
        "右手握住提手竖直提起少许",
        "把杯子拿起来再放回原处",
        "双手把耳机从桌上举起",
        "把包往右挪一点",
    ],
)
def test_use_scene_shot_may_not_lift_or_move_the_product(action):
    script = make_script()
    script["shots"][2]["lines"][0]["action"] = action
    _chars, problems = scripts.script_problems(script, 30)
    assert any("使用场景镜头" in p and "拿起" in p for p in problems), problems
    # 同样的动作写在手持的镜头里不归这一条管
    other = make_script()
    other["shots"][0]["lines"][1]["action"] = action
    _chars, elsewhere = scripts.script_problems(other, 30)
    assert not any("使用场景镜头" in p for p in elsewhere), elsewhere


@pytest.mark.parametrize(
    "action", ["右手伸进来轻轻搭在提手上", "手指点一下杯身正面", "左手扶住包的一侧"]
)
def test_use_scene_shot_may_touch_point_and_steady(action):
    script = make_script()
    script["shots"][2]["lines"][0]["action"] = action
    assert scripts.script_problems(script, 30)[1] == []


def test_prompts_keep_the_product_the_same_when_the_scene_changes():
    system = scripts.system_prompt(30)
    assert "整个镜头都不离开原位" in system and "换手、松开重新抓" in system
    assert "同一只手、同一种握法" in system
    script = scripts._assemble(
        make_script(1),
        160,
        target=30,
        category="厨具餐具",
        dense=False,
        pick=scripts.pick_scene(builtin(), "厨具餐具", []),
    )
    # 首帧：使用场景的中景里商品占一半高（原来三分之一，出视频时会被重画），光线不染色
    middle = scripts.frame_prompt(script, 2)
    assert "占画面高度的一半左右" in middle and "三分之一" not in middle
    for index in range(4):
        frame = scripts.frame_prompt(script, index)
        assert scripts.EVEN_LIGHT in frame and scripts.KEEP in frame
    for line, (start, end) in zip(
        script["lines"], [(0, 3.7), (3.82, 7.52)] * 4, strict=True
    ):
        line.update(start=start, end=end)
    for spec in script["shots"]:
        spec["need"] = 7.76
    for index in range(4):
        prompt = scripts.beat_prompt(script, index, 8)
        assert scripts.SAME in prompt
        assert prompt.index(scripts.SAME) < prompt.index("按时间依次做这些动作")
        # 使用场景镜头：商品放着不动；手拿着的镜头：不换握法
        assert (scripts.STAY in prompt) is (index == 2)
        assert (scripts.HOLD in prompt) is (index != 2)


# ---- 打磨轮：规则禁止的开头（打招呼、痛点提问）


def _opening(text: str) -> list[str]:
    script = make_script()
    script["shots"][0]["lines"][0]["text"] = text
    return scripts.opening_problems(script)


@pytest.mark.parametrize(
    "text",
    [
        "手机壳拿着总打滑，到底该怎么挑啊？",  # 修复轮真实出现过的那一句
        "你是不是也觉得保温杯越用越不保温",
        "有没有人和我一样，耳机戴久了耳朵疼？",
        "保温杯老是漏水怎么办",
        "身体乳涂完黏糊糊的，烦不烦？",
        "还在为选不到合适的包发愁吗",
    ],
)
def test_pain_point_question_openings_are_rejected(text):
    problems = _opening(text)
    assert problems and "痛点提问" in problems[0], text
    script = make_script()
    script["shots"][0]["lines"][0]["text"] = text
    assert any("痛点提问" in p for p in scripts.script_problems(script, 30)[1])


@pytest.mark.parametrize("text", ["大家好，今天说说这个保温杯", "姐妹们这个包我要夸"])
def test_greeting_openings_are_rejected(text):
    problems = _opening(text)
    assert problems and "打招呼" in problems[0], text


@pytest.mark.parametrize(
    "text",
    [
        "奶白色头戴式蓝牙耳机，选它是图什么？",  # 具体的问题：规则允许的开头
        "我手里这个是MORI家的五百毫升保温杯。",
        "没想到这只手提包，还能腾出我的手。",
        "之前的杯子总漏水，换了这个保温杯就没再漏过。",  # 讲自己的小麻烦，不是提问
        "OLAY超白瓶身体乳，用下来省事这一点我挺满意。",
        "总的来说这个保温杯我挺满意",
    ],
)
def test_allowed_openings_pass(text):
    assert _opening(text) == [], text


def test_a_pain_point_opening_is_sent_back_for_a_rewrite(talk):
    client, root, _app, writer = talk
    bad = make_script(7)
    bad["shots"][0]["lines"][0]["text"] = "杯子总是漏水怎么办" + filler(7, 0, 11)
    writer.queue.append(bad)
    project = create(client, root).json()
    body = client.get(root + f"/projects/{project['id']}").json()
    assert body["plan_status"] == "planned"
    assert not body["script"]["lines"][0]["text"].startswith("杯子总是漏水")
    assert any("痛点提问" in text for text in writer.scripts_written)


# ------------------------------------------------------------------ 接口


def test_catalog_lists_the_features_and_voices(talk):
    client, root, *_ = talk
    body = client.get(root + "/catalog").json()
    by_id = {item["id"]: item for item in body["features"]}
    assert by_id["handheld"] == {
        "id": "handheld",
        "title": "手持讲解",
        "summary": by_id["handheld"]["summary"],
        "seconds": [30],
        "about_seconds": False,
        "default_seconds": 30,
        "max_images": 5,
        "enabled": True,
        # 手持讲解合进了桌拍带货：旧项目照常打开，左栏不显示
        "legacy": True,
    }
    assert [item["id"] for item in body["features"] if item["enabled"]] == [
        "desk",
        "koubo",
        "wear",
        "handheld",
    ]
    assert [item["id"] for item in body["features"] if not item["legacy"]] == [
        "desk",
        "koubo",
        "wear",
    ]
    assert 3 <= len(body["voices"]) <= 4
    for voice in body["voices"]:
        assert set(voice) == {"id", "name", "gender", "preview_url"}
        assert voice["id"] in flow.VOICE_IDS and voice["name"]


def test_create_writes_a_script_without_charging(talk):
    client, root, app, writer = talk
    response = create(client, root, price="59 元")
    assert response.status_code == 200, response.text
    project = client.get(root + f"/projects/{response.json()['id']}").json()
    assert project["mode"] == "talk" and project["feature"] == "handheld"
    assert (
        project["plan_status"] == "planned" and project["scenario_title"] == "手持讲解"
    )
    assert project["product"] == {
        "name": "MORI 保温杯",
        "info": "316 不锈钢内胆\n杯盖带提手",
        "price": "59 元",
        "category": "厨具餐具",
        "dense_text": False,
    }
    script = project["script"]
    assert set(script) == {
        "category",
        "dense_text",
        "target_seconds",
        "final_seconds",
        "chars",
        "chars_min",
        "chars_max",
        "scene",
        "use_scene",
        "light",
        "hand",
        "product_word",
        "voice",
        "subtitles",
        "silent",
        "warnings",
        "shot_notes",
        "mode",
        "speak_only",
        "title",
        "title_bar",
        "rewrites_left",
        "lines",
    }  # 组合、范例、相似度不返回
    # 桌拍带货的几项：手持讲解是空的
    assert (script["mode"], script["speak_only"], script["title"]) == ("", [], [])
    assert script["title_bar"] is False
    assert (script["chars"], script["chars_min"], script["chars_max"]) == (
        160,
        156,
        171,
    )
    assert script["scene"] == {
        "key": "desk_plain",
        "name": "普通书桌或办公桌",
        "text": "白色书桌上放着键盘和水杯",
        "can_change": True,
    }
    assert script["voice"] == flow.VOICE_IDS[0] and script["subtitles"] is True
    assert script["warnings"] == [] and len(script["lines"]) == 8
    assert script["lines"][2] == {
        "index": 2,
        "shot": 1,
        "text": filler(1, 2, 20),
        "action": "手扶住杯身平移一点",
        "tag": "亮相",
        "start": None,
        "end": None,
        # 共用的逐句字段：手持讲解的稿子没有
        "point": None,
        "shows": "",
        "op": "",
    }
    assert project["produce"] == {
        "stage": "idle",
        "error": None,
        "failed_stage": None,
        "started_at": None,
        "queued": False,
        "typical_seconds": 600,
        "slow_seconds": project["produce"]["slow_seconds"],
        "usage": None,
    }
    shots = project["shots"]
    assert [(s["scale"], s["kind"], s["lines"]) for s in shots] == [
        ("近景", "手持展示", [0, 1]),
        ("特写", "细节特写", [2, 3]),
        ("中景", "使用场景", [4, 5]),
        ("近景", "手持展示", [6, 7]),
    ]
    assert {s["video_model"] for s in shots} == {"muse-video"}
    assert all(s["image_status"] == "idle" and s["image_prompt"] for s in shots)
    # 一次看图认品类 + 一次写稿；价格进了提示词；没有任何预扣
    assert len(writer.calls) == 2 and "价格：59 元" in writer.scripts_written[0]
    assert "主场景（普通书桌或办公桌）" in writer.scripts_written[0]
    with app.state.session_factory() as session:
        account = session.get(WorkspaceCreditAccountRecord, root.split("/")[-1])
        assert (account.balance_credits, account.reserved_credits) == (100_000, 0)
    listing = client.get(root + "/projects").json()
    assert listing[0]["mode"] == "talk" and listing[0]["scenario_title"] == "手持讲解"


def test_create_validates_the_form(talk):
    client, root, *_ = talk
    assert create(client, root, name="  ").status_code == 422
    assert create(client, root, points=" ").status_code == 422
    assert (
        create(client, root, seconds=45).json()["error"]["code"] == "ECOM_TALK_SECONDS"
    )
    assert create(client, root, feature="demo").status_code == 422
    assert create(client, root, voice="nope").status_code == 422
    six = [("images", (f"{i}.png", _png(), "image/png")) for i in range(6)]
    many = client.post(
        root + "/talk/projects", data={"name": "杯", "points": "轻"}, files=six
    )
    assert many.status_code == 422


def test_failed_first_script_can_be_written_again(talk):
    client, root, _app, writer = talk
    writer.queue = [{"shots": []}] * 9
    project = create(client, root).json()
    failed = client.get(root + f"/projects/{project['id']}").json()
    assert failed["plan_status"] == "failed" and "不合规格" in failed["plan_error"]
    assert failed["script"] is None and failed["shots"] == []
    again = client.post(
        root + f"/projects/{project['id']}/script", json={"change": "rewrite"}
    )
    assert again.status_code == 200, again.text
    assert again.json()["plan_status"] == "planned" and again.json()["script"]
    # 品类上次没认出来（写稿前就失败不算）：这次只多一次写稿
    assert len(writer.scripts_written) == 10


def test_edit_a_line_recounts_and_only_warns(talk):
    client, root, *_ = talk
    project = create(client, root).json()
    url = root + f"/projects/{project['id']}/script/lines/2"
    long_text = "这一句我故意写得特别特别长，" + filler(3, 3, 20)
    edited = client.patch(url, json={"text": long_text})
    assert edited.status_code == 200, edited.text
    script = edited.json()["script"]
    assert script["lines"][2]["text"] == long_text
    assert script["lines"][2]["action"] == "手扶住杯身平移一点"  # 动作不变
    assert script["chars"] == 160 - 20 + 33
    assert script["warnings"] == [
        "第 3 句有 33 个字，建议不超过 24 个字",
        "第 2 个镜头的口播有 53 个字，建议不超过 46 个字，太长这一镜放不下",
    ]  # 全稿 173 字：比上限多 2 个字以内不提醒
    longer = client.patch(
        url.replace("/lines/2", "/lines/0"),
        json={"text": "杯子" + filler(4, 4, 30)},
    ).json()["script"]
    assert longer["chars"] == 185
    assert "全稿 185 个字，建议 156–171 个字（约 30 秒）" in longer["warnings"]
    assert client.patch(url, json={"text": "，。"}).status_code == 422
    missing = root + f"/projects/{project['id']}/script/lines/8"
    assert client.patch(missing, json={"text": "没有这一句"}).status_code == 404
    assert client.patch(url, json={"text": "字" * 61}).status_code == 422


def test_rewrite_and_change_scene(talk):
    client, root, _app, writer = talk
    project = create(client, root).json()
    url = root + f"/projects/{project['id']}/script"
    before = client.get(root + f"/projects/{project['id']}").json()
    rewritten = client.post(url, json={"change": "rewrite"}).json()
    assert rewritten["plan_status"] == "planned"
    assert (
        rewritten["script"]["lines"][0]["text"] != before["script"]["lines"][0]["text"]
    )
    assert rewritten["script"]["scene"]["key"] == "desk_plain"  # 场景不变
    assert {s["id"] for s in rewritten["shots"]}.isdisjoint(
        {s["id"] for s in before["shots"]}
    )
    changed = client.post(url, json={"change": "scene"}).json()
    assert changed["script"]["scene"]["key"] == "living"
    assert "主场景（客厅等居家空间）" in writer.scripts_written[-1]
    # 认品类只在第一次做
    assert (
        sum(1 for system, _ in writer.calls if system == scripts.IDENTIFY_SYSTEM) == 1
    )


def test_failed_rewrite_keeps_the_previous_script(talk):
    client, root, _app, writer = talk
    project = create(client, root).json()
    before = client.get(root + f"/projects/{project['id']}").json()
    writer.queue = [
        provider.EcomVideoError("ECOM_VIDEO_LLM_UNAVAILABLE", "AI 暂时不可用。")
    ]
    after = client.post(
        root + f"/projects/{project['id']}/script", json={"change": "rewrite"}
    ).json()
    assert after["plan_status"] == "planned"
    assert after["plan_error"] == "这次没有写成功，仍是上一版：AI 暂时不可用。"
    assert after["script"]["lines"] == before["script"]["lines"]
    assert [s["id"] for s in after["shots"]] == [s["id"] for s in before["shots"]]


def test_rewrites_stop_at_ten(talk):
    client, root, *_ = talk
    project = create(client, root).json()
    url = root + f"/projects/{project['id']}/script"
    for _ in range(scripts.MAX_REWRITES):
        assert client.post(url, json={"change": "rewrite"}).status_code == 200
    blocked = client.post(url, json={"change": "rewrite"})
    assert blocked.status_code == 429
    assert blocked.json()["error"]["code"] == "ECOM_TALK_REWRITE_LIMIT"
    assert "已经重写了 10 次" in blocked.json()["error"]["message"]
    last = client.get(root + f"/projects/{project['id']}").json()
    assert last["script"]["rewrites_left"] == 0


def test_recent_scripts_of_the_workspace_shape_the_next_one(talk):
    client, root, _app, writer = talk
    first = create(client, root).json()
    first = client.get(root + f"/projects/{first['id']}").json()
    second = create(client, root, name="另一只杯子").json()
    second = client.get(root + f"/projects/{second['id']}").json()
    # 同品类第二条：场景轮换，提示词里带上一条的第一句
    assert second["script"]["scene"]["key"] != first["script"]["scene"]["key"]
    assert first["script"]["lines"][0]["text"] in writer.scripts_written[-1]


def test_old_project_endpoints_refuse_talk_projects(talk):
    client, root, *_ = talk
    project = create(client, root).json()
    project = client.get(root + f"/projects/{project['id']}").json()
    base = root + f"/projects/{project['id']}"
    shot = base + f"/shots/{project['shots'][0]['id']}"
    calls = [
        client.post(base + "/plan", json={}),
        client.post(base + "/shots"),
        client.delete(shot),
        client.patch(shot, json={"video_prompt": "改"}),
        client.post(shot + "/template", json={"template_id": "t1"}),
        client.post(base + "/images"),
        client.post(base + "/videos"),
        client.patch(base, json={"video_model": "muse-video"}),
    ]
    for response in calls:
        assert response.status_code == 422, response.text
        assert response.json()["error"] == {
            "code": "ECOM_TALK_UNSUPPORTED",
            "message": "手持讲解不支持这个操作。",
            **{
                k: v
                for k, v in response.json()["error"].items()
                if k not in {"code", "message"}
            },
        }
    # 反过来：手持讲解的接口不收别的项目
    other = client.post(
        root + "/projects",
        data={"mode": "single", "info": "杯子在晨光里", "video_model": "muse-video"},
        files=[("images", ("p.png", _png(), "image/png"))],
    ).json()
    assert client.post(root + f"/projects/{other['id']}/produce").status_code == 422
    assert client.get(root + f"/projects/{other['id']}/quote").status_code == 422


# ---------------------------------------------- 打磨二轮：手持镜头片尾走样


@pytest.mark.parametrize(
    "action",
    [
        "右手把杯子举起来给镜头看",
        "把杯子放下再拿起",
        "换手握住杯身",
        "松开重新抓住杯身",
        "把杯子摆正",
        "双手扶稳，商品正面朝镜头停在画面中央",
        "右手抬高杯子",
    ],
)
def test_a_held_shot_may_not_lift_put_down_or_regrip(action):
    """耳机第 4 镜、保温杯第 2 镜都是从这类收尾动作开始被重画的。"""
    script = make_script()
    script["shots"][0]["lines"][1]["action"] = action
    problems = scripts.script_problems(script, 30)[1]
    assert any("镜头 1 是手拿着商品的镜头" in p for p in problems), problems
    # 最后一镜同样查
    script = make_script()
    script["shots"][3]["lines"][1]["action"] = action
    assert any(
        "镜头 4 是手拿着商品的镜头" in p for p in scripts.script_problems(script, 30)[1]
    )


def test_changing_to_both_hands_in_the_middle_of_a_held_shot_is_sent_back():
    script = make_script()
    script["shots"][0]["lines"][0]["action"] = "右手握住杯身，左手指向杯盖"
    script["shots"][0]["lines"][1]["action"] = "双手扶稳杯子"
    assert any(
        "中途从单手换成了双手" in p for p in scripts.script_problems(script, 30)[1]
    )
    # 从头到尾都是双手是可以的
    script["shots"][0]["lines"][0]["action"] = "双手托住杯身"
    assert scripts.script_problems(script, 30)[1] == []


@pytest.mark.parametrize(
    "action",
    [
        "左手握住杯身不动，右手轻指提手",
        "右手指尖轻点杯盖",
        "右手指腹沿杯身慢慢滑过",
        "右手轻捏杯盖边缘",
        "握位不变，右手轻按杯身",
    ],
)
def test_small_in_place_actions_pass_in_a_held_shot(action):
    script = make_script()
    for position in (0, 1, 3):
        script["shots"][position]["lines"][1]["action"] = action
    assert scripts.script_problems(script, 30)[1] == []


def test_held_shots_keep_one_grip_to_the_last_frame_in_the_video_prompt():
    system = scripts.system_prompt(30)
    # 原来的规则让最后一句「停在画面中央」，模型会在片尾重新摆一次商品
    assert "商品正面朝镜头停在画面中央。" not in system
    assert "不要写把商品摆正、举起、挪到画面中央" in system
    assert "指（指尖指向某个部位）、轻点、沿表面慢慢滑过、轻捏或轻按" in system
    script = scripts._assemble(
        make_script(1),
        160,
        target=30,
        category="厨具餐具",
        dense=False,
        pick=scripts.pick_scene(builtin(), "厨具餐具", []),
    )
    for line, (start, end) in zip(
        script["lines"], [(0, 3.7), (3.82, 7.52)] * 4, strict=True
    ):
        line.update(start=start, end=end)
    assert "同一个握持姿势" in scripts.HOLD and "最后一两秒也一样" in scripts.HOLD
    kinds = [spec["kind"] for spec in script["shots"]]
    for index, kind in enumerate(kinds):
        prompt = scripts.beat_prompt(script, index, 8)
        if kind == "使用场景":
            assert scripts.STAY in prompt and scripts.HOLD not in prompt
            assert scripts.KEEP_ON not in prompt
            continue
        assert scripts.HOLD in prompt
        last = index == len(kinds) - 1
        assert (scripts.REST in prompt) == last
        assert (scripts.KEEP_ON in prompt) == (not last)
