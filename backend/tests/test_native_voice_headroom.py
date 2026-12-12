"""A source normalised to 0 dBFS gets voice headroom before the native mix."""

from app import video_editing_native_sound as sound


def _episode(gain: float = 0.0) -> dict:
    return {"source": {"path": "/x/source.mp4"}, "mix": {"voice_gain_db": gain}}


def test_loud_source_is_lowered_just_enough(monkeypatch):
    monkeypatch.setattr(sound, "source_peak_dbfs", lambda ffmpeg, path: 0.0)
    episode = _episode()
    plan = sound.voice_headroom(episode, {"voice_gain_db": 0.0, "fx": []}, "ffmpeg")
    assert episode["mix"]["voice_gain_db"] == -2.0
    assert plan["voice_gain_db"] == -2.0
    assert plan["voice_headroom"]["source_peak_dbfs"] == 0.0


def test_planned_gain_and_quiet_sources_are_kept(monkeypatch):
    monkeypatch.setattr(sound, "source_peak_dbfs", lambda ffmpeg, path: -0.5)
    episode = _episode(-6.0)
    plan = {"voice_gain_db": -6.0}
    assert sound.voice_headroom(episode, plan, "ffmpeg") is plan
    assert episode["mix"]["voice_gain_db"] == -6.0
    monkeypatch.setattr(sound, "source_peak_dbfs", lambda ffmpeg, path: None)
    episode = _episode()
    assert sound.voice_headroom(episode, plan, "ffmpeg") is plan
