"""生成任务的积分：提交时预扣，成功结算，失败/取消退回。

Same account, lots and ledger as image jobs and the video studio
(``video_credit_billing``); the hold is keyed to the job
(``owner_type = "gen_job"``, ``owner_id = job.id``, ``charge_action = gen_<kind>``).

* ``hold()`` runs in the transaction that inserts the job, so a short balance
  (402 ``GEN_CREDITS_INSUFFICIENT``) creates nothing.
* ``settle()`` / ``release()`` run in the transaction that moves the job to its
  final status, so the job and the ledger never disagree. Both are idempotent
  (compare-and-swap on the hold's status under the account row lock).
* Enforcement follows the site switch (``credit_enforcement_enabled``): when it
  is off, holds are accounting-only and never reject a request.
"""

from __future__ import annotations

from typing import Any, cast

from sqlalchemy import select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from .domain import CreditReservationStatus
from .errors import ApiError
from .models import (
    CreditLedgerEntryRecord,
    CreditReservationRecord,
    WorkspaceCreditAccountRecord,
    utc_now,
)
from .services import (
    _credit_reservation_is_enforced,
    credit_enforcement_enabled,
    new_id,
    quota_enabled,
)

OWNER_TYPE = "gen_job"
PRICING_VERSION = "gen-credits-placeholder-v1"
ACTIVE = CreditReservationStatus.ACTIVE.value
SETTLED = CreditReservationStatus.SETTLED.value
RELEASED = CreditReservationStatus.RELEASED.value
LABELS = {
    "text": "生成文本",
    "image": "生成图片",
    "video": "生成视频",
    "audio": "生成音频",
}


def _action(kind: str) -> str:
    return f"gen_{kind}"


def active_hold(
    session: Session,
    job_id: str,
    *,
    owner_type: str = OWNER_TYPE,
    action: str | None = None,
) -> CreditReservationRecord | None:
    """The owner's live hold (of ``action`` when one owner holds several)."""
    query = select(CreditReservationRecord).where(
        CreditReservationRecord.owner_type == owner_type,
        CreditReservationRecord.owner_id == job_id,
        CreditReservationRecord.status == ACTIVE,
    )
    if action is not None:
        query = query.where(CreditReservationRecord.charge_action == action)
    return session.scalar(query.execution_options(populate_existing=True))


def _ledger(
    session: Session,
    account: WorkspaceCreditAccountRecord,
    reservation: CreditReservationRecord,
    entry_type: str,
    delta_balance: int,
    delta_reserved: int,
) -> None:
    kind = (reservation.charge_action or "").removeprefix("gen_")
    session.add(
        CreditLedgerEntryRecord(
            workspace_id=account.workspace_id,
            reservation_id=reservation.id,
            job_id=None,
            description="电商视频 · " + LABELS.get(kind, "生成任务"),
            entry_type=entry_type,
            delta_balance_credits=delta_balance,
            delta_reserved_credits=delta_reserved,
            balance_after_credits=account.balance_credits,
            reserved_after_credits=account.reserved_credits,
        )
    )


def hold(
    session: Session,
    workspace_id: str,
    job_id: str,
    kind: str,
    credits: int,
    *,
    owner_type: str = OWNER_TYPE,
    what: str = "",
) -> CreditReservationRecord | None:
    """Reserve ``credits`` for a new job in the caller's transaction."""
    if credits <= 0:
        return None
    enforced = credit_enforcement_enabled(workspace_id)
    if not (quota_enabled() or enforced):
        return None
    account = session.get(
        WorkspaceCreditAccountRecord, workspace_id, with_for_update=True
    )
    if account is None:
        if not enforced:
            return None
        raise ApiError(409, "CREDIT_ACCOUNT_NOT_CONFIGURED", "工作区额度账户尚未配置。")
    if enforced:
        from .credit_memberships import refresh

        account = refresh(session, workspace_id)
    available = account.balance_credits - account.reserved_credits
    if enforced and available < credits:
        raise _insufficient(credits, available, what)
    reservation = CreditReservationRecord(
        id=new_id("hold"),
        workspace_id=workspace_id,
        job_id=None,
        owner_type=owner_type,
        owner_id=job_id,
        charge_action=_action(kind),
        reserved_credits=credits,
        settled_credits=0,
        status=ACTIVE,
        pricing_snapshot={"pricing_version": PRICING_VERSION, "credits": credits},
    )
    if enforced:
        from .credit_memberships import allocate

        allocate(session, account, reservation, utc_now())
        changed = session.execute(
            update(WorkspaceCreditAccountRecord)
            .where(
                WorkspaceCreditAccountRecord.workspace_id == workspace_id,
                WorkspaceCreditAccountRecord.balance_credits
                - WorkspaceCreditAccountRecord.reserved_credits
                >= credits,
            )
            .values(
                reserved_credits=WorkspaceCreditAccountRecord.reserved_credits
                + credits,
                version=WorkspaceCreditAccountRecord.version + 1,
            )
            .execution_options(synchronize_session=False)
        )
        if cast(CursorResult[Any], changed).rowcount != 1:
            raise _insufficient(credits, available, what)
        session.refresh(account)
    session.add(reservation)
    session.flush()
    _ledger(session, account, reservation, "reserve", 0, credits if enforced else 0)
    return reservation


def _insufficient(credits: int, available: int, what: str = "") -> ApiError:
    return insufficient(credits, available, what)


def insufficient(credits: int, available: int, what: str = "") -> ApiError:
    """402 ``GEN_CREDITS_INSUFFICIENT``; ``what`` names the action in Chinese."""
    return ApiError(
        402,
        "GEN_CREDITS_INSUFFICIENT",
        f"当前可用积分不足：{what or '这次'}需要 {credits} 积分，"
        f"可用 {max(0, available)} 积分，请充值后再试。",
        {"required_credits": credits, "available_credits": max(0, available)},
    )


def _claim(session: Session, reservation: CreditReservationRecord, values: Any) -> bool:
    claimed = session.execute(
        update(CreditReservationRecord)
        .where(
            CreditReservationRecord.id == reservation.id,
            CreditReservationRecord.status == ACTIVE,
        )
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    return cast(CursorResult[Any], claimed).rowcount == 1


def settle(
    session: Session,
    job_id: str,
    charged: int | None = None,
    *,
    owner_type: str = OWNER_TYPE,
    action: str | None = None,
) -> int:
    """Charge the job's hold (all of it, or ``charged`` ≤ held); returns charged.

    The part not charged (a partly successful image batch) goes back to the
    balance. A second call charges nothing.
    """
    reservation = active_hold(session, job_id, owner_type=owner_type, action=action)
    if reservation is None:
        return 0
    held = int(reservation.reserved_credits)
    amount = held if charged is None else max(0, min(int(charged), held))
    account = session.get(
        WorkspaceCreditAccountRecord, reservation.workspace_id, with_for_update=True
    )
    if account is None:
        return 0
    if not _claim(session, reservation, {"status": SETTLED, "settled_credits": amount}):
        return 0
    enforced = _credit_reservation_is_enforced(session, reservation)
    if enforced:
        session.execute(
            update(WorkspaceCreditAccountRecord)
            .where(WorkspaceCreditAccountRecord.workspace_id == account.workspace_id)
            .values(
                reserved_credits=WorkspaceCreditAccountRecord.reserved_credits - held,
                balance_credits=WorkspaceCreditAccountRecord.balance_credits - amount,
                version=WorkspaceCreditAccountRecord.version + 1,
            )
            .execution_options(synchronize_session=False)
        )
        session.refresh(account)
    reservation.settled_credits = amount
    reservation.status = SETTLED
    _ledger(
        session,
        account,
        reservation,
        "settle",
        -amount if enforced else 0,
        -held if enforced else 0,
    )
    session.flush()
    if enforced:
        from .credit_memberships import finish_allocation

        finish_allocation(session, account, reservation, amount)
    return amount


def release(
    session: Session,
    job_id: str,
    *,
    owner_type: str = OWNER_TYPE,
    action: str | None = None,
) -> None:
    """Return the job's held credits without charging; idempotent."""
    reservation = active_hold(session, job_id, owner_type=owner_type, action=action)
    if reservation is None:
        return
    account = session.get(
        WorkspaceCreditAccountRecord, reservation.workspace_id, with_for_update=True
    )
    if account is None:
        return
    if not _claim(session, reservation, {"status": RELEASED}):
        return
    held = int(reservation.reserved_credits)
    enforced = _credit_reservation_is_enforced(session, reservation)
    if enforced:
        session.execute(
            update(WorkspaceCreditAccountRecord)
            .where(WorkspaceCreditAccountRecord.workspace_id == account.workspace_id)
            .values(
                reserved_credits=WorkspaceCreditAccountRecord.reserved_credits - held,
                version=WorkspaceCreditAccountRecord.version + 1,
            )
            .execution_options(synchronize_session=False)
        )
        session.refresh(account)
    reservation.status = RELEASED
    _ledger(session, account, reservation, "release", 0, -held if enforced else 0)
    session.flush()
    if enforced:
        from .credit_memberships import finish_allocation

        finish_allocation(session, account, reservation, 0)


def available(session: Session, workspace_id: str) -> int | None:
    """Spendable credits, or None when this workspace is not being enforced."""
    if not credit_enforcement_enabled(workspace_id):
        return None
    account = session.get(WorkspaceCreditAccountRecord, workspace_id)
    if account is None:
        return None
    return int(account.balance_credits) - int(account.reserved_credits)


def bump_retries(
    session: Session,
    owner_id: str,
    *,
    owner_type: str = OWNER_TYPE,
    action: str | None = None,
    limit: int,
    kind: str = "",
    kind_limit: int | None = None,
) -> int | None:
    """Count one automatic resubmission on the live hold; None once used up.

    The counter lives on the hold, so a resubmission is never charged again
    and a manual retry (a new hold) starts from zero. Without a hold (credits
    off, or a free model) there is nothing to count against: no auto retry.
    """
    reservation = active_hold(session, owner_id, owner_type=owner_type, action=action)
    if reservation is None:
        return None
    snapshot = dict(reservation.pricing_snapshot or {})
    used = int(snapshot.get("auto_retries") or 0)
    if used >= limit:
        return None
    if kind and kind_limit is not None:
        # 某一类原因另有更小的上限（连不上通道：最多 1 次）
        key = f"auto_retries_{kind}"
        if int(snapshot.get(key) or 0) >= kind_limit:
            return None
        snapshot[key] = int(snapshot.get(key) or 0) + 1
    snapshot["auto_retries"] = used + 1
    reservation.pricing_snapshot = snapshot
    session.flush()
    return used + 1


def retries_of(
    session: Session, owner_ids: list[str], *, owner_type: str = OWNER_TYPE
) -> dict[str, int]:
    """Automatic resubmissions counted on each owner's latest hold."""
    if not owner_ids:
        return {}
    rows = session.execute(
        select(
            CreditReservationRecord.owner_id,
            CreditReservationRecord.pricing_snapshot,
        )
        .where(
            CreditReservationRecord.owner_type == owner_type,
            CreditReservationRecord.owner_id.in_(owner_ids),
        )
        .order_by(CreditReservationRecord.created_at)
    ).all()
    found: dict[str, int] = {}
    for owner, snapshot in cast(Any, rows):
        found[str(owner)] = int((snapshot or {}).get("auto_retries") or 0)
    return found
