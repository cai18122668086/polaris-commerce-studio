"""电商视频成片文件保留与清理（POLARIS_ECOM_CLEANUP_*）。"""

import os
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app import ecom_talk_flow as flow
from app import ecom_video_cleanup as cleanup
from app.database import Base, build_database
from app.ecom_video_models import EcomVideoProjectRecord, EcomVideoShotRecord
from app.errors import ApiError
from app.gen_models import GenAssetRecord
from app.gen_project_billing import _asset_id

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)


@pytest.fixture
def db(tmp_path):
    engine, factory = build_database(f"sqlite:///{tmp_path / 'clean.db'}")
    Base.metadata.create_all(engine)
    yield factory
    engine.dispose()


def settings_of(tmp_path, **update):
    values = {
        "video_media_dir": tmp_path / "media",
        "ecom_cleanup_enabled": True,
        "ecom_cleanup_dry_run": False,
        "ecom_cleanup_keep_days": 3.0,
        "ecom_cleanup_interval_seconds": 3600,
        "ecom_cleanup_library_clips": False,
    }
    values.update(update)
    return SimpleNamespace(**values)


def put(directory, name, age_days, size=100):
    path = directory / name
    path.write_bytes(b"x" * size)
    stamp = (NOW - timedelta(days=age_days)).timestamp()
    os.utime(path, (stamp, stamp))
    return path


def project(
    db,
    settings,
    *,
    final_status="ready",
    final_file=None,
    lines=(),
    produce=None,
    updated_days=10,
    frames=(),
    clips=(),
):
    pid = str(uuid4())
    with db() as session:
        session.add(
            EcomVideoProjectRecord(
                id=pid,
                workspace_id="ws_1",
                owner_user_id="u_1",
                mode="talk",
                title="t",
                product={},
                settings={"produce": produce or {"active": False}},
                files={"product_images": ["product-1.png"]},
                analysis={"script": {"lines": [{"audio": name} for name in lines]}},
                final_status=final_status,
                final_file=final_file,
                created_at=NOW - timedelta(days=updated_days),
                updated_at=NOW - timedelta(days=updated_days),
            )
        )
        for position, (frame, clip) in enumerate(zip(frames, clips, strict=True)):
            session.add(
                EcomVideoShotRecord(
                    id=str(uuid4()),
                    project_id=pid,
                    position=position,
                    image_status="ready",
                    image_file=frame,
                    video_status="ready",
                    video_file=clip,
                )
            )
        session.commit()
    directory = settings.video_media_dir / "ecom-video" / pid
    directory.mkdir(parents=True)
    return pid, directory


def names(directory):
    return sorted(path.name for path in directory.iterdir())


FRAME_1 = "shot-aaaaaaaa-111111.png"
FRAME_2 = "shot-bbbbbbbb-222222.jpg"
CLIP_1 = "clip-aaaaaaaa-111111.mp4"
CLIP_2 = "clip-bbbbbbbb-222222.mp4"
LINE_NOW = "line-00-1234abcd-s119.mp3"
LINE_OLD = "line-00-9999eeee-s119.mp3"


def done_project(db, settings, final_age):
    pid, directory = project(
        db,
        settings,
        final_file="final-00000001.mp4",
        lines=[LINE_NOW],
        frames=[FRAME_1, FRAME_2],
        clips=[CLIP_1, CLIP_2],
    )
    for name in (
        "product-1.png",
        "usage.jsonl",
        FRAME_1,
        FRAME_2,
        CLIP_1,
        CLIP_2,
        LINE_NOW,
        LINE_OLD,
        "shot-aaaaaaaa-999999.png",
        "shot-aaaaaaaa-999999.png.unsure",
        f"{FRAME_1}.unsure",
        "grid-0123456789.jpg",
        "dub-00-abcdef12-s110.mp3",
        "shot-01-1.jpg",
        "reference.mp4",
    ):
        put(directory, name, final_age + 0.5)
    put(directory, "final-00000001.mp4", final_age)
    put(directory, "final-00000000.mp4", final_age + 0.2)  # 换音色前的旧成片
    return pid, directory


def test_done_project_keeps_final_frames_and_voice(db, tmp_path):
    settings = settings_of(tmp_path)
    pid, directory = done_project(db, settings, final_age=3.5)
    report = cleanup.run(db, settings, now=NOW)
    assert names(directory) == sorted(
        [
            "product-1.png",
            "usage.jsonl",
            FRAME_1,
            FRAME_2,
            f"{FRAME_1}.unsure",
            LINE_NOW,
            "dub-00-abcdef12-s110.mp3",
            "final-00000001.mp4",
            # 不认识的名字（对标分析抽帧、参考视频）不删
            "shot-01-1.jpg",
            "reference.mp4",
        ]
    )
    assert report.done_projects == 1 and report.files == 7
    with db() as session:
        row = session.get(EcomVideoProjectRecord, pid)
        assert row.files["cleaned"]["rule"] == "done"
        assert row.files["product_images"] == ["product-1.png"]


def test_young_done_project_only_loses_old_finals_after_a_day(db, tmp_path):
    settings = settings_of(tmp_path)
    pid, directory = done_project(db, settings, final_age=1.5)
    cleanup.run(db, settings, now=NOW)
    assert "final-00000000.mp4" not in names(directory)
    assert CLIP_1 in names(directory) and LINE_OLD in names(directory)
    with db() as session:
        assert "cleaned" not in session.get(EcomVideoProjectRecord, pid).files
    # 新成片还不到 1 天：旧成片也留着（可能还要对比）
    pid, directory = done_project(db, settings, final_age=0.5)
    cleanup.run(db, settings, now=NOW)
    assert "final-00000000.mp4" in names(directory)


def test_keep_days_is_configurable(db, tmp_path):
    settings = settings_of(tmp_path, ecom_cleanup_keep_days=5)
    _, directory = done_project(db, settings, final_age=3.5)
    cleanup.run(db, settings, now=NOW)
    assert CLIP_1 in names(directory)


def test_dry_run_lists_without_deleting(db, tmp_path):
    settings = settings_of(tmp_path)
    pid, directory = done_project(db, settings, final_age=4)
    before = names(directory)
    report = cleanup.run(db, settings, dry_run=True, now=NOW)
    assert names(directory) == before and report.files == 7
    assert report.freed == report.bytes == 700
    assert "演练" in report.summary()
    with db() as session:
        assert "cleaned" not in session.get(EcomVideoProjectRecord, pid).files


def test_failed_or_abandoned_projects_after_seven_days(db, tmp_path):
    settings = settings_of(tmp_path)
    pid, directory = project(
        db,
        settings,
        final_status="failed",
        frames=[FRAME_1, FRAME_2],
        clips=[CLIP_1, CLIP_2],
        lines=[LINE_NOW],
        updated_days=8,
    )
    for name in (
        "product-1.png",
        "usage.jsonl",
        FRAME_1,
        FRAME_2,
        CLIP_1,
        CLIP_2,
        LINE_NOW,
        "dub-00-abcdef12-s110.mp3",
        "final-00000009.mp4",
    ):
        put(directory, name, 8)
    young, young_dir = project(
        db,
        settings,
        final_status="idle",
        frames=[FRAME_1],
        clips=[CLIP_1],
        updated_days=8,
    )
    put(young_dir, CLIP_1, 8)
    put(young_dir, FRAME_1, 2)  # 两天前还在动：不到 7 天
    report = cleanup.run(db, settings, now=NOW)
    # 只留商品图、记录和封面（第 1 镜首帧）
    assert names(directory) == sorted(["product-1.png", "usage.jsonl", FRAME_1])
    assert names(young_dir) == sorted([CLIP_1, FRAME_1])
    assert report.stale_projects == 1
    with db() as session:
        assert session.get(EcomVideoProjectRecord, pid).files["cleaned"]["rule"] == (
            "stale"
        )


def test_busy_projects_are_skipped(db, tmp_path):
    settings = settings_of(tmp_path)
    pid, directory = project(
        db,
        settings,
        final_file="final-00000001.mp4",
        frames=[FRAME_1],
        clips=[CLIP_1],
        produce={"active": True},
    )
    put(directory, CLIP_1, 9)
    put(directory, "final-00000001.mp4", 9)
    report = cleanup.run(db, settings, now=NOW)
    assert CLIP_1 in names(directory) and report.skipped_busy == 1


def test_part_files_older_than_a_day(db, tmp_path):
    settings = settings_of(tmp_path)
    pid, directory = project(
        db, settings, final_status="idle", produce={"active": True}
    )
    old = put(directory, "clip-aaaaaaaa-111111.part", 2)
    put(directory, "final-4b87dd7d.part.mp4", 1.5)
    new = put(directory, "clip-bbbbbbbb-222222.part", 0.2)
    assets = settings.video_media_dir / "gen-assets" / "ws_1"
    assets.mkdir(parents=True)
    stale_asset = put(assets, "ast_x.mp4.part", 3)
    report = cleanup.run(db, settings, now=NOW)
    assert not old.exists() and not stale_asset.exists() and new.exists()
    assert names(directory) == [new.name]  # 正在生成的项目也清 1 天前的半截文件
    assert report.by_reason()["半截文件"][0] == 3


def library_copy(db, settings, pid, directory, clip):
    asset_id = _asset_id(pid, clip)
    assets = settings.video_media_dir / "gen-assets" / "ws_1"
    assets.mkdir(parents=True, exist_ok=True)
    target = assets / f"{asset_id}.mp4"
    os.link(directory / clip, target)
    with db() as session:
        session.add(
            GenAssetRecord(
                id=asset_id,
                workspace_id="ws_1",
                owner_user_id="u_1",
                kind="video",
                origin="generated",
                name="镜头",
                file=target.name,
                meta={"source": {"kind": "project", "id": pid}, "source_file": clip},
            )
        )
        session.commit()
    return asset_id, target


def test_hardlinked_library_clips(db, tmp_path):
    settings = settings_of(tmp_path)
    pid, directory = done_project(db, settings, final_age=4)
    asset_id, target = library_copy(db, settings, pid, directory, CLIP_1)
    report = cleanup.run(db, settings, dry_run=True, now=NOW)
    # 素材库里还有一份：只删项目目录那一份腾不出这 100 字节
    assert report.linked_bytes == 100 and report.freed == report.bytes - 100
    report = cleanup.run(
        db, settings_of(tmp_path, ecom_cleanup_library_clips=True), now=NOW
    )
    assert report.library_assets == 1 and report.freed == report.bytes
    assert not target.exists() and CLIP_1 not in names(directory)
    with db() as session:
        assert session.get(GenAssetRecord, asset_id) is None


def test_cleaned_projects_refuse_rework(db, tmp_path):
    settings = settings_of(tmp_path)
    pid, _ = done_project(db, settings, final_age=4)
    cleanup.run(db, settings, now=NOW)
    with db() as session:
        row = session.get(EcomVideoProjectRecord, pid)
        with pytest.raises(ApiError) as caught:
            flow.recompose(row, [])
        assert caught.value.code == "ECOM_VIDEO_FILES_EXPIRED"
        with pytest.raises(ApiError):
            cleanup.require_intact(row)


def test_scheduler_is_off_by_default_and_keeps_its_interval(db, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(cleanup, "run", lambda *a, **k: calls.append(k) or "r")
    off = cleanup.Scheduler(settings_of(tmp_path, ecom_cleanup_enabled=False))
    off.last = 0
    assert off.tick(db) is None and not calls
    on = cleanup.Scheduler(settings_of(tmp_path, ecom_cleanup_dry_run=True))
    on.last = time.monotonic() - 3601
    assert on.tick(db) == "r" and calls == [{"dry_run": True}]
    assert on.tick(db) is None and len(calls) == 1  # 一小时一次


def test_settings_default_off():
    from app.config import Settings

    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.ecom_cleanup_enabled is False
    assert settings.ecom_cleanup_keep_days == 3
    assert settings.ecom_cleanup_library_clips is False
    assert settings.ecom_frame_fallback is False
