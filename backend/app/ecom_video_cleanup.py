"""电商视频的成片文件保留与清理（POLARIS_ECOM_CLEANUP_*，默认关）。

由 API 进程里的电商视频引擎在每轮兜底扫描时调用 ``Scheduler.tick``，按
``ecom_cleanup_interval_seconds`` 真正执行（和 ``video_media_cleanup`` 同一种写法，
不另起守护进程）。``python -m app.ecom_video_cleanup --dry-run`` 只列不删。

每个项目目录 ``<video_media_dir>/ecom-video/<项目>/`` 里的文件按名字分类：

- ``clip-<镜头>-<随机>.mp4`` 镜头片段原片（含重做换下的）：成片完成 N 天后删；
  失败/放弃 7 天后删。
- ``final-*.mp4`` 成片：当前的留；旧的（换音色、重合成换下的）在当前成片生成
  1 天后删；失败/放弃 7 天后删。
- ``shot-*`` / ``tail-*`` / ``grid-*`` 首帧、尾帧、宫格分镜图：各镜当前首帧留
  （封面、首帧），其余删；失败/放弃的只留封面（第 1 镜当前首帧）。
- ``line-*.mp3`` 配音逐句：稿子里当前那一版（配音定稿）留，换音色换下的删；
  失败/放弃的删。
- ``dub-*.mp3`` 口播带货按人声重配的句子：成片里用的配音，留；失败/放弃的删。
- ``*.part`` 下载/合成被杀留下的半截文件：超过 1 天删（不看项目状态）。
- 其余（商品图、参考图、``usage.jsonl``…）：用户上传和记录，留。

不认识的名字一律不删。正在生成的项目（有镜头在出图/出片、成片在合成、
``produce.active``）跳过。

片段和首帧登记进素材库（gen-assets）时是硬链接：只删项目目录那一份不腾磁盘。
报告里 ``freed`` 只算删掉后真正腾出的（链接数为 1 的文件）；
``ecom_cleanup_library_clips`` 打开时，素材库里这些片段的条目和文件一起删。

清理过中间文件的项目在 ``files.cleaned`` 记一笔；之后换音色、开关字幕、
重做镜头、重新合成都会 409 ``ECOM_VIDEO_FILES_EXPIRED``（片段已不在，做不了）。
"""

from __future__ import annotations

import argparse
import contextlib
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from . import gen_assets as asset_files
from .ecom_video_models import EcomVideoProjectRecord, EcomVideoShotRecord
from .errors import ApiError
from .gen_models import GenAssetRecord
from .gen_project_billing import _asset_id

logger = logging.getLogger(__name__)

OLD_FINAL_AFTER = timedelta(days=1)
STALE_AFTER = timedelta(days=7)
PART_AFTER = timedelta(days=1)
WARMUP_SECONDS = 600
CLEANED = "cleaned"

# 只认流程自己起的名字（和 ecom_video_engine / ecom_talk_flow / gen_voice /
# ecom_talk_koubo / ecom_video_pipeline 里的一致）；对标分析的抽帧
# shot-01-1.jpg 之类不在其中，不会被当成首帧删。
CLIP = re.compile(r"clip-[0-9a-f]{8}-[0-9a-f]{6}\.mp4")
FINAL = re.compile(r"final-[0-9a-f]{8}\.mp4")
FRAME = re.compile(
    r"(?:(?:shot|tail)-[0-9a-f]{8}-[0-9a-f]{6}\.(?:png|jpe?g|webp)(?:\.unsure)?"
    r"|grid-[0-9a-f]{10}\.jpg)"
)
LINE = re.compile(r"line-\d{2}-[0-9a-z]+-s\d+\.(?:mp3|wav)")
DUB = re.compile(r"dub-\d{2}-[0-9a-f]{8}-s\d+\.mp3")


def _matches(name: str, *patterns: re.Pattern[str]) -> bool:
    return any(pattern.fullmatch(name) for pattern in patterns)


def is_part(name: str) -> bool:
    """``x.part`` (provider downloads) or ``x.part.mp4`` (compose)."""
    return name.endswith(".part") or ".part." in name


def cleaned(project: EcomVideoProjectRecord) -> bool:
    return bool((project.files or {}).get(CLEANED))


def require_intact(project: EcomVideoProjectRecord) -> None:
    """409 when this project's clips were removed by the retention cleanup."""
    if cleaned(project):
        raise ApiError(
            409,
            "ECOM_VIDEO_FILES_EXPIRED",
            "这条视频的中间素材已过保留期清理，不能再换音色、开关字幕、重做镜头或"
            "重新合成；成片和首帧还在，可以新建一条再做。",
        )


@dataclass
class Removal:
    path: Path
    size: int
    linked: bool  # 还有别的硬链接（素材库）：删了也不腾磁盘
    why: str


@dataclass
class CleanupReport:
    dry_run: bool
    projects: int = 0
    done_projects: int = 0
    stale_projects: int = 0
    skipped_busy: int = 0
    library_assets: int = 0
    library_bytes: int = 0
    removals: list[Removal] = field(default_factory=list)

    def add(self, path: Path, why: str) -> None:
        try:
            stat = path.stat()
        except OSError:
            return
        self.removals.append(Removal(path, stat.st_size, stat.st_nlink > 1, why))

    @property
    def files(self) -> int:
        return len(self.removals)

    @property
    def bytes(self) -> int:
        return sum(item.size for item in self.removals)

    @property
    def freed(self) -> int:
        """Disk really freed: unlinked files, plus library copies removed with them."""
        own = sum(item.size for item in self.removals if not item.linked)
        return own + self.library_bytes

    @property
    def linked_bytes(self) -> int:
        return sum(item.size for item in self.removals if item.linked)

    def by_reason(self) -> dict[str, tuple[int, int]]:
        result: dict[str, tuple[int, int]] = {}
        for item in self.removals:
            count, size = result.get(item.why, (0, 0))
            result[item.why] = (count + 1, size + item.size)
        return result

    def summary(self) -> str:
        mb = 1048576
        title = "电商视频清理（演练）" if self.dry_run else "电商视频清理"
        verb = "将删除" if self.dry_run else "已删除"
        parts = "、".join(
            f"{why} {count} 个 {size / mb:.1f}MB"
            for why, (count, size) in sorted(self.by_reason().items())
        )
        return (
            f"{title}：扫描 {self.projects} 个项目（成片到期 {self.done_projects}、"
            f"失败或放弃到期 {self.stale_projects}、生成中跳过 {self.skipped_busy}）；"
            f"{verb} {self.files} 个文件 {self.bytes / mb:.1f}MB"
            f"（{parts or '无'}）；其中 {self.linked_bytes / mb:.1f}MB 在素材库里"
            f"还有一份；素材库片段 {self.library_assets} 个 "
            f"{self.library_bytes / mb:.1f}MB；"
            f"实际腾出 {self.freed / mb:.1f}MB"
        )


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _mtime(path: Path) -> datetime | None:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, UTC)
    except OSError:
        return None


def _busy(project: EcomVideoProjectRecord, shots: list[EcomVideoShotRecord]) -> bool:
    produce = (project.settings or {}).get("produce") or {}
    return (
        project.final_status == "running"
        or project.plan_status == "running"
        or bool(isinstance(produce, dict) and produce.get("active"))
        or any(
            shot.image_status == "running"
            or shot.video_status in {"running", "waiting"}
            for shot in shots
        )
    )


def _voice_lines(project: EcomVideoProjectRecord) -> set[str]:
    script = (project.analysis or {}).get("script") or {}
    lines = script.get("lines") if isinstance(script, dict) else None
    return {
        str(line["audio"])
        for line in lines or []
        if isinstance(line, dict) and line.get("audio")
    }


def plan_project(
    project: EcomVideoProjectRecord,
    shots: list[EcomVideoShotRecord],
    directory: Path,
    settings: Any,
    report: CleanupReport,
    now: datetime,
) -> str | None:
    """Add this project's removable files to ``report``; returns the rule used
    for its intermediates (``done`` / ``stale``) or None."""
    names = sorted(path.name for path in directory.iterdir() if path.is_file())
    frames = {str(shot.image_file) for shot in shots if shot.image_file}
    frames |= {name + ".unsure" for name in frames}
    final = project.final_file if project.final_status == "ready" else None
    final_at = _mtime(directory / final) if final else None
    rule: str | None = None
    if final and final_at is not None:
        if now - final_at >= OLD_FINAL_AFTER:
            for name in names:
                if _matches(name, FINAL) and name != final and not is_part(name):
                    report.add(directory / name, "旧成片")
        if now - final_at >= timedelta(days=settings.ecom_cleanup_keep_days):
            rule = "done"
            for name in names:
                if is_part(name):
                    continue
                if _matches(name, CLIP):
                    report.add(directory / name, "片段")
                elif _matches(name, FRAME) and name not in frames:
                    report.add(directory / name, "换下的首帧/宫格")
                elif _matches(name, LINE) and name not in _voice_lines(project):
                    report.add(directory / name, "旧配音")
    elif project.final_status != "ready":
        last = max(
            [
                stamp
                for stamp in (
                    _aware(project.updated_at),
                    *(_mtime(directory / name) for name in names),
                )
                if stamp is not None
            ],
            default=None,
        )
        if last is not None and now - last >= STALE_AFTER:
            rule = "stale"
            ordered = sorted(shots, key=lambda shot: shot.position)
            cover = next((str(s.image_file) for s in ordered if s.image_file), None)
            for name in names:
                if is_part(name):
                    continue
                frame = _matches(name, FRAME) and name != cover
                if frame or _matches(name, CLIP, FINAL, LINE, DUB):
                    report.add(directory / name, "失败或放弃的中间文件")
    return rule


def _parts(root: Path, report: CleanupReport, now: datetime) -> None:
    if not root.is_dir():
        return
    for path in root.rglob("*"):
        if not path.is_file() or not is_part(path.name):
            continue
        stamp = _mtime(path)
        if stamp is not None and now - stamp >= PART_AFTER:
            report.add(path, "半截文件")


def _library_clips(
    session: Session,
    settings: Any,
    project: EcomVideoProjectRecord,
    clip_names: list[str],
    report: CleanupReport,
) -> list[tuple[GenAssetRecord, Path]]:
    """The asset-library copies of these clips (registered by
    ``gen_project_billing.register_shot`` under a derived id)."""
    found: list[tuple[GenAssetRecord, Path]] = []
    for name in clip_names:
        row = session.get(GenAssetRecord, _asset_id(project.id, name))
        if row is None or not row.file or row.kind != "video":
            continue
        meta = row.meta or {}
        source = meta.get("source") or {}
        if meta.get("source_file") != name or source.get("id") != project.id:
            continue
        path = asset_files.asset_dir(settings, row.workspace_id) / row.file
        with contextlib.suppress(OSError):
            report.library_bytes += path.stat().st_size
        report.library_assets += 1
        found.append((row, path))
    return found


def run(
    factory: sessionmaker[Session],
    settings: Any,
    *,
    dry_run: bool = False,
    now: datetime | None = None,
) -> CleanupReport:
    now = now or datetime.now(UTC)
    report = CleanupReport(dry_run=dry_run)
    root = Path(settings.video_media_dir) / "ecom-video"
    with factory() as session:
        projects = session.scalars(select(EcomVideoProjectRecord)).all()
        for project in projects:
            directory = root / project.id
            if not directory.is_dir():
                continue
            report.projects += 1
            shots = list(
                session.scalars(
                    select(EcomVideoShotRecord).where(
                        EcomVideoShotRecord.project_id == project.id
                    )
                )
            )
            if _busy(project, shots):
                report.skipped_busy += 1
                continue
            start = len(report.removals)
            rule = plan_project(project, shots, directory, settings, report, now)
            mine = report.removals[start:]
            if rule == "done":
                report.done_projects += 1
            elif rule == "stale":
                report.stale_projects += 1
            library: list[tuple[GenAssetRecord, Path]] = []
            if settings.ecom_cleanup_library_clips:
                clips = [
                    item.path.name
                    for item in mine
                    if item.linked and _matches(item.path.name, CLIP)
                ]
                library = _library_clips(session, settings, project, clips, report)
            if dry_run or not mine:
                continue
            for item in mine:
                item.path.unlink(missing_ok=True)
            for row, path in library:
                session.delete(row)
                path.unlink(missing_ok=True)
                asset_files.thumb_path(path).unlink(missing_ok=True)
            if rule is not None and not cleaned(project):
                project.files = {
                    **(project.files or {}),
                    CLEANED: {"at": now.isoformat(timespec="seconds"), "rule": rule},
                }
            session.commit()
    start = len(report.removals)
    _parts(root, report, now)
    _parts(Path(settings.video_media_dir) / "gen-assets", report, now)
    if not dry_run:
        for item in report.removals[start:]:
            item.path.unlink(missing_ok=True)
    logger.warning(report.summary())
    return report


class Scheduler:
    """引擎每分钟一轮兜底扫描时调用；按配置的间隔执行（默认每小时）。"""

    def __init__(self, settings: Any) -> None:
        self.settings = settings
        # 启动后先等一会儿再跑第一轮
        interval = settings.ecom_cleanup_interval_seconds
        self.last = time.monotonic() - max(0, interval - WARMUP_SECONDS)

    def tick(self, factory: sessionmaker[Session]) -> CleanupReport | None:
        if not self.settings.ecom_cleanup_enabled:
            return None
        interval = self.settings.ecom_cleanup_interval_seconds
        if time.monotonic() - self.last < interval:
            return None
        self.last = time.monotonic()
        try:
            return run(
                factory, self.settings, dry_run=self.settings.ecom_cleanup_dry_run
            )
        except Exception:
            logger.exception("电商视频清理失败，下一轮重试")
            return None


def main() -> None:
    from .config import Settings
    from .database import build_database_for

    parser = argparse.ArgumentParser(description="电商视频成片文件清理")
    parser.add_argument("--dry-run", action="store_true", help="只列出将删除的文件")
    parser.add_argument("--keep-days", type=float, help="临时覆盖成片完成后保留天数")
    parser.add_argument(
        "--library-clips", action="store_true", help="连素材库里的片段一起算/删"
    )
    parser.add_argument("--list", action="store_true", help="逐个列出文件")
    parser.add_argument(
        "--days-later",
        type=float,
        default=0,
        help="演练用：按 N 天后的时间算（估算以后能回收多少），只能和 --dry-run 一起用",
    )
    args = parser.parse_args()
    if args.days_later and not args.dry_run:
        parser.error("--days-later 只能和 --dry-run 一起用")
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    settings = Settings()
    update: dict[str, Any] = {}
    if args.keep_days is not None:
        if args.keep_days <= 0:
            parser.error("--keep-days 必须大于 0")
        update["ecom_cleanup_keep_days"] = args.keep_days
    if args.library_clips:
        update["ecom_cleanup_library_clips"] = True
    if update:
        settings = settings.model_copy(update=update)
    engine, factory = build_database_for(settings)
    try:
        now = datetime.now(UTC) + timedelta(days=args.days_later)
        report = run(factory, settings, dry_run=args.dry_run, now=now)
        if args.list:
            for item in report.removals:
                mark = "（素材库还有一份）" if item.linked else ""
                print(f"{item.why}\t{item.size}\t{item.path}{mark}")
        print(report.summary())
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
