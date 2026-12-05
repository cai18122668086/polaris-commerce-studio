"""Run workbench revisions with the existing Aurora reference-video pipeline."""

from sqlalchemy import exists, select, update
from sqlalchemy.orm import Session, sessionmaker

from . import ecom_ref_analyze as analyze
from . import ecom_ref_make as remake
from .config import Settings
from .ecom_video_models import EcomVideoProjectRecord, EcomVideoShotRecord
from .video_replica_models import VIDEO_REPLICA_MODE


def run_plan(
    factory: sessionmaker[Session],
    settings: Settings,
    version_id: str,
    analysis_id: str,
) -> None:
    analyze.run_analysis(factory, settings, analysis_id)
    remake.run_remake_plan(factory, settings, version_id)


def claim_compositions(
    factory: sessionmaker[Session], version_id: str | None = None
) -> list[str]:
    """Claim complete revisions once, including after the API has restarted."""
    project, shot = EcomVideoProjectRecord, EcomVideoShotRecord
    eligible = (
        project.mode == VIDEO_REPLICA_MODE,
        project.final_status == "idle",
        exists().where(shot.project_id == project.id),
        ~exists().where(shot.project_id == project.id, shot.video_status != "ready"),
    )
    claimed = []
    with factory() as session:
        query = select(project.id).where(*eligible).limit(16)
        if version_id is not None:
            query = query.where(project.id == version_id)
        for candidate in session.scalars(query):
            changed = session.execute(
                update(project)
                .where(project.id == candidate, *eligible)
                .values(final_status="running", final_started_at=analyze.now())
            )
            if changed.rowcount == 1:  # type: ignore[attr-defined]
                claimed.append(candidate)
        session.commit()
    return claimed
