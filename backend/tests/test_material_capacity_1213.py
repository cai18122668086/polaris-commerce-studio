import re
from pathlib import Path

from app.bihuo_suite import material_capacity as mc
from app.bihuo_suite.registry import definition

TEMPLATES = Path(__file__).resolve().parents[1] / "app" / "bihuo_suite" / "templates"


def _plan(n, **extra):
    return {
        "captions": [{"text": "x"}],
        "materials": [
            {"asset_id": f"a{i}", "start": float(i), "end": i + 0.5, **extra}
            for i in range(n)
        ],
    }


def test_trims_to_limit_spread_and_in_order():
    out = mc.cap_materials("bihuo-10-v1", _plan(10))
    ids = [m["asset_id"] for m in out["materials"]]
    assert ids == ["a0", "a3", "a6", "a9"]
    assert out["captions"] == [{"text": "x"}]


def test_untouched_within_limit_or_other_template():
    plan = _plan(4)
    assert mc.cap_materials("bihuo-10-v1", plan) is plan
    big = _plan(9)
    assert mc.cap_materials("bihuo-23-v1", big) is big
    assert mc.cap_materials("bihuo-10-v1", {"captions": []}) == {"captions": []}


def test_disabled_rows_do_not_count_and_stay():
    plan = _plan(5)
    plan["materials"][1]["enabled"] = False
    assert mc.cap_materials("bihuo-24-v1", plan) is plan
    plan["materials"].append({"asset_id": "late", "start": 9.0, "end": 9.5})
    out = mc.cap_materials("bihuo-24-v1", plan)
    enabled = [m for m in out["materials"] if m.get("enabled") is not False]
    assert len(enabled) == 4
    assert any(m.get("enabled") is False for m in out["materials"])
    assert enabled[0]["asset_id"] == "a0" and enabled[-1]["asset_id"] == "late"


def test_limits_match_the_bundles():
    for template_id, limit in mc.LIMITS.items():
        bundle = definition(template_id)["bundle"]
        text = "".join(
            p.read_text("utf-8", "ignore") for p in (TEMPLATES / bundle).glob("*.py")
        )
        found = re.findall(r"len\((?:mats|c\['materials'\])\)(>=|>)(\d+)", text)
        assert found, template_id
        # ">4" and ">=4" (checked before adding the next) both allow four.
        assert limit == int(found[0][1]), template_id
