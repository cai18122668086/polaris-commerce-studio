"""Single server-side gate for video access and all future video business APIs."""

from typing import Annotated

from fastapi import Depends

from .auth import Principal, get_principal
from .domain import UserStatus
from .errors import ApiError


def require_video_studio_access(
    principal: Annotated[Principal, Depends(get_principal)],
) -> Principal:
    # Only the authenticated principal is authoritative. Never read browser
    # email/capability headers, query parameters or a development-mode override.
    # 2026-12-07 视频创作向全部用户开放：不再只放行预览邮箱；
    # 仍要求账户正常、邮箱已验证、有邮箱（开发模式的空账户进不来）。
    if (
        principal.status != UserStatus.ACTIVE
        or principal.email_verified is not True
        or not (principal.email or "").strip()
    ):
        raise ApiError(404, "NOT_FOUND", "页面暂不可用。")
    return principal


VideoStudioDependency = Annotated[Principal, Depends(require_video_studio_access)]
