"""电商视频的音色来源：系统音色库 + 自己的克隆音色（和数字人口播同一套）。

归属校验、老音色 id 兼容、克隆音色解析成通道音色、克隆音色用不了时的失败原因。
"""

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app import ecom_talk_flow as flow
from app import ecom_talk_voices as voices
from app import gen_voice, video_cosyvoice, video_tts
from app.ecom_video_models import EcomVideoProjectRecord
from app.errors import ApiError
from app.video_voice_catalog import VOICES
from app.video_voice_models import VideoClonedVoiceRecord
from tests.test_ecom_talk_flow import (
    account,
    finished,
    get,
    produce,
    run_clips,
    scripted,
)
from tests.test_ecom_talk_script import create, talk  # noqa: F401
from tests.test_ecom_video_scenarios import FFMPEG

pytestmark = pytest.mark.skipif(not FFMPEG, reason="needs ffmpeg")

PROVIDER_ID = video_cosyvoice.MODEL + "-pfixture-abc"


def library_voice() -> str:
    """音色库里一个不在原来 4 个里的普通话音色。"""
    return next(
        key
        for key, voice in VOICES.items()
        if voice["language"] == voices.LANGUAGE and key not in voices.VOICE_IDS
    )


def foreign_voice() -> str:
    return next(
        key for key, voice in VOICES.items() if voice["language"] != voices.LANGUAGE
    )


def owner(app, root, client):
    """(workspace_id, user_id) of the signed-in test user."""
    project = create(client, root).json()
    with app.state.session_factory() as session:
        row = session.get(EcomVideoProjectRecord, project["id"])
        return row.workspace_id, row.owner_user_id


def add_clone(app, workspace_id, user_id, **fields) -> str:
    clone_id = "cv-voice-" + uuid4().hex
    with app.state.session_factory() as session:
        session.add(
            VideoClonedVoiceRecord(
                **{
                    "id": clone_id,
                    "workspace_id": workspace_id,
                    "owner_user_id": user_id,
                    "request_id": str(uuid4()),
                    "request_hash": uuid4().hex,
                    "name": "我的声音",
                    "prefix": "p" + uuid4().hex[:9],
                    "model": video_cosyvoice.MODEL,
                    "provider_workspace": "fixture",
                    "provider_voice_id": PROVIDER_ID,
                    "sample_path": "sample.wav",
                    "sample_sha256": uuid4().hex,
                    "consent_version": video_cosyvoice.CONSENT_VERSION,
                    "consent_at": datetime.now(UTC),
                    "status": "ready",
                    "preview_status": "not_created",
                    "details": {},
                    **fields,
                }
            )
        )
        session.commit()
    return clone_id


def spoken_with(monkeypatch) -> list[str]:
    """Record the channel voice every ``speak_lines`` call is made with."""
    seen: list[str] = []
    real = gen_voice.speak_lines

    def speak(settings, **kwargs):
        seen.append(kwargs["voice"])
        return real(settings, **kwargs)

    monkeypatch.setattr(gen_voice, "speak_lines", speak)
    return seen


# ------------------------------------------------------------------ 系统音色库


def test_any_mandarin_library_voice_can_be_chosen(talk, monkeypatch):  # noqa: F811
    client, root, app, _ = talk
    seen = spoken_with(monkeypatch)
    key = library_voice()
    project = scripted(client, root, voice=key)
    assert project["script"]["voice"] == key
    assert produce(client, root, project["id"]).status_code == 200
    run_clips(app, monkeypatch, project["id"])
    done = get(client, root, project["id"])
    assert done["produce"]["stage"] == "ready"
    assert seen == [VOICES[key]["voice_id"]]  # 解析成 MiniMax 的 voice_id


def test_the_four_original_voices_still_work_and_the_default_is_unchanged(
    talk,  # noqa: F811
):
    client, root, app, _ = talk
    assert flow.VOICE_IDS == voices.VOICE_IDS and len(voices.VOICE_IDS) == 4
    assert flow.default_voice() == "mm-voice-8e7f274efe1d9ae2babb"
    assert scripted(client, root)["script"]["voice"] == flow.default_voice()
    workspace_id, user_id = owner(app, root, client)
    with app.state.session_factory() as session:
        for key in voices.VOICE_IDS:
            assert create(client, root, voice=key).status_code == 200
            assert (
                voices.channel(app.state.settings, session, workspace_id, user_id, key)
                == VOICES[key]["voice_id"]
            )


def test_unknown_and_non_mandarin_voices_are_refused(talk):  # noqa: F811
    client, root, _app, _ = talk
    for bad in ("nope", "qy-voice-1", foreign_voice()):
        answer = create(client, root, voice=bad)
        assert answer.status_code == 422, bad
        assert answer.json()["error"]["code"] == "ECOM_TALK_VOICE_UNKNOWN"
    project = scripted(client, root)
    url = root + f"/projects/{project['id']}/talk"
    assert client.patch(url, json={"voice": foreign_voice()}).status_code == 422


# ------------------------------------------------------------------ 克隆音色


def test_my_cloned_voice_is_resolved_to_the_clone_channel(talk, monkeypatch):  # noqa: F811
    client, root, app, _ = talk
    seen = spoken_with(monkeypatch)
    clone_id = add_clone(app, *owner(app, root, client))
    project = scripted(client, root, voice=clone_id)
    assert project["script"]["voice"] == clone_id
    balance, _ = account(app, root)
    quote = client.get(root + f"/projects/{project['id']}/quote").json()
    # 不为音色类型加价：和默认音色的项目同一个报价
    plain = scripted(client, root)
    assert quote == client.get(root + f"/projects/{plain['id']}/quote").json()
    assert produce(client, root, project["id"]).status_code == 200
    run_clips(app, monkeypatch, project["id"])
    done = get(client, root, project["id"])
    assert done["produce"]["stage"] == "ready", done["produce"]
    assert seen == [gen_voice.CLONE_CHANNEL + PROVIDER_ID]
    assert account(app, root)[0] < balance


def test_someone_elses_clone_is_refused_like_a_missing_one(talk):  # noqa: F811
    client, root, app, _ = talk
    workspace_id, _user = owner(app, root, client)
    theirs = add_clone(app, workspace_id, "someone-else")
    for key in (theirs, "cv-voice-" + uuid4().hex):
        answer = create(client, root, voice=key)
        assert answer.status_code == 404, answer.text
        assert answer.json()["error"]["code"] == "ECOM_TALK_VOICE_NOT_FOUND"
        assert "没有找到这个克隆音色" in answer.json()["error"]["message"]
    project = scripted(client, root)
    url = root + f"/projects/{project['id']}/talk"
    assert client.patch(url, json={"voice": theirs}).status_code == 404
    assert get(client, root, project["id"])["script"]["voice"] == flow.default_voice()


def test_a_clone_that_is_not_ready_is_refused(talk):  # noqa: F811
    client, root, app, _ = talk
    pending = add_clone(app, *owner(app, root, client), status="processing")
    answer = create(client, root, voice=pending)
    assert answer.status_code == 409
    assert answer.json()["error"]["code"] == "ECOM_TALK_VOICE_NOT_READY"


def test_real_channel_needs_the_clone_service_and_the_same_account(talk):  # noqa: F811
    client, root, app, _ = talk
    workspace_id, user_id = owner(app, root, client)
    clone_id = add_clone(app, workspace_id, user_id)
    real = app.state.settings.model_copy(update={"ecom_video_mock": False})
    with app.state.session_factory() as session:
        with pytest.raises(ApiError) as caught:  # 声音服务没配置
            voices.check(real, session, workspace_id, user_id, clone_id)
        assert caught.value.code == "ECOM_TALK_VOICE_UNAVAILABLE"


def test_changing_to_my_clone_revoices_and_a_deleted_clone_fails_clearly(
    talk,  # noqa: F811
    monkeypatch,
):
    client, root, app, _ = talk
    done = finished(client, root, app, monkeypatch)
    seen = spoken_with(monkeypatch)
    clone_id = add_clone(app, *owner(app, root, client))
    url = root + f"/projects/{done['id']}/talk"
    body = client.patch(url, json={"voice": clone_id}).json()
    assert body["script"]["voice"] == clone_id and body["produce"]["stage"] == "ready"
    assert body["final_file"] != done["final_file"]
    assert seen == [gen_voice.CLONE_CHANNEL + PROVIDER_ID]

    # 选好之后克隆音色被删了：新项目在配音这一步失败，说清原因，积分退回
    project = scripted(client, root, voice=clone_id)
    balance = account(app, root)
    with app.state.session_factory() as session:
        session.delete(session.get(VideoClonedVoiceRecord, clone_id))
        session.commit()
    assert produce(client, root, project["id"]).status_code == 200
    failed = get(client, root, project["id"])
    assert failed["produce"]["stage"] == "failed"
    assert "没有找到这个克隆音色" in failed["produce"]["error"]
    assert account(app, root) == balance
    # 已经用它出好的成片不受影响，还能开关字幕
    off = client.patch(url, json={"subtitles": False})
    assert off.status_code == 200 and off.json()["final_status"] == "ready"


# ------------------------------------------------------------------ 合成一句


def test_a_clone_line_goes_to_the_clone_channel_not_minimax(tmp_path, monkeypatch):
    calls: list[tuple[dict, str]] = []

    class Clone:
        def __init__(self, settings):
            pass

        def synthesize(self, selection, text, target):
            calls.append((selection, text))
            target.write_bytes(b"mp3")
            return {}

    def minimax(*_args, **_kwargs):
        raise AssertionError("克隆音色不应该走 MiniMax")

    monkeypatch.setattr(gen_voice, "CosyVoice", Clone)
    monkeypatch.setattr(video_tts, "synthesize", minimax)
    target = tmp_path / "line.mp3"
    gen_voice._speak(
        object(),  # type: ignore[arg-type]
        gen_voice.CLONE_CHANNEL + PROVIDER_ID,
        1.2,
        "这个杯子我用了一个月",
        target,
        False,
    )
    assert target.is_file()
    assert calls == [
        (
            {"voice_id": PROVIDER_ID, "speed": 1.2, "language_boost": "Chinese"},
            "这个杯子我用了一个月",
        )
    ]


def test_a_clone_channel_failure_is_a_voice_failure(tmp_path, monkeypatch):
    class Broken:
        def __init__(self, settings):
            pass

        def synthesize(self, selection, text, target):
            raise ApiError(502, "VIDEO_PROVIDER_REJECTED", "声音服务未接受本次请求")

    monkeypatch.setattr(gen_voice, "CosyVoice", Broken)
    with pytest.raises(gen_voice.EcomVideoError) as caught:
        gen_voice._speak(
            object(),  # type: ignore[arg-type]
            gen_voice.CLONE_CHANNEL + PROVIDER_ID,
            1.2,
            "一句话",
            tmp_path / "line.mp3",
            False,
        )
    assert caught.value.code == "ECOM_TALK_VOICE_FAILED"
