"""第一期手持讲解的底座部分（E1 第七轮）。

E1-A 配音：``gen_voice.speak_lines`` 和配音预扣三个函数。
E1-C 扣费和选模型：talk 项目的预扣不被兜底扫描退掉、``pick_for``、引擎里调
``ecom_talk_flow`` 的两处（那个模块不存在时引擎照常工作）。

只用模拟通道和打桩的 ``video_tts.synthesize``，没有任何真实调用。
"""

import subprocess
import sys
import time
import types
import wave
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app import ecom_video_engine as engine_module
from app import ecom_video_provider as provider
from app import gen_catalog, gen_voice, video_tts
from app import gen_project_billing as project_billing
from app.config import Settings
from app.ecom_video_engine import EcomVideoEngine
from app.ecom_video_models import EcomVideoProjectRecord, EcomVideoShotRecord
from app.ecom_video_provider import EcomVideoError
from app.errors import ApiError
from app.gen_voice import Line, speak_lines
from app.models import CreditReservationRecord, WorkspaceCreditAccountRecord
from tests.test_ecom_video_scenarios import FFMPEG, _create, ecom  # noqa: F401

VOICE = "Chinese (Mandarin)_Warm_Girl"
# 4 个镜头、10 句、共 160 个字：30 秒手持讲解的典型规格
SENTENCES = [
    (0, "这瓶身体乳我已经用到第三瓶了真的很好用"),  # 19
    (0, "一打开就是很淡的白茶香一点都不刺鼻"),  # 17
    (0, "按压的泵头一下刚好够涂一条手臂"),  # 15
    (1, "你看这个质地是很水润的乳液状"),  # 14
    (1, "推开以后几秒钟就吸收了一点也不黏"),  # 16
    (2, "我一般洗完澡趁皮肤还有点湿就涂"),  # 15
    (2, "第二天摸起来还是滑滑的不会起皮"),  # 15
    (2, "秋冬天小腿干到掉屑的姐妹一定要试"),  # 16
    (3, "这么大一瓶可以用两三个月价格也合适"),  # 17
    (3, "喜欢的话可以点下面的链接去看看哦"),  # 16
]
LINES = [Line(text, shot) for shot, text in SENTENCES]
CHARS = sum(len(text) for _shot, text in SENTENCES)
LIMITS = [9.7, 9.7, 9.7, 9.7]


def settings_for(tmp_path, *, mock: bool) -> Settings:
    return Settings(
        ecom_video_mock=mock,
        video_media_dir=tmp_path / "media",
        video_editing_ffmpeg="ffmpeg-not-needed-for-wav",
    )


def wav_seconds(path) -> float:
    with wave.open(str(path), "rb") as source:
        return source.getnframes() / source.getframerate()


def fake_voice(monkeypatch, chars_per_second: float):
    """Stub ``video_tts.synthesize``: a voice that reads this fast at speed 1.0.

    Writes a silent WAV whose length follows the speed step, like a real voice
    would. Returns the list of calls ``(speed, text)``.
    """
    calls: list[tuple[float, str]] = []

    def synthesize(settings, selection, text, target, transport=None):
        assert selection["voice_id"] == VOICE
        assert selection["model"] == settings.video_tao_tts_model
        assert selection["language_boost"] == "Chinese"
        calls.append((selection["speed"], text))
        gen_voice.write_silence(
            target, len(text) / (chars_per_second * selection["speed"])
        )
        return {"provider": "stub"}

    monkeypatch.setattr(video_tts, "synthesize", synthesize)
    return calls


def speak(settings, tmp_path, **changes):
    arguments = {
        "voice": VOICE,
        "lines": LINES,
        "directory": tmp_path / "project",
        "target_seconds": 30,
        "shot_limits": LIMITS,
    }
    return speak_lines(settings, **{**arguments, **changes})


# ------------------------------------------------------------------ E1-A 配音


def test_voice_that_fits_at_once_takes_one_round_and_lays_out_the_timeline(
    tmp_path, monkeypatch
):
    assert CHARS == 160
    calls = fake_voice(monkeypatch, 4.7)  # 1.2 档 ≈ 5.64 字每秒
    track = speak(settings_for(tmp_path, mock=False), tmp_path)
    assert len(calls) == len(LINES) and {speed for speed, _ in calls} == {1.2}
    assert track.speed == 1.2
    assert abs(track.total - 30) <= 2.2 and 5.1 <= track.rate <= 6.3
    assert track.rate == pytest.approx(CHARS / track.total, abs=0.01)
    # 时间线：句间空 0.12 秒，结尾留 0.4 秒，各镜加起来就是全片
    assert track.lines[0].start == 0
    for before, after in zip(track.lines, track.lines[1:], strict=False):
        assert after.start == pytest.approx(before.end + 0.12, abs=0.011)
    assert track.total == pytest.approx(track.lines[-1].end + 0.4, abs=0.011)
    assert sum(track.shot_seconds) == pytest.approx(track.total, abs=0.02)
    assert len(track.shot_seconds) == 4
    assert all(a <= b for a, b in zip(track.shot_seconds, LIMITS, strict=True))
    # 每句一个文件，时长就是量出来的
    directory = tmp_path / "project"
    assert sorted(p.name for p in directory.iterdir()) == sorted(
        line.file for line in track.lines
    )
    for line in track.lines:
        assert wav_seconds(directory / line.file) == pytest.approx(
            line.seconds, abs=0.002
        )
        assert line.end - line.start == pytest.approx(line.seconds, abs=0.011)


def test_slow_voice_is_fitted_within_three_rounds(tmp_path, monkeypatch):
    calls = fake_voice(monkeypatch, 3.9)  # 1.2 档只有 4.68 字每秒：太慢、超时长
    track = speak(settings_for(tmp_path, mock=False), tmp_path)
    rounds = len(calls) // len(LINES)
    assert 2 <= rounds <= 3 and len(calls) == rounds * len(LINES)
    assert track.speed > 1.2
    assert abs(track.total - 30) <= 2.2 and 5.1 <= track.rate <= 6.3
    assert all(a <= b for a, b in zip(track.shot_seconds, LIMITS, strict=True))
    # 没校进的那几轮的文件不留
    files = {p.name for p in (tmp_path / "project").iterdir()}
    assert files == {line.file for line in track.lines}
    assert all(f"-s{round(track.speed * 100)}." in name for name in files)


def test_shot_over_its_limit_is_sped_up_until_it_fits(tmp_path, monkeypatch):
    fake_voice(monkeypatch, 4.7)
    # 第 1 镜三句 51 个字，1.2 档要 9.3 秒；上限只给 9.1 秒
    track = speak(
        settings_for(tmp_path, mock=False),
        tmp_path,
        shot_limits=[9.1, 9.7, 9.7, 9.7],
    )
    assert track.speed > 1.2 and track.shot_seconds[0] <= 9.1
    assert abs(track.total - 30) <= 2.2 and 5.1 <= track.rate <= 6.3


def test_fitting_does_not_swing_between_two_speeds(tmp_path, monkeypatch):
    calls = fake_voice(monkeypatch, 4.7)
    # 第 1 镜要快到 8.6 秒以内，全片就短过了头。调回去时不能回到第 1 镜超限的
    # 那一档（否则三轮在两个档之间来回摆，钱白花）
    with pytest.raises(EcomVideoError) as caught:
        speak(
            settings_for(tmp_path, mock=False),
            tmp_path,
            shot_limits=[8.6, 9.7, 9.7, 9.7],
        )
    assert caught.value.code == "ECOM_TALK_VOICE_FIT"
    assert "配音共" in caught.value.message  # 最后卡在全片时长，不是第 1 镜
    speeds = [speed for speed, _text in calls[:: len(LINES)]]
    assert len(calls) == len(speeds) * len(LINES) and len(speeds) <= 3
    assert speeds[0] == 1.2 and all(speed > 1.25 for speed in speeds[1:])


def test_voice_that_cannot_fit_raises_the_agreed_error_and_leaves_no_files(
    tmp_path, monkeypatch
):
    calls = fake_voice(monkeypatch, 4.7)
    with pytest.raises(EcomVideoError) as caught:
        # 第 1 镜只给 6 秒：要快到每秒 8 个字以上，语速就出界了
        speak(
            settings_for(tmp_path, mock=False),
            tmp_path,
            shot_limits=[6.0, 9.7, 9.7, 9.7],
        )
    assert caught.value.code == "ECOM_TALK_VOICE_FIT"
    assert "配音没对上镜头时长" in caught.value.message
    assert len(calls) <= 3 * len(LINES)  # 最多 3 轮
    assert list((tmp_path / "project").iterdir()) == []
    # 没校进的语速档不记
    assert not (tmp_path / "media" / "ecom-video" / "voice-speed.json").exists()


def test_fitted_speed_is_remembered_per_voice_and_start_speed_wins(
    tmp_path, monkeypatch
):
    settings = settings_for(tmp_path, mock=False)
    calls = fake_voice(monkeypatch, 3.9)
    first = speak(settings, tmp_path)
    assert len(calls) > len(LINES)
    # 第二个项目：同一个音色从上次校进的档起步，一轮就过
    calls.clear()
    second = speak(settings, tmp_path, directory=tmp_path / "other")
    assert len(calls) == len(LINES) and second.speed == first.speed
    # 调用方给了起步档就用它
    calls.clear()
    speak(settings, tmp_path, directory=tmp_path / "third", start_speed=1.5)
    assert calls[0][0] == 1.5


def test_rerun_reuses_the_lines_already_spoken(tmp_path, monkeypatch):
    settings = settings_for(tmp_path, mock=False)
    calls = fake_voice(monkeypatch, 4.7)
    first = speak(settings, tmp_path)
    calls.clear()
    again = speak(settings, tmp_path)  # 比如进程重启后重跑：不再花配音的钱
    assert calls == [] and again == first
    # 改了一句：只重配这一句
    changed = [*LINES[:-1], Line("喜欢的话可以点下面的链接去看一看", 3)]
    speak(settings, tmp_path, lines=changed)
    assert [text for _speed, text in calls] == [changed[-1].text]


def test_voice_channel_failure_becomes_one_error_with_a_chinese_reason(
    tmp_path, monkeypatch
):
    def synthesize(settings, selection, text, target, transport=None):
        raise ApiError(502, "VIDEO_PROVIDER_REJECTED", "主配音渠道拒绝了本次合成。")

    monkeypatch.setattr(video_tts, "synthesize", synthesize)
    with pytest.raises(EcomVideoError) as caught:
        speak(settings_for(tmp_path, mock=False), tmp_path)
    assert caught.value.code == "ECOM_TALK_VOICE_FAILED"
    assert "配音" in caught.value.message


def test_mock_channel_writes_silent_files_without_calling_the_voice(
    tmp_path, monkeypatch
):
    def forbidden(*args, **kwargs):
        raise AssertionError("模拟通道不能调真实配音")

    monkeypatch.setattr(video_tts, "synthesize", forbidden)
    track = speak(
        settings_for(tmp_path, mock=True), tmp_path, shot_limits=[10, 10, 10, 10]
    )
    directory = tmp_path / "project"
    for line, (_shot, text) in zip(track.lines, SENTENCES, strict=True):
        assert line.file.endswith(".wav")
        # 按字数 ÷ 5.4 出等长的静音
        assert wav_seconds(directory / line.file) == pytest.approx(
            len(text) / 5.4, abs=0.002
        )
        with wave.open(str(directory / line.file), "rb") as source:
            assert set(source.readframes(source.getnframes())) == {0}
    assert track.speed == 1.2 and abs(track.total - 30) <= 2.2
    assert 5.1 <= track.rate <= 6.3
    # 模拟通道不读也不写语速档记忆
    assert not (tmp_path / "media" / "ecom-video" / "voice-speed.json").exists()


def test_mock_channel_still_checks_the_shot_limits(tmp_path):
    settings = settings_for(tmp_path, mock=True)
    # 模拟的静音按语速档缩放：第 1 镜 51 个字在 1.2 档是 9.8 秒，要调快才放得进
    track = speak(settings, tmp_path)
    assert track.speed > 1.2 and track.shot_seconds[0] <= 9.7
    assert abs(track.total - 30) <= 2.2 and 5.1 <= track.rate <= 6.3
    with pytest.raises(EcomVideoError) as caught:
        speak(settings, tmp_path, shot_limits=[6.0, 9.7, 9.7, 9.7])
    assert caught.value.code == "ECOM_TALK_VOICE_FIT"


def test_lines_must_follow_the_shots(tmp_path):
    settings = settings_for(tmp_path, mock=True)
    with pytest.raises(ValueError):
        speak(settings, tmp_path, lines=[Line("第二镜", 1), Line("第一镜", 0)])
    with pytest.raises(ValueError):
        speak(settings, tmp_path, lines=[Line("第五镜", 4)])


@pytest.mark.skipif(FFMPEG is None, reason="ffmpeg not available")
def test_mp3_length_is_measured_by_decoding_it(tmp_path):
    """真实配音是 MP3：时长要解码量出来（文件头里的只是估计值）。"""
    settings = Settings(video_editing_ffmpeg=str(FFMPEG))
    speech = tmp_path / "line.mp3"
    made = subprocess.run(
        [str(FFMPEG), "-hide_banner", "-nostdin", "-y", "-f", "lavfi"]
        + ["-i", "sine=f=440:d=1.7", "-c:a", "libmp3lame", "-b:a", "128k", str(speech)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert made.returncode == 0, made.stderr[-400:]
    assert gen_voice.media_seconds(settings, speech) == pytest.approx(1.7, abs=0.1)
    broken = tmp_path / "broken.mp3"
    broken.write_bytes(b"not audio")
    with pytest.raises(EcomVideoError) as caught:
        gen_voice.media_seconds(settings, broken)
    assert caught.value.code == "ECOM_TALK_VOICE_FAILED"


# ------------------------------------------------------------------ 配音预扣


def workspace_of(root):
    return root.split("/workspaces/")[1]


def set_balance(app, root, credits):
    with app.state.session_factory() as session:
        row = session.get(WorkspaceCreditAccountRecord, workspace_of(root))
        row.balance_credits, row.reserved_credits = credits, 0
        session.commit()


def account(app, root):
    with app.state.session_factory() as session:
        row = session.get(WorkspaceCreditAccountRecord, workspace_of(root))
        return row.balance_credits, row.reserved_credits


def holds(app, owner_type="ecom_project"):
    with app.state.session_factory() as session:
        rows = session.scalars(
            select(CreditReservationRecord)
            .where(CreditReservationRecord.owner_type == owner_type)
            .order_by(CreditReservationRecord.created_at, CreditReservationRecord.id)
        )
        return [(r.charge_action, r.status, r.settled_credits) for r in rows]


def talk_project(client, root, app, *, shots=3, credits=1000):
    """A project shaped like 手持讲解 right after 「生成」 (E3's routes come later).

    Mode ``talk``, ``produce.active`` on, every shot idle with a clip length
    already chosen. Returns ``(project_id, [shot ids])``.
    """
    set_balance(app, root, credits)
    created = _create(client, root, mode="auto", scenario="koubo", info="身体乳")
    assert created.status_code == 200, created.text
    project_id = created.json()["id"]
    with app.state.session_factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        project.mode = "talk"
        project.settings = {
            **(project.settings or {}),
            "feature": "handheld",
            "produce": {"active": True, "stage": "voice"},
        }
        rows = list(
            session.scalars(
                select(EcomVideoShotRecord)
                .where(EcomVideoShotRecord.project_id == project_id)
                .order_by(EcomVideoShotRecord.position)
            )
        )[:shots]
        for row in rows:
            row.image_status, row.video_status = "idle", "idle"
            row.video_model, row.seconds = "muse-video", 8
        session.commit()
        return project_id, [row.id for row in rows]


def set_produce(app, project_id, **produce):
    with app.state.session_factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        project.settings = {**project.settings, "produce": produce}
        session.commit()


def test_voice_price_comes_from_the_registry(monkeypatch):
    spec = gen_catalog.MODEL_IDS["voice-basic"]
    assert project_billing.voice_price(160) == spec.credits.base
    # 登记表改了单价，预扣跟着变（代码里没有写死的数）
    priced = types.SimpleNamespace(
        credits=gen_catalog.Credits(base=3, per_second=2), kind="audio"
    )
    monkeypatch.setitem(gen_catalog.MODEL_IDS, "voice-basic", priced)
    assert project_billing.voice_price(160) == 3 + 2 * 30  # 160 字 ≈ 30 秒


def test_voice_hold_is_settled_when_the_voice_is_done(ecom):  # noqa: F811
    client, root, app, *_ = ecom
    project_id, _shots = talk_project(client, root, app)
    price = project_billing.voice_price(160)
    with app.state.session_factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        assert project_billing.hold_voice(session, project, 160) == price
        assert project_billing.hold_voice(session, project, 160) == 0  # 重复点击
        session.commit()
    assert account(app, root) == (1000, price)
    assert holds(app) == [("gen_audio", "active", 0)]
    with app.state.session_factory() as session:
        project_billing.settle_voice(session, project_id)
        project_billing.settle_voice(session, project_id)  # 可重复
        project_billing.release_voice(session, project_id)  # 结算后退回不生效
        session.commit()
    assert account(app, root) == (1000 - price, 0)
    assert holds(app) == [("gen_audio", "settled", price)]


def test_voice_that_cannot_fit_is_refunded(ecom, tmp_path):  # noqa: F811
    client, root, app, *_ = ecom
    project_id, _shots = talk_project(client, root, app)
    price = project_billing.voice_price(CHARS)
    with app.state.session_factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        project_billing.hold_voice(session, project, CHARS)
        session.commit()
    assert account(app, root) == (1000, price)
    # 配音阶段（E3 的 run_voice 会这么用）：校不进 → 退回
    try:
        speak(app.state.settings, tmp_path, shot_limits=[6.0, 9.7, 9.7, 9.7])
    except EcomVideoError as exc:
        assert exc.code == "ECOM_TALK_VOICE_FIT"
        with app.state.session_factory() as session:
            project_billing.release_voice(session, project_id)
            project_billing.release_voice(session, project_id)  # 可重复
            session.commit()
    else:
        raise AssertionError("这组上限不该校得进")
    assert account(app, root) == (1000, 0)
    assert holds(app) == [("gen_audio", "released", 0)]


def test_voice_hold_with_short_credits_is_402_and_holds_nothing(ecom):  # noqa: F811
    client, root, app, *_ = ecom
    project_id, _shots = talk_project(client, root, app)
    set_balance(app, root, 1)
    with app.state.session_factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        with pytest.raises(ApiError) as caught:
            project_billing.hold_voice(session, project, 160)
        session.rollback()
    assert caught.value.status_code == 402
    assert caught.value.code == "GEN_CREDITS_INSUFFICIENT"
    assert account(app, root) == (1, 0) and holds(app) == []


# ------------------------------------------------------------------ E1-C 兜底扫描


def hold_everything(app, project_id, shot_ids):
    """What 「生成」 does: voice, every first frame and every clip in one go."""
    with app.state.session_factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        rows = [session.get(EcomVideoShotRecord, shot_id) for shot_id in shot_ids]
        held = project_billing.hold_voice(session, project, 160)
        held += project_billing.hold(session, project, images=rows, videos=rows)
        session.commit()
        return held


def shot_holds(app, shot_id):
    with app.state.session_factory() as session:
        rows = session.scalars(
            select(CreditReservationRecord).where(
                CreditReservationRecord.owner_type == "ecom_shot",
                CreditReservationRecord.owner_id == shot_id,
            )
        )
        return sorted((r.charge_action, r.status) for r in rows)


def prices(app, project_id, shot_id):
    """``(一张首帧, 一段视频)`` 的积分，按登记表算。"""
    with app.state.session_factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        shot = session.get(EcomVideoShotRecord, shot_id)
        return project_billing.image_price(project), project_billing.video_price(shot)


def sweep(app):
    return project_billing.sweep(app.state.session_factory, app.state.settings)


def set_shot(app, shot_id, **values):
    with app.state.session_factory() as session:
        row = session.get(EcomVideoShotRecord, shot_id)
        for key, value in values.items():
            setattr(row, key, value)
        session.commit()


def test_sweep_keeps_the_holds_of_a_talk_project_waiting_for_voice_and_frames(
    ecom,  # noqa: F811
):
    client, root, app, *_ = ecom
    project_id, shot_ids = talk_project(client, root, app)
    image, video = prices(app, project_id, shot_ids[0])
    held = hold_everything(app, project_id, shot_ids)
    # 配音 + 3 张首帧 + 3 段 8 秒 muse-video
    assert image > 0 and video == 40
    assert held == project_billing.voice_price(160) + 3 * image + 3 * video
    assert account(app, root) == (1000, held)
    # 配音阶段：镜头的首帧和视频都还是 idle，每分钟的兜底扫描不能退
    sweep(app)
    assert account(app, root) == (1000, held)
    # 首帧阶段：第 1 镜在出图，其余还在等它
    set_shot(app, shot_ids[0], image_status="running")
    sweep(app)
    assert account(app, root) == (1000, held)
    # 第 1 镜首帧好了：这张结算，它的视频和其余镜头的预扣都还在
    set_shot(app, shot_ids[0], image_status="ready")
    sweep(app)
    assert account(app, root) == (1000 - image, held - image)
    assert shot_holds(app, shot_ids[0]) == [
        ("gen_image", "settled"),
        ("gen_video", "active"),
    ]
    for shot_id in shot_ids[1:]:
        assert shot_holds(app, shot_id) == [
            ("gen_image", "active"),
            ("gen_video", "active"),
        ]
    assert holds(app) == [("gen_audio", "active", 0)]


def test_failed_first_frame_gives_back_only_that_shot(ecom):  # noqa: F811
    client, root, app, *_ = ecom
    project_id, shot_ids = talk_project(client, root, app)
    image, video = prices(app, project_id, shot_ids[0])
    held = hold_everything(app, project_id, shot_ids)
    set_shot(app, shot_ids[1], image_status="failed")
    sweep(app)
    assert shot_holds(app, shot_ids[1]) == [
        ("gen_image", "released"),
        ("gen_video", "released"),
    ]
    assert account(app, root) == (1000, held - image - video)
    for shot_id in (shot_ids[0], shot_ids[2]):
        assert shot_holds(app, shot_id) == [
            ("gen_image", "active"),
            ("gen_video", "active"),
        ]


def test_failed_stage_gives_the_shot_holds_back(ecom):  # noqa: F811
    client, root, app, *_ = ecom
    project_id, shot_ids = talk_project(client, root, app)
    held = hold_everything(app, project_id, shot_ids)
    voice = project_billing.voice_price(160)
    sweep(app)
    assert account(app, root) == (1000, held)
    # 配音没校进：编排把 produce.active 置假并退配音（E3 的 run_voice）
    set_produce(app, project_id, active=False, stage="failed", error="配音没对上")
    with app.state.session_factory() as session:
        project_billing.release_voice(session, project_id)
        session.commit()
    assert account(app, root) == (1000, held - voice)
    # 镜头上的首帧和视频预扣：钩子（after_change）或兜底扫描都会退
    with app.state.session_factory() as session:
        project_billing.after_change(
            session, app.state.settings, project_id, shot_ids[:1]
        )
        session.commit()
    assert shot_holds(app, shot_ids[0]) == [
        ("gen_image", "released"),
        ("gen_video", "released"),
    ]
    sweep(app)
    assert account(app, root) == (1000, 0)
    assert holds(app) == [("gen_audio", "released", 0)]
    for shot_id in shot_ids:
        assert shot_holds(app, shot_id) == [
            ("gen_image", "released"),
            ("gen_video", "released"),
        ]


def test_sweep_gives_back_a_voice_hold_nobody_will_resolve(ecom):  # noqa: F811
    client, root, app, *_ = ecom
    project_id, shot_ids = talk_project(client, root, app)
    voice = project_billing.voice_price(160)

    def hold_voice():
        with app.state.session_factory() as session:
            project = session.get(EcomVideoProjectRecord, project_id)
            project_billing.hold_voice(session, project, 160)
            session.commit()

    def age_hold(minutes):
        with app.state.session_factory() as session:
            row = session.scalar(
                select(CreditReservationRecord).where(
                    CreditReservationRecord.owner_type == "ecom_project",
                    CreditReservationRecord.status == "active",
                )
            )
            row.created_at = datetime.now(UTC) - timedelta(minutes=minutes)
            session.commit()

    hold_voice()
    # 生成中：放多久都不动（由编排结算或退回）
    age_hold(600)
    sweep(app)
    assert account(app, root) == (1000, voice)
    # 不在生成中、刚扣的（比如成片后换音色重配）：不动
    set_produce(app, project_id, active=False, stage="ready")
    age_hold(1)
    sweep(app)
    assert account(app, root) == (1000, voice)
    # 不在生成中、又放了很久：没人会来结了，退回
    age_hold(20)
    sweep(app)
    assert account(app, root) == (1000, 0)
    # 项目删了：立刻退
    set_produce(app, project_id, active=True, stage="voice")
    hold_voice()
    assert account(app, root) == (1000, voice)
    assert client.delete(root + f"/projects/{project_id}").status_code in {200, 204}
    sweep(app)
    assert account(app, root) == (1000, 0)


def test_other_projects_keep_the_old_rules(ecom):  # noqa: F811
    """没有 produce 的项目：idle 镜头上的预扣照旧被兜底扫描退掉。"""
    client, root, app, *_ = ecom
    project_id, shot_ids = talk_project(client, root, app)
    with app.state.session_factory() as session:
        project = session.get(EcomVideoProjectRecord, project_id)
        project.mode = "auto"
        project.settings = {k: v for k, v in project.settings.items() if k != "produce"}
        rows = [session.get(EcomVideoShotRecord, shot_id) for shot_id in shot_ids]
        project_billing.hold(session, project, images=rows, videos=rows)
        session.commit()
    assert account(app, root)[1] > 0
    sweep(app)
    assert account(app, root) == (1000, 0)


# ------------------------------------------------------------------ E1-C 选模型


def test_pick_for_takes_the_cheapest_enabled_model_that_fits():
    try:
        gen_catalog.configure("")
        picked = gen_catalog.pick_for()
        assert picked is not None and picked.id == "muse-video"
        assert picked.caps.first_frame and {6, 8, 10} <= set(picked.seconds)
        # 只看 caps 和档位：整段直出的 Muse 15/30/60 秒没有这些档位
        assert gen_catalog.pick_for(seconds=(15,)) is None  # 默认清单里没有 15 秒档
        assert gen_catalog.pick_for(seconds=(7,)) is None
        gen_catalog.configure("muse-video,Muse-15秒")
        assert gen_catalog.pick_for(seconds=(15,)).id == "Muse-15秒"
        # 只在启用的模型里挑
        gen_catalog.configure("Muse-30秒")
        assert gen_catalog.pick_for() is None
        assert gen_catalog.pick_for(seconds=(30,)).id == "Muse-30秒"
        # 都能做时取每秒积分最低的，和配置顺序无关
        fits = [
            spec
            for spec in gen_catalog.MODELS
            if spec.kind == "video"
            and not spec.banned
            and spec.caps.first_frame
            and {6, 8, 10} <= set(spec.seconds)
        ]
        assert len(fits) >= 2
        dearest_first = sorted(
            fits, key=lambda spec: gen_catalog.quote(spec, {"seconds": 8}), reverse=True
        )
        gen_catalog.configure(",".join(spec.id for spec in dearest_first))
        picked = gen_catalog.pick_for()
        assert gen_catalog.quote(picked, {"seconds": 8}) == min(
            gen_catalog.quote(spec, {"seconds": 8}) for spec in fits
        )
        # 不要求首帧时，不带首帧能力的也算
        gen_catalog.configure(",".join(spec.id for spec in fits))
        assert gen_catalog.pick_for(first_frame=False) is not None
    finally:
        gen_catalog.configure("")


# ------------------------------------------------------------------ E1-C 引擎


TALK_FLOW = "app.ecom_talk_flow"


def running_clip(client, root, app, *, mode):
    """A project with one clip queued; returns ``(project_id, shot_id)``."""
    set_balance(app, root, 1000)
    project = _create(client, root, mode="single", info="杯子在晨光里转一圈").json()
    [shot] = project["shots"]
    assert shot["video_status"] == "running"
    with app.state.session_factory() as session:
        session.get(EcomVideoProjectRecord, project["id"]).mode = mode
        session.commit()
    return project["id"], shot["id"]


def finish_clip(app, shot_id, monkeypatch, state="done"):
    monkeypatch.setattr(
        provider, "video_result", lambda *a, **k: provider.VideoState(state)
    )
    engine = EcomVideoEngine(app.state.session_factory, app.state.settings)
    engine.step(shot_id)  # 提交
    engine.step(shot_id)  # 查询 → 下载 / 失败
    return engine


def status_of(app, shot_id):
    with app.state.session_factory() as session:
        return session.get(EcomVideoShotRecord, shot_id).video_status


def fake_flow(monkeypatch, app, *, fail=False):
    """把编排模块换成记录调用的替身。只认这条测试自己的应用发来的调用：

    替身是装在 ``sys.modules`` 里的，整个进程都看得到。别的测试留下的引擎线程
    （没走应用关闭流程的那些）每分钟也会来调一次 ``sweep``，带的是它们自己的
    数据库；那些调用不记、也不让它们报错。
    """
    calls: list[tuple] = []
    module = types.ModuleType(TALK_FLOW)
    own = app.state.session_factory

    def advance(factory, settings, project_id):
        if factory is not own:
            return
        calls.append(("advance", factory, settings, project_id))
        if fail:
            raise RuntimeError("编排坏了")

    def sweep(factory, settings):
        if factory is not own:
            return
        calls.append(("sweep", factory, settings))
        if fail:
            raise RuntimeError("编排坏了")

    module.advance = advance  # type: ignore[attr-defined]
    module.sweep = sweep  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, TALK_FLOW, module)
    return calls


def test_engine_works_while_the_talk_flow_module_does_not_exist(
    ecom,  # noqa: F811
    monkeypatch,
    caplog,
):
    client, root, app, *_ = ecom
    # E3 的编排还没合入（合入以后这条测试仍然按「不存在」来测）
    monkeypatch.setitem(sys.modules, TALK_FLOW, None)
    with pytest.raises(ModuleNotFoundError):
        __import__(TALK_FLOW)
    project_id, shot_id = running_clip(client, root, app, mode="talk")
    with caplog.at_level("ERROR"):
        engine = finish_clip(app, shot_id, monkeypatch)
        engine._talk_flow("sweep")
        engine._talk_flow("advance", project_id)
    assert status_of(app, shot_id) == "ready"
    assert account(app, root) == (975, 0)  # 照常结算
    assert not [r for r in caplog.records if "talk flow" in r.getMessage()]


def test_engine_tells_the_talk_flow_when_a_talk_clip_has_a_result(
    ecom,  # noqa: F811
    monkeypatch,
):
    client, root, app, *_ = ecom
    calls = fake_flow(monkeypatch, app)
    project_id, shot_id = running_clip(client, root, app, mode="talk")
    engine = EcomVideoEngine(app.state.session_factory, app.state.settings)
    monkeypatch.setattr(
        provider, "video_result", lambda *a, **k: provider.VideoState("done")
    )
    engine.step(shot_id)  # 只是提交：还没有结果，不叫编排
    assert calls == []
    engine.step(shot_id)
    assert status_of(app, shot_id) == "ready"
    assert calls == [
        ("advance", app.state.session_factory, app.state.settings, project_id)
    ]
    # 失败的镜头也要告诉编排（它要记下失败、停住）
    calls.clear()
    _other, failed = running_clip(client, root, app, mode="talk")
    finish_clip(app, failed, monkeypatch, state="failed")
    assert status_of(app, failed) == "failed"
    assert [call[0] for call in calls] == ["advance"]


def test_engine_does_not_call_the_talk_flow_for_other_projects(
    ecom,  # noqa: F811
    monkeypatch,
):
    client, root, app, *_ = ecom
    calls = fake_flow(monkeypatch, app)
    _project, shot_id = running_clip(client, root, app, mode="single")
    finish_clip(app, shot_id, monkeypatch)
    assert status_of(app, shot_id) == "ready" and calls == []


def test_engine_swallows_whatever_the_talk_flow_raises(
    ecom,  # noqa: F811
    monkeypatch,
    caplog,
):
    client, root, app, *_ = ecom
    calls = fake_flow(monkeypatch, app, fail=True)
    _project, shot_id = running_clip(client, root, app, mode="talk")
    with caplog.at_level("ERROR"):
        engine = finish_clip(app, shot_id, monkeypatch)
        engine._talk_flow("sweep")
    assert status_of(app, shot_id) == "ready"
    assert account(app, root) == (975, 0)
    assert [call[0] for call in calls] == ["advance", "sweep"]
    # 出片后的抽帧核对（clip_problem）、advance、sweep 各报一次，片段照样 ready
    assert len([r for r in caplog.records if "talk flow" in r.getMessage()]) == 3
    # 模块在、但缺函数或导入时就报错：一样吞掉
    monkeypatch.setitem(sys.modules, TALK_FLOW, types.ModuleType(TALK_FLOW))
    engine._talk_flow("sweep")


def test_engine_loop_runs_the_talk_sweep_with_the_billing_sweep(
    ecom,  # noqa: F811
    monkeypatch,
):
    _client, _root, app, *_ = ecom
    calls = fake_flow(monkeypatch, app)
    monkeypatch.setattr(engine_module, "TICK_SECONDS", 0.01)
    monkeypatch.setattr(engine_module, "SWEEP_EVERY", 1)
    engine = EcomVideoEngine(app.state.session_factory, app.state.settings)
    engine.start()
    try:
        deadline = time.time() + 5
        while not calls and time.time() < deadline:
            time.sleep(0.02)
    finally:
        engine.stop()
    assert calls and calls[0] == (
        "sweep",
        app.state.session_factory,
        app.state.settings,
    )


def test_stray_engine_threads_of_other_apps_do_not_reach_the_stub(
    ecom,  # noqa: F811
    monkeypatch,
    caplog,
):
    # 全量跑时偶发失败的原因：别的应用留下的引擎线程调到了这里打的桩
    _client, _root, app, *_ = ecom
    calls = fake_flow(monkeypatch, app, fail=True)
    stray = EcomVideoEngine(object(), app.state.settings)  # type: ignore[arg-type]
    with caplog.at_level("ERROR"):
        stray._talk_flow("sweep")
        stray._talk_flow("advance", "someone-elses-project")
    assert calls == []
    assert not [r for r in caplog.records if "talk flow" in r.getMessage()]


def test_closing_the_app_stops_its_clip_engine(tmp_path):
    # 应用关闭时调度线程要停，不然每个应用在进程里留一个每 3 秒醒一次的线程
    from fastapi.testclient import TestClient

    from app.ecom_video_engine import get_engine
    from app.main import create_app
    from tests.test_auth_external import (
        FakeExternalAuthBackend,
        external_settings,
        verified_identity,
    )

    settings = external_settings(tmp_path).model_copy(
        update={
            "ecom_video_enabled": True,
            "ecom_video_mock": True,
            "video_media_dir": tmp_path / "media",
        }
    )
    auth = FakeExternalAuthBackend(identity=verified_identity(email="a@example.com"))
    app = create_app(settings, auth)
    with TestClient(app):
        engine = get_engine(app)
        assert engine._thread is not None and engine._thread.is_alive()
    assert engine._stop.is_set()
    engine._thread.join(timeout=5)
    assert not engine._thread.is_alive()


# ------------------------------------------ 打磨二轮：同时配、换音色小幅变速


def test_lines_are_spoken_side_by_side_and_a_refused_one_is_spoken_again(
    tmp_path, monkeypatch
):
    fake_voice(monkeypatch, 4.7)
    stub = video_tts.synthesize
    refused: list[str] = []

    def flaky(settings, selection, text, target, transport=None):
        if text == SENTENCES[3][1] and not refused:
            refused.append(text)  # 同时配时通道嫌多拒了一句
            raise ApiError(429, "VIDEO_TTS_BUSY", "配音线路忙")
        return stub(settings, selection, text, target, transport)

    monkeypatch.setattr(video_tts, "synthesize", flaky)
    assert gen_voice.PARALLEL > 1
    track = speak(settings_for(tmp_path, mock=False), tmp_path)
    assert refused and len(track.lines) == len(LINES)
    # 时间线仍按句子顺序排
    assert [line.start for line in track.lines] == sorted(
        line.start for line in track.lines
    )
    assert track.tempo == 1.0 and track.tempo_lines == 0


def test_a_line_refused_twice_fails_the_voice_and_leaves_no_files(
    tmp_path, monkeypatch
):
    fake_voice(monkeypatch, 4.7)
    stub = video_tts.synthesize

    def broken(settings, selection, text, target, transport=None):
        if text == SENTENCES[3][1]:
            raise ApiError(502, "VIDEO_TTS_FAILED", "配音失败")
        return stub(settings, selection, text, target, transport)

    monkeypatch.setattr(video_tts, "synthesize", broken)
    with pytest.raises(EcomVideoError) as caught:
        speak(settings_for(tmp_path, mock=False), tmp_path)
    assert caught.value.code == "ECOM_TALK_VOICE_FAILED"
    assert list((tmp_path / "project").iterdir()) == []


def test_revoice_may_speed_a_shot_up_a_little_to_fit_its_clip(tmp_path):
    """换音色：第 1 镜的新配音比片段长一点（9.8 秒对 9.7 秒），小幅加快就放得进。"""
    settings = settings_for(tmp_path, mock=True)
    # 不允许变速时只能换语速档整条重配
    plain = speak(settings, tmp_path, start_speed=1.2, shot_limits=[9.7, 99, 99, 99])
    assert plain.speed > 1.2 and plain.tempo == 1.0
    for file in (tmp_path / "project").iterdir():
        file.unlink()
    track = speak(
        settings,
        tmp_path,
        start_speed=1.2,
        shot_limits=[9.7, 99, 99, 99],
        max_tempo=1.12,
    )
    assert track.speed == 1.2  # 没有换语速档重配
    assert 1.0 < track.tempo <= 1.12 and track.tempo_lines == 3
    assert track.shot_seconds[0] <= 9.7
    names = [line.file for line in track.lines]
    assert all(f"-t{round(track.tempo * 100)}" in name for name in names[:3])
    assert not any("-t" in name for name in names[3:])
    # 留下的只有成片要用的文件
    assert sorted(p.name for p in (tmp_path / "project").iterdir()) == sorted(names)
    for line in track.lines[:3]:
        assert wav_seconds(tmp_path / "project" / line.file) == pytest.approx(
            line.seconds, abs=0.01
        )


def test_revoice_that_needs_more_than_the_small_speed_up_fails_and_says_why(tmp_path):
    settings = settings_for(tmp_path, mock=True)
    with pytest.raises(EcomVideoError) as caught:
        speak(settings, tmp_path, shot_limits=[3.0, 3.0, 3.0, 3.0], max_tempo=1.12)
    assert caught.value.code == "ECOM_TALK_VOICE_FIT"
    message = caught.value.message
    assert "这个音色的配音放不进现有的镜头" in message and "1.12 倍" in message
    assert "换一个音色" in message and "把句子改短" not in message
    assert list((tmp_path / "project").iterdir()) == []


def test_tempo_factors_only_squeeze_the_speech_and_stop_at_the_cap():
    lines = [Line("一", 0), Line("二", 0), Line("三", 1)]
    seconds = [4.0, 4.0, 5.0]
    per_shot = gen_voice._shot_seconds(lines, seconds, 2)
    # 第 1 镜 8.24 秒，片段只放得下 7.9 秒：句子本身 8 秒，要压到 7.63 秒
    factors = gen_voice._tempo_factors(lines, seconds, per_shot, [7.9, 9.0], 1.12)
    assert factors == [1.05, 1.0]
    assert gen_voice._tempo_factors(lines, seconds, per_shot, [7.0, 9.0], 1.12) is None
    assert gen_voice._tempo_factors(lines, seconds, per_shot, [9.0, 9.0], 1.12) is None


@pytest.mark.skipif(FFMPEG is None, reason="ffmpeg not available")
def test_tempo_really_shortens_the_audio(tmp_path):
    settings = Settings(
        ecom_video_mock=False,
        video_media_dir=tmp_path / "media",
        video_editing_ffmpeg=FFMPEG,
    )
    source, target = tmp_path / "a.wav", tmp_path / "a-t110.wav"
    subprocess.run(
        [
            FFMPEG,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=300:duration=4",
            str(source),
        ],
        check=True,
    )
    gen_voice._tempo(settings, source, target, 1.1, False)
    assert wav_seconds(target) == pytest.approx(4 / 1.1, abs=0.05)
    assert list(tmp_path.glob("*.part*")) == []
