"""视频自动重提的规则：两个引擎（项目镜头、生成任务）共用一份。

重提都挂在同一笔预扣上（``gen_billing.bump_retries``）：不另扣积分，手动重试是新
的预扣、次数从 0 算。按原因分四类，各有自己的上限和间隔，另有一个总上限，所以
无论通道怎么抖都不会一直重提下去：

* ``gateway``  提交被网关拒（502/503/504）：2 次，等 20 秒、60 秒；
* ``connect``  提交连不上或超时（那一次可能已经建了任务）：1 次，等 20 秒；
* ``refusal``  通道接了任务却只回一段文字（说地区限制、做不了之类）、提交时就被
  文字回复式拒绝、任务说完成了却取不到视频：2 次，等 15 秒、45 秒；
* ``timeout``  任务提交后太久没有结果：1 次，立刻重提，旧任务不再理会；
* ``drift``    出了片，抽帧核对发现商品变了样（桌拍 / 口播稳定性 full）：1 次，
  立刻重提；还不过就留着这一段并标记，不再重提。
"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy.orm import Session

from . import gen_billing as billing
from .config import Settings

TOTAL = 4  # 一笔预扣上各类重提合计最多几次
CLASS_OF = {
    "gateway": "gateway",
    "connect": "connect",
    "text_reply": "refusal",
    "refused": "refusal",
    "no_video": "refusal",
    "timeout": "timeout",
    "drift": "drift",
}
LIMITS = {"gateway": 2, "connect": 1, "refusal": 2, "timeout": 1, "drift": 1}
WAITS = {
    "gateway": (20, 60),
    "connect": (20,),
    "refusal": (15, 45),
    "timeout": (0,),
    "drift": (0,),
}
# 等结果的上限：型号登记了「慢的时候」要多久（Muse 17 分钟；12-03 四条并发时单镜
# 最慢等过 16 分钟）就按它的 1.5 倍，不低于 20 分钟；没登记的、算出来更长的，都以
# 配置的 ``ecom_video_wait_seconds`` 为准
WAIT_FLOOR = 1200.0
WAIT_FACTOR = 1.5


def wait_limit(settings: Settings, slow_seconds: int | None) -> float:
    """How long a submitted clip may stay without a result before it is abandoned."""
    ceiling = float(settings.ecom_video_wait_seconds)
    if not slow_seconds:
        return ceiling
    return min(ceiling, max(WAIT_FLOOR, WAIT_FACTOR * slow_seconds))


def bump(
    session: Session, owner_id: str, *, owner_type: str, action: str | None, kind: str
) -> tuple[int, timedelta] | None:
    """Count one resubmission for ``kind``; ``(attempt, wait before it)`` or None.

    None once this kind of retry, or the total, is used up on the live hold (or
    there is no hold to count against).
    """
    group = CLASS_OF.get(kind, "refusal")
    attempt = billing.bump_retries(
        session,
        owner_id,
        owner_type=owner_type,
        action=action,
        limit=TOTAL,
        kind=group,
        kind_limit=LIMITS[group],
    )
    if attempt is None:
        return None
    hold = billing.active_hold(session, owner_id, owner_type=owner_type, action=action)
    snapshot = (hold.pricing_snapshot if hold is not None else None) or {}
    used = int(snapshot.get(f"auto_retries_{group}") or 1)
    waits = WAITS[group]
    return attempt, timedelta(seconds=waits[min(used, len(waits)) - 1])
