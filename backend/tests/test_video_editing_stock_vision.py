"""素材匹配规则 v1：搜索词只用看得见的名词；候选图先看图再给用。"""

from app.config import Settings
from app.video_editing_stock_sources import Candidate
from app.video_editing_stock_vision import verify_candidates
from app.video_editing_supplement_plan import _merge_analysis, clean_query


def candidate(ref: str) -> Candidate:
    return Candidate(
        provider="pixabay",
        provider_ref=ref,
        kind="image",
        width=1080,
        height=1920,
        duration_ms=None,
        thumb_url=f"https://cdn.example/{ref}.jpg",
        download_url=f"https://cdn.example/{ref}-full.jpg",
        page_url=f"https://pixabay.example/{ref}",
        author="a",
        author_url=None,
        license="Pixabay Content License",
        license_url="https://pixabay.com/service/license-summary/",
        title="soft, fur" if ref == "cat" else "headphones, ear pad",
    )


def test_queries_keep_visible_nouns_only():
    assert clean_query("soft ear cushions close up") == "ear cushions"
    assert clean_query("cozy weekend headphones") == "weekend headphones"
    assert clean_query("soft quiet") == ""


def test_analysis_records_visual_subject_and_stock_scope():
    rows = _merge_analysis(
        ["耳罩很软，戴两小时也不夹头。", "就是我们店自己做的小熊暖暖护手霜。"],
        {
            "sentences": [
                {
                    "index": 0,
                    "type": "selling",
                    "object": "耳机耳罩",
                    "stock": True,
                    "queries": ["soft headphone ear pad", "woman wearing headphones"],
                },
                {
                    "index": 1,
                    "type": "selling",
                    "object": "小熊暖暖护手霜",
                    "stock": False,
                    "queries": ["bear hand cream"],
                },
            ]
        },
    )
    assert rows[0].object == "耳机耳罩" and rows[0].stock
    assert rows[0].queries == ["headphone ear pad", "woman wearing headphones"]
    assert rows[1].stock is False


def test_stock_candidates_are_looked_at_before_they_are_offered(tmp_path):
    settings = Settings(_env_file=None, video_editing_tasks_dir=tmp_path)
    seen_subjects = []

    def look(image: bytes, subject: str) -> dict:
        seen_subjects.append(subject)
        if image == b"cat":
            return {"match": False, "seen": "一只小猫", "reason": "没有耳罩"}
        return {"match": True, "seen": "白色头戴耳机的耳罩", "reason": "清楚"}

    kept = verify_candidates(
        settings,
        "耳机耳罩",
        [candidate("cat"), candidate("pad"), candidate("pad2")],
        limit=1,
        thumb=lambda c: b"cat" if c.provider_ref == "cat" else b"pad",
        look=look,
    )
    assert [c.provider_ref for c in kept] == ["pad"]
    assert kept[0].seen == "白色头戴耳机的耳罩"
    assert kept[0].public()["seen"] == "白色头戴耳机的耳罩"
    assert seen_subjects == ["耳机耳罩", "耳机耳罩"]
    # cached: the cat is not looked at again
    verify_candidates(
        settings,
        "耳机耳罩",
        [candidate("cat")],
        limit=1,
        thumb=lambda c: b"cat",
        look=lambda *_: (_ for _ in ()).throw(AssertionError()),
    )


def test_without_a_vision_model_candidates_pass_unverified(tmp_path):
    settings = Settings(_env_file=None, video_editing_tasks_dir=tmp_path)
    rows = [candidate("pad"), candidate("pad2")]
    assert verify_candidates(settings, "", rows, limit=1, look=None) == rows[:1]


def test_generated_images_are_looked_at_too(tmp_path):
    from app.video_editing_stock_vision import look_image

    settings = Settings(_env_file=None, video_editing_tasks_dir=tmp_path)
    ok = look_image(
        settings,
        b"img",
        "护手霜软管",
        look=lambda i, s: {"match": True, "seen": "白色护手霜软管"},
    )
    assert ok == {"match": True, "seen": "白色护手霜软管", "reason": ""}
    bad = look_image(
        settings,
        b"img",
        "护手霜软管",
        look=lambda i, s: {"match": False, "seen": "蜡烛"},
    )
    assert bad["match"] is False
    broken = look_image(settings, b"img", "护手霜软管", look=lambda i, s: 1 / 0)
    assert broken is None  # 模型看不了图：不当作对不上
    assert look_image(settings, b"img", "", look=lambda i, s: {"match": True}) is None


def test_combo_templates_use_only_merchant_or_looked_at_pictures():
    from app.video_editing_combo_templates import trusted_material

    assert trusted_material({"kind": "image"})
    assert not trusted_material({"kind": "image", "origin": "stock"})
    assert trusted_material({"kind": "image", "origin": "stock", "vision_seen": "耳罩"})
    assert not trusted_material({"kind": "image", "origin": "ai_generated"})


def test_candidates_stay_unverified_when_the_model_cannot_look(tmp_path):
    settings = Settings(_env_file=None, video_editing_tasks_dir=tmp_path)

    def look(image, subject):
        raise RuntimeError("model does not accept images")

    rows = [candidate("pad"), candidate("pad2")]
    kept = verify_candidates(
        settings, "耳机耳罩", rows, limit=2, thumb=lambda c: b"x", look=look
    )
    assert [c.provider_ref for c in kept] == ["pad", "pad2"]
    assert all(c.seen is None for c in kept)
