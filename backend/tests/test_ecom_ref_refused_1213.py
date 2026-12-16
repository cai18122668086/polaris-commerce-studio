"""12-13: a plan the model refuses because of its pictures is asked again with fewer."""

from pathlib import Path

import pytest

from app import ecom_ref_make as make
from app import ecom_video_provider as provider
from app.ecom_video_provider import EcomVideoError

from .test_ecom_ref import _png, _upload, ref  # noqa: F401 - fixture


def _refuse_frames(monkeypatch, limit):
    """Refuse every plan request carrying more than ``limit`` pictures."""
    real = provider.chat
    seen: list[int] = []

    def chat(settings, system, text, images=None, **kwargs):
        if system == make.MAP_SYSTEM or system.startswith("你在做「参考同款重拍」"):
            seen.append(len(images or []))
            if len(images or []) > limit:
                raise EcomVideoError("ECOM_VIDEO_LLM_REJECTED", "AI 没有接受这次请求。")
        return real(settings, system, text, images, **kwargs)

    monkeypatch.setattr(provider, "chat", chat)
    return seen


def test_ladder_stops_at_the_first_answer_and_keeps_other_errors(monkeypatch):
    asked: list[int] = []

    def chat(settings, system, text, images=None, **kwargs):
        asked.append(len(images))
        if len(images) > 1:
            raise EcomVideoError("ECOM_VIDEO_LLM_REJECTED", "no")
        return "ok"

    monkeypatch.setattr(provider, "chat", chat)
    attempts = [("a", ["x", "y"]), ("b", ["x"]), ("c", [])]
    assert make.chat_with_fewer_pictures(None, "s", attempts) == "ok"
    assert asked == [2, 1]

    def busy(settings, system, text, images=None, **kwargs):
        raise EcomVideoError("ECOM_VIDEO_LLM_UNAVAILABLE", "busy")

    monkeypatch.setattr(provider, "chat", busy)
    with pytest.raises(EcomVideoError) as caught:
        make.chat_with_fewer_pictures(None, "s", attempts)
    assert caught.value.code == "ECOM_VIDEO_LLM_UNAVAILABLE"

    monkeypatch.setattr(
        provider,
        "chat",
        lambda *a, **k: (_ for _ in ()).throw(
            EcomVideoError("ECOM_VIDEO_LLM_REJECTED", "no")
        ),
    )
    with pytest.raises(EcomVideoError) as caught:
        make.chat_with_fewer_pictures(None, "s", attempts)
    assert caught.value.code == "ECOM_VIDEO_LLM_REJECTED"


def test_replicate_plan_survives_refused_reference_frames(ref, monkeypatch):  # noqa: F811
    analysis = _upload(ref).json()
    seen = _refuse_frames(monkeypatch, limit=1)
    response = ref["client"].post(
        ref["root"] + "/replicate",
        data={
            "analysis_id": analysis["id"],
            "requirement": "推一款降噪耳机",
            "market": "cn",
            "video_model": "muse-video",
        },
        files=[("images", ("p.png", _png(), "image/png"))],
    )
    assert response.status_code == 200, response.text
    pid = response.json()["project"]["id"]
    body = ref["client"].get(ref["root"] + f"/projects/{pid}").json()
    assert body["project"]["plan_status"] == "planned"
    assert seen[0] > 1 and seen[-1] == 1


def test_remake_plan_falls_back_to_words(ref, monkeypatch):  # noqa: F811
    analysis = _upload(ref).json()
    seen = _refuse_frames(monkeypatch, limit=0)
    response = ref["client"].post(
        ref["root"] + "/remake",
        data={"analysis_id": analysis["id"], "kind": "person_product"},
        files={
            "person": ("a.png", _png((90, 90, 90)), "image/png"),
            "product": ("p.png", _png(), "image/png"),
        },
    )
    assert response.status_code == 200, response.text
    pid = response.json()["project"]["id"]
    body = ref["client"].get(ref["root"] + f"/projects/{pid}").json()
    assert body["project"]["plan_status"] == "planned"
    assert seen[0] > 0 and seen[-1] == 0


def test_an_upstream_that_fails_on_many_pictures_is_asked_with_fewer(monkeypatch):
    seen = []

    def chat(settings, system, text, images=None, **kwargs):
        seen.append(len(images or []))
        if len(images or []) > 1:
            raise provider.EcomVideoError("ECOM_VIDEO_LLM_UNAVAILABLE", "busy")
        return "{}"

    monkeypatch.setattr(provider, "chat", chat)
    pictures = [Path("a.jpg"), Path("b.jpg"), Path("c.jpg")]
    answer = make.chat_with_fewer_pictures(
        None, "s", [("full", pictures), ("less", pictures[:1]), ("none", [])]
    )
    assert answer == "{}" and seen == [3, 1]
