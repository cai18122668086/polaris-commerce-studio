"""手持讲解的数据：从数据目录读，缺了用仓库内置小表兜底（合同 v2 第 1 节第 6 条）。"""

import json

import pytest

from app import ecom_library as library


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.delenv(library.ENV_DIR, raising=False)
    library.reset()
    yield
    library.reset()


class NoField:
    """Settings before the integrator adds ``ecom_library_dir``."""


class WithField:
    def __init__(self, directory):
        self.ecom_library_dir = directory


def _row(sample_id, category="厨具餐具", fmt="画外音讲解", **labels):
    return {
        "id": sample_id,
        "category": category,
        "group": library.group_of(category),
        "format": fmt,
        "grade": "A",
        "hot": "强",
        "like": 10,
        "duration": 30,
        "product": "测试商品",
        "camera": "固定机位",
        "labels": labels or None,
        "lines": [
            {"text": "测试句", "action": "测试动作", "tag": "亮相", "scale": "近景"}
        ],
    }


def test_without_a_directory_everything_is_built_in():
    data = library.load(NoField())
    assert set(data.sources.values()) == {"builtin"}
    assert data.patterns_version == "builtin-0"
    assert library.OTHER in data.categories and "厨具餐具" in data.categories
    # 每个品类都取得到场景
    for category in data.categories:
        entry, scenes = library.scenes_of(data, category)
        assert entry["recommended"] and all(
            item["key"] in scenes for item in entry["recommended"]
        )


def test_built_in_tables_carry_no_sample_text():
    """内置小表进仓库：不能有任何别人视频的原话、样本 id。"""
    data = library.load(NoField())
    assert data.benchmarks == ()
    for dim in library.DIMS:
        for item in data.patterns[dim]:
            assert item["examples"] == [] and item["sample_ids"] == []
    assert data.patterns["per_sample"] == {}
    text = "".join(
        path.read_text("utf-8") for path in sorted(library.BUILTIN_DIR.glob("*.json"))
    )
    assert "sample_ids" not in json.dumps(data.scene_pool)
    assert "transcript" not in text and "http" not in text


def test_directory_comes_from_the_setting_or_the_environment(tmp_path, monkeypatch):
    (tmp_path / "benchmarks.json").write_text(json.dumps([_row("a")]), "utf-8")
    assert library.library_dir(NoField()) == ""
    assert library.library_dir(WithField(tmp_path)) == str(tmp_path)
    monkeypatch.setenv(library.ENV_DIR, str(tmp_path))
    assert library.library_dir(NoField()) == str(tmp_path)
    data = library.load(NoField())
    assert [row["id"] for row in data.benchmarks] == ["a"]


def test_each_missing_or_broken_file_falls_back_on_its_own(tmp_path):
    (tmp_path / "benchmarks.json").write_text(json.dumps([_row("a")]), "utf-8")
    (tmp_path / "scene_pool.json").write_text('{"pools": {}}', "utf-8")  # 不合格
    data = library.load(WithField(tmp_path))
    assert data.sources == {
        "benchmarks.json": "dir",
        "scene_pool.json": "builtin",
        "category_defaults.json": "builtin",
        "script_patterns.json": "builtin",
    }
    assert data.patterns_version == "builtin-0"
    assert "内置" in data.scene_pool["pools"]


def test_missing_directory_is_not_an_error(tmp_path):
    data = library.load(WithField(tmp_path / "nope"))
    assert set(data.sources.values()) == {"builtin"}


def test_pattern_file_from_the_directory_sets_the_version(tmp_path):
    patterns = json.loads((library.BUILTIN_DIR / "script_patterns.json").read_text())
    patterns.update(version=2, generated_at="2026-12-02T15:40:03Z")
    (tmp_path / "script_patterns.json").write_text(json.dumps(patterns), "utf-8")
    data = library.load(WithField(tmp_path))
    assert data.patterns_version == "e5-2-2026-12-02T15:40:03Z"


def test_pick_examples_follows_the_combo_and_skips_used_samples(tmp_path):
    rows = [
        _row("price-1", opening="price", structure="price_then_worth"),
        _row("intro-1", opening="introduce", structure="show_then_points"),
        _row("intro-2", opening="introduce", structure="show_then_points"),
        _row("intro-3", category="宠物", opening="introduce", structure="other"),
        _row("unbox", fmt="开箱", opening="introduce", structure="show_then_points"),
        _row("demo", fmt="真人使用演示", opening="introduce"),
    ]
    (tmp_path / "benchmarks.json").write_text(json.dumps(rows), "utf-8")
    data = library.load(WithField(tmp_path))
    combo = {"opening": "introduce", "structure": "show_then_points"}
    first = library.pick_examples(data, "厨具餐具", "画外音讲解", combo, (), k=2)
    assert {row["id"] for row in first} == {"intro-1", "intro-2"}
    assert all(row["match"]["hit"] == ["opening", "structure"] for row in first)
    # 用过的排到最后：不够才复用
    again = library.pick_examples(
        data, "厨具餐具", "画外音讲解", combo, ["intro-1", "intro-2"], k=2
    )
    assert {row["id"] for row in again} == {"intro-3", "price-1"}
    assert not any(row["match"]["reused"] for row in again)
    # fmt=None：手持讲解的两种形式都要，别的形式不要
    both = library.pick_examples(data, "厨具餐具", None, combo, (), k=10)
    assert "unbox" in {row["id"] for row in both}
    assert "demo" not in {row["id"] for row in both}
    assert library.pick_examples(library.load(NoField()), "宠物", None, combo) == []


def test_pick_examples_without_labels_still_rotates(tmp_path):
    rows = [_row(f"s{i}") for i in range(4)]
    for index, row in enumerate(rows):
        row["like"] = 100 - index
    (tmp_path / "benchmarks.json").write_text(json.dumps(rows), "utf-8")
    data = library.load(WithField(tmp_path))
    first = library.pick_examples(data, "厨具餐具", None, {"opening": "price"}, (), k=2)
    assert [row["id"] for row in first] == ["s0", "s1"]
    second = library.pick_examples(
        data, "厨具餐具", None, {"opening": "price"}, ["s0", "s1"], k=2
    )
    assert [row["id"] for row in second] == ["s2", "s3"]
