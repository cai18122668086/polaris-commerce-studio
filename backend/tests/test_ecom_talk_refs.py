"""用户另外给的人物（模特）照、场景照：通用的那套（``ecom_talk_refs``）和穿搭上身怎么用。"""

import json
from pathlib import Path
from typing import Any

import pytest

from app import ecom_talk_features as features
from app import ecom_talk_flow as flow
from app import ecom_talk_refs as refs_kit
from app import ecom_talk_wear as wear
from app import ecom_video_provider as provider
from app.ecom_video_models import EcomVideoProjectRecord, EcomVideoShotRecord
from tests.test_ecom_talk_flow import get, produce
from tests.test_ecom_talk_script import builtin, create, talk  # noqa: F401
from tests.test_ecom_talk_wear import BODY, FEET, WearWriter, create_wear, wear_script
from tests.test_ecom_video_scenarios import _png

PERSON = {"gender": "male", "person": "三十岁左右的男生，黑色短发，偏瘦"}
SCENE = {
    "name": "咖啡店门口",
    "scene": "站在一家咖啡店的玻璃门前，门边有木质招牌和两盆绿植",
    "surface": "灰色石板地面",
    "light": "下午的自然光",
    "props": ["玻璃门", "木质招牌", "绿植"],
}
SEEN = {"person": PERSON, "scene": SCENE}


class RefWriter(WearWriter):
    """文字模型的替身：多认看参考图、判断图片两种调用。"""

    def __init__(self) -> None:
        super().__init__()
        self.looks: list[tuple[str, int]] = []
        self.roles = ["product", "person", "scene"]

    def __call__(self, _settings, system, text, images=None, *, timeout=240):
        if system == refs_kit.LOOK_SYSTEM:
            self.looks.append((text, len(images or [])))
            answer = {
                role: (SEEN[role] if f"是{name}" in text else None)
                for role, name in (("person", "人物照"), ("scene", "场景照"))
            }
            return json.dumps(answer, ensure_ascii=False)
        if system == refs_kit.CLASSIFY_SYSTEM:
            return json.dumps({"roles": self.roles[: len(images or [])]})
        return super().__call__(_settings, system, text, images, timeout=timeout)


@pytest.fixture
def seen_writer(talk, monkeypatch):  # noqa: F811
    client, root, app, _ = talk
    writer = RefWriter()
    monkeypatch.setattr(provider, "chat", writer)
    return client, root, app, writer


def create_refs(client, root, roles=("product", "person", "scene"), **form):
    files = [("images", (f"{i}.png", _png(), "image/png")) for i in range(len(roles))]
    data = {
        "feature": "wear",
        "name": "深咖色针织短袖",
        "points": "针织面料，摸起来软\n短袖圆领",
        "roles": ",".join(roles),
        **form,
    }
    return client.post(root + "/talk/projects", data=data, files=files)


# ------------------------------------------------------------------ 通用部分


def test_classify_reads_one_role_per_image_and_falls_back_to_product(monkeypatch):
    answers = iter(
        [
            json.dumps({"roles": ["scene", "PERSON", "别的"]}),
            "看不懂",
        ]
    )
    monkeypatch.setattr(provider, "chat", lambda *a, **k: next(answers))
    images = [Path("a.png"), Path("b.png"), Path("c.png"), Path("d.png")]
    assert refs_kit.classify_images(None, images) == [  # type: ignore[arg-type]
        "scene",
        "person",
        "product",
        "product",
    ]
    assert refs_kit.classify_images(None, images[:2]) == ["product", "product"]  # type: ignore[arg-type]
    assert refs_kit.classify_images(None, []) == []  # type: ignore[arg-type]


def test_classify_keeps_one_package_photo_and_turns_the_rest_into_products(
    monkeypatch,
):
    # 12-06 dev：5 张图里整箱和两包并排都被认成包装照，页面卡在「包装照只能放一张」
    images = [Path(f"{name}.png") for name in ("front", "box", "pair", "lid", "back")]
    roles = ["product", "package", "package", "product", "product"]
    answers = iter(
        [
            json.dumps({"roles": roles, "sure": [0.9, 0.6, 0.8, 0.9, 0.7]}),
            json.dumps({"roles": roles}),  # 没写 sure：留前面那张
            json.dumps({"roles": roles, "sure": ["高", None]}),  # 写坏了也一样
            json.dumps(
                {
                    "roles": ["person", "person", "scene", "package", "scene"],
                    "sure": [0.5, 0.7, 0.9, 0.6, 0.95],
                }
            ),
        ]
    )
    monkeypatch.setattr(provider, "chat", lambda *a, **k: next(answers))
    classify = refs_kit.classify_images
    assert classify(None, images) == [  # type: ignore[arg-type]
        "product",
        "product",
        "package",
        "product",
        "product",
    ]
    one = ["product", "package", "product", "product", "product"]
    assert classify(None, images) == one  # type: ignore[arg-type]
    assert classify(None, images) == one  # type: ignore[arg-type]
    assert classify(None, images) == [  # type: ignore[arg-type]
        "product",
        "person",
        "product",
        "package",
        "scene",
    ]
    assert "sure" in refs_kit.CLASSIFY_SYSTEM
    # 只有一张的不动
    assert refs_kit.keep_one(["package", "product", "person"]) == [
        "package",
        "product",
        "person",
    ]


def test_look_sees_each_photo_once_and_takes_the_gender_from_the_person(monkeypatch):
    writer = RefWriter()
    monkeypatch.setattr(provider, "chat", writer)
    refs = {"person": [Path("p.png")], "scene": [Path("s.png")]}
    found = refs_kit.look(None, {"gender": "female"}, refs)  # type: ignore[arg-type]
    assert found == {"seen": {"person": PERSON, "scene": SCENE}, "gender": "male"}
    assert len(writer.looks) == 1 and writer.looks[0][1] == 2
    # 重写：上一次看过的带回来，不再看
    again = refs_kit.look(None, {"seen": found["seen"]}, refs)  # type: ignore[arg-type]
    assert again["seen"] == found["seen"] and len(writer.looks) == 1
    # 只有场景照：只看场景，人物写 null
    only = refs_kit.look(None, {}, {"scene": [Path("s.png")]})  # type: ignore[arg-type]
    assert only == {"seen": {"scene": SCENE}}
    assert "没有人物照" in writer.looks[-1][0]


def test_look_survives_an_unreadable_answer(monkeypatch):
    monkeypatch.setattr(provider, "chat", lambda *a, **k: "没看清")
    found = refs_kit.look(
        None, {}, {"person": [Path("p.png")], "scene": [Path("s.png")]}
    )  # type: ignore[arg-type]
    assert found["seen"]["person"] == {"gender": "", "person": ""}
    assert found["seen"]["scene"]["name"] == refs_kit.UPLOAD_SCENE_NAME
    assert "gender" not in found


def test_frame_refs_put_every_role_in_and_say_which_is_which():
    goods = [Path("product-1.png"), Path("product-2.png"), Path("product-3.png")]
    refs = {"person": [Path("person-1.png")], "scene": [Path("scene-1.png")]}
    prompt, images = refs_kit.frame_refs("画面……", goods, refs, None)
    assert [p.name for p in images] == [
        "product-1.png",
        "product-2.png",
        "person-1.png",
        "scene-1.png",
    ]
    assert prompt.startswith("【参考图】参考图一共 4 张")
    assert "第 1–2 张是商品图" in prompt and "第 3 张是人物照" in prompt
    assert "第 4 张是拍摄地点的照片" in prompt and prompt.endswith("【画面】画面……")
    # 第 2 镜起：第 1 镜的首帧放最后，商品图只剩 1 张；重出时旧的说明不叠两遍
    again, images = refs_kit.frame_refs(
        prompt, goods, refs, Path("shot-1.png"), follow=wear.FOLLOW
    )
    assert [p.name for p in images] == [
        "product-1.png",
        "person-1.png",
        "scene-1.png",
        "shot-1.png",
    ]
    assert (
        again.count("【参考图】") == 1 and "第 4 张是同一条视频里的另一个镜头" in again
    )
    assert "不照搬照片里的衣服" in again
    # 只有场景照
    _, images = refs_kit.frame_refs("x", goods, {"scene": refs["scene"]}, None)
    assert [p.name for p in images] == [
        "product-1.png",
        "product-2.png",
        "product-3.png",
        "scene-1.png",
    ]


def test_refs_of_reads_the_neutral_file_keys(tmp_path):
    files = {"product_images": ["product-1.png"], "person_images": ["person-1.png"]}
    assert refs_kit.refs_of(files, tmp_path) == {"person": [tmp_path / "person-1.png"]}
    assert refs_kit.refs_of({"product_images": ["a.png"]}, tmp_path) == {}
    assert features.refs_of is refs_kit.refs_of


# ------------------------------------------------------------------ 穿搭上身的提示词


def written(seen: dict[str, Any], found: dict[str, Any] = BODY) -> dict[str, Any]:
    from app import ecom_talk_script as scripts

    raw = wear_script()
    wear.normalize(raw, found)
    pick = wear.pick_scene(builtin(), "女装", [], 0, {**found, "seen": seen})
    script = scripts._assemble(
        raw, 160, target=30, category="女装", dense=False, pick=pick
    )
    script.update(wear.extras(raw, {**found, "seen": seen}))
    for number, line in enumerate(script["lines"]):  # 配音排好的时间
        line["start"], line["end"] = number * 3.5, number * 3.5 + 3.2
    return script


def test_an_uploaded_scene_is_the_only_scene_and_cannot_be_changed():
    pick = wear.pick_scene(builtin(), "女装", [], 3, {**BODY, "seen": SEEN})
    assert pick["key"] == refs_kit.UPLOAD_SCENE and pick["choices"] == 1
    assert pick["name"] == "咖啡店门口" and pick["props"] == SCENE["props"]
    script = written(SEEN)
    assert script["scene"]["can_change"] is False
    assert script["refs"] == {"person": True, "scene": True}
    assert wear.product_extras(script)["seen"] == SEEN
    # 鞋也一样用上传的场景
    shoes = wear.pick_scene(builtin(), "鞋靴", [], 0, {**FEET, "seen": SEEN})
    assert shoes["key"] == refs_kit.UPLOAD_SCENE


def test_writing_prompts_follow_the_uploaded_person_and_scene():
    found = {**BODY, "seen": SEEN, "gender": "male"}
    system = wear.system_prompt(30, found)
    assert "【真人模特】" in system and PERSON["person"] in system
    assert "虚构的普通" not in system
    assert "用户上传了拍摄地点的照片" in system
    silent = wear.system_prompt(30, {**found, "narration": False})
    assert "【真人模特】" in silent and "用户上传了拍摄地点的照片" in silent
    plain = wear.system_prompt(30, BODY)
    assert "【真人模特】" not in plain and "虚构的普通女性" in plain
    pick = wear.pick_scene(builtin(), "女装", [], 0, found)
    text = wear.user_text({"name": "短袖", "info": "软"}, "男装", found, pick, "", [])
    assert "用户上传的真人模特（男性）" in text and "不要换地方" in text
    assert "咖啡店门口" in text


def test_frame_and_video_prompts_keep_the_real_person_and_the_place():
    script = written(SEEN)
    first = wear.frame_prompt(script, 0)
    assert wear.REAL in first and wear.FICT not in first
    assert "地点就是场景照里的这个地方" in first and wear.NOTXT_SCENE in first
    assert "商品图里的这件" in first
    video = wear.beat_prompt(script, 0, 8)
    assert "人物就是首帧里的这个人" in video and "地点以首帧为准" in video
    # 只给了模特照：地点照旧，从场景池里选
    only = written({"person": PERSON})
    assert only["scene"]["key"] != refs_kit.UPLOAD_SCENE
    first = wear.frame_prompt(only, 0)
    assert wear.REAL in first and wear.NOTXT in first
    assert "地点以首帧为准" not in wear.beat_prompt(only, 0, 8)
    # 都没给：和原来一样
    plain = written({})
    assert "refs" not in plain and "seen" not in plain
    assert wear.FICT in wear.frame_prompt(plain, 0)
    assert "参考图里的这件" in wear.frame_prompt(plain, 0)
    assert "以首帧为准" not in wear.beat_prompt(plain, 0, 8)


# ------------------------------------------------------------------ 接口和流程


def test_image_roles_are_free_and_mock_says_product(seen_writer):
    client, root, _app, writer = seen_writer
    files = [("images", (f"{i}.png", _png(), "image/png")) for i in range(3)]
    answer = client.post(root + "/talk/image-roles", files=files)
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"roles": ["product"] * 3}  # 模拟通道
    bad = client.post(
        root + "/talk/image-roles", files=[("images", ("a.gif", b"x", "image/gif"))]
    )
    assert bad.status_code == 422


def test_image_roles_ask_the_vision_model_when_real(seen_writer, monkeypatch):
    client, root, app, writer = seen_writer
    monkeypatch.setattr(app.state.settings, "ecom_video_mock", False)
    files = [("images", (f"{i}.png", _png(), "image/png")) for i in range(3)]
    answer = client.post(root + "/talk/image-roles", files=files)
    assert answer.json() == {"roles": ["product", "person", "scene"]}


def test_a_wear_project_with_a_person_and_a_scene(seen_writer):
    client, root, app, writer = seen_writer
    made = create_refs(client, root, roles=("product", "scene", "person"))
    assert made.status_code == 200, made.text
    body = get(client, root, made.json()["id"])
    assert body["product_images"] == ["product-1.png"]
    assert body["person_images"] == ["person-1.png"]
    assert body["scene_images"] == ["scene-1.png"]
    assert len(writer.looks) == 1 and writer.looks[0][1] == 2
    script = body["script"]
    assert script["scene"]["name"] == "咖啡店门口"
    assert script["scene"]["can_change"] is False
    system = writer.written()[-1][0]
    assert "【真人模特】" in system and "用户上传了拍摄地点的照片" in system
    with app.state.session_factory() as session:
        record = session.get(EcomVideoProjectRecord, body["id"])
        assert record.product["seen"] == SEEN
        assert record.analysis["script"]["gender"] == "male"
    # 换场景：只有这一个；重写一版：不再看照片
    change = client.post(
        root + f"/projects/{body['id']}/script", json={"change": "scene"}
    )
    assert change.status_code == 422 and "上传的场景照" in change.text
    again = client.post(
        root + f"/projects/{body['id']}/script", json={"change": "rewrite"}
    )
    assert again.status_code == 200, again.text
    assert get(client, root, body["id"])["script"]["scene"]["name"] == "咖啡店门口"
    assert len(writer.looks) == 1


def test_roles_are_checked_and_only_features_with_refs_take_them(seen_writer):
    client, root, _app, writer = seen_writer
    two = create_refs(client, root, roles=("product", "person", "person"))
    assert two.status_code == 422 and "只能放一张" in two.text
    none = create_refs(client, root, roles=("person", "scene"))
    assert none.status_code == 422
    assert "商品图要 1–" in none.text
    wrong = create_refs(client, root, roles=("product", "hat"))
    assert wrong.status_code == 422
    # 手持讲解不收参考图：roles 忽略，全按商品图
    hand = create_refs(client, root, feature="handheld")
    assert hand.status_code == 200, hand.text
    body = get(client, root, hand.json()["id"])
    assert len(body["product_images"]) == 3
    assert body["person_images"] == [] and body["scene_images"] == []


def test_a_wear_project_without_refs_is_unchanged(seen_writer):
    client, root, app, writer = seen_writer
    body = get(client, root, create_wear(client, root).json()["id"])
    assert body["person_images"] == [] and body["scene_images"] == []
    assert writer.looks == []
    assert "【真人模特】" not in writer.written()[-1][0]
    with app.state.session_factory() as session:
        record = session.get(EcomVideoProjectRecord, body["id"])
        assert "seen" not in record.product
        assert "refs" not in record.analysis["script"]


def _redraw(app, monkeypatch, shot_id):
    """把一镜的首帧重出一次（真实通道的路径，生图换成替身），返回带的参考图。"""
    seen: list[list[str]] = []

    def frame(_settings, prompt, references, aspect, model, fail_fast=False):
        seen.append([path.name for path in references])
        return flow._mock_frame(None, aspect, prompt), None

    monkeypatch.setattr(provider, "storyboard_image", frame)
    monkeypatch.setattr(app.state.settings, "ecom_video_mock", False)
    with app.state.session_factory() as session:
        shot = session.get(EcomVideoShotRecord, shot_id)
        shot.image_status = "running"
        session.commit()
    flow._run_frame(app.state.session_factory, app.state.settings, shot_id)
    monkeypatch.setattr(app.state.settings, "ecom_video_mock", True)
    with app.state.session_factory() as session:
        prompt = session.get(EcomVideoShotRecord, shot_id).image_prompt
    return seen[0], prompt


def test_every_frame_carries_the_person_and_the_scene(seen_writer, monkeypatch):
    client, root, app, _ = seen_writer
    pid = create_refs(client, root).json()["id"]
    started = produce(client, root, pid)
    assert started.status_code == 200, started.text
    shots = started.json()["shots"]
    assert [s["image_status"] for s in shots] == ["ready"] * 4
    for shot in shots[1:]:
        assert shot["image_prompt"].startswith("【参考图】参考图一共 4 张")
    second, prompt = _redraw(app, monkeypatch, shots[1]["id"])
    assert second == [
        "product-1.png",
        "person-1.png",
        "scene-1.png",
        shots[0]["image_file"],
    ]
    assert prompt.count("【参考图】") == 1 and not prompt.startswith(wear.FOLLOW)
    # 重出第 1 镜：带上第 3 镜的首帧，模特和场景照仍在
    first, prompt = _redraw(app, monkeypatch, shots[0]["id"])
    assert first == [
        "product-1.png",
        "person-1.png",
        "scene-1.png",
        shots[2]["image_file"],
    ]
    assert prompt.count("【参考图】") == 1
    for shot in get(client, root, pid)["shots"]:
        assert "人物就是首帧里的这个人" in shot["video_prompt"]
