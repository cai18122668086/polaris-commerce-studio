"""第三轮：数字人默认 1.1 倍语速（文字驱动配音）；显式选的语速照旧."""

from types import SimpleNamespace

import httpx

from app.video_studio_schemas import DEFAULT_SPEED, VideoDraft, VideoProjectContent
from app.video_tts import synthesize
from app.video_voice_catalog import VOICES, select_tao_voice
from app.video_work_talking import item_content
from tests.test_video_tts import KEY, speech_settings


def test_a_new_draft_speaks_at_one_point_one():
    assert DEFAULT_SPEED == 1.1
    assert VideoDraft().speed == 1.1
    assert VideoProjectContent().draft.speed == 1.1
    # Stored content without a speed (very old projects) gets the default too.
    assert (
        VideoProjectContent.model_validate({"draft": {"text": "你好"}}).draft.speed
        == 1.1
    )


def test_an_explicit_speed_is_kept_including_one():
    for speed in (1.0, 0.8, 1.2, 1.5):
        assert VideoDraft(speed=speed).speed == speed
        saved = VideoProjectContent.model_validate({"draft": {"speed": speed}})
        assert saved.model_dump(mode="json")["draft"]["speed"] == speed


def item(**extra):
    return SimpleNamespace(
        publish_title="冬天手干",
        script_text="冬天手一干就起皮。",
        avatar_id="female-020",
        voice_id=KEY,
        drive_mode="text",
        audio_file_id=None,
        **extra,
    )


def test_batch_talking_items_are_written_at_one_point_one():
    content = item_content(item())
    assert content["draft"]["speed"] == 1.1 and content["draft"]["drive"] == "text"


def test_the_voice_request_carries_the_draft_speed(tmp_path):
    settings = speech_settings()
    default = select_tao_voice(settings, VideoDraft(voiceId=KEY).model_dump())
    assert default["speed"] == 1.1
    chosen = select_tao_voice(settings, VideoDraft(voiceId=KEY, speed=1.0).model_dump())
    assert chosen["speed"] == 1.0
    seen = []

    def handler(request):
        seen.append(request.read())
        return httpx.Response(
            200, headers={"content-type": "audio/mpeg"}, content=b"ID3-audio-fixture"
        )

    synthesize(
        settings,
        {**default, "model": "speech-2.8-turbo", "voice_id": VOICES[KEY]["voice_id"]},
        "你好",
        tmp_path / "voice.mp3",
        httpx.MockTransport(handler),
    )
    assert b'"speed": 1.1' in seen[0] or b'"speed":1.1' in seen[0]
