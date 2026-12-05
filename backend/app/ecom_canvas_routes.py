"""无限画布（合同 4）：画布存储接口与模板库。

画布前端（vendor/infinite-canvas/apps/polaris）的存储适配器调用这里：
按 ``collection / key`` 读写 JSON，按「工作区 + 用户」隔离；写入可带上次读到的
摘要，摘要不符返回 409 ``CANVAS_VERSION_CONFLICT``，防止两个窗口互相覆盖。
删除是软删，记录留 ``deleted_at``。模型调用不经过这里，走生成底座（合同 1）。
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import FileResponse, Response
from pydantic import Field
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from . import gen_catalog
from .auth import SessionDependency, WorkspaceContext, require_workspace_write
from .config import Settings
from .ecom_canvas_covers import template_cover_svg
from .ecom_canvas_document import DocumentError, check_canvas_document
from .ecom_canvas_models import EcomCanvasRecord
from .errors import ApiError
from .models import utc_now
from .video_studio_routes import VideoWorkspace
from .video_studio_schemas import StrictVideoModel

router = APIRouter(
    prefix="/api/v1/ecom-video/workspaces/{workspace_id}/canvas",
    tags=["ecom-canvas"],
)

# 画布用到的集合（白名单）。blobs = 画布键 → 资产 id；tasks = 画布任务号 → 生成任务 id。
COLLECTIONS = frozenset(
    {
        "projects",
        "works",
        "chats",
        "library",
        "preferences",
        "state",
        "imageRecords",
        "videoRecords",
        "audioRecords",
        "agentRecords",
        "blobs",
        "tasks",
    }
)
KEY_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:_.\-]{0,199}$")
ASSET_KEY = re.compile(r"^ast_[A-Za-z0-9]+$")
MAX_VALUE_BYTES = 5 * 1024 * 1024
MAX_RECORDS = 20_000  # 每人每个集合
TEMPLATE_DIR = Path(__file__).parent / "data" / "canvas_templates"
COVER_DIR = TEMPLATE_DIR / "covers"
COVER_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}
# 封面只是图：不许跑脚本、不许引外部资源
COVER_HEADERS = {
    "Cache-Control": "private, max-age=3600",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
    "X-Content-Type-Options": "nosniff",
}


class CanvasRecordOut(StrictVideoModel):
    key: str
    value: Any
    digest: str
    updated_at: datetime
    deleted_at: datetime | None


class CanvasRecordWrite(StrictVideoModel):
    value: Any
    expected_digest: str | None = Field(default=None, max_length=64)


class CanvasTemplateSummary(StrictVideoModel):
    id: str
    title: str
    category: str
    summary: str
    steps: list[str]
    node_count: int
    cover: str | None


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    if not settings.ecom_video_enabled:
        raise ApiError(503, "ECOM_VIDEO_DISABLED", "电商视频生成暂未开放。")
    if not settings.ecom_canvas_enabled:
        raise ApiError(503, "ECOM_CANVAS_DISABLED", "无限画布即将上线。")
    return settings


def _check(collection: str, key: str | None = None) -> None:
    if collection not in COLLECTIONS:
        raise ApiError(404, "CANVAS_COLLECTION_NOT_FOUND", "未知的画布数据类型。")
    if key is not None and not KEY_PATTERN.fullmatch(key):
        raise ApiError(400, "CANVAS_KEY_INVALID", "画布数据的键不合法。")


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest_of(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode()).hexdigest()


def _aware(value: datetime | None) -> datetime | None:
    return value.replace(tzinfo=UTC) if value and value.tzinfo is None else value


def _out(row: EcomCanvasRecord, value: Any = ...) -> CanvasRecordOut:
    return CanvasRecordOut(
        key=row.key,
        value=row.value if value is ... else value,
        digest=row.digest,
        updated_at=_aware(row.updated_at) or utc_now(),
        deleted_at=_aware(row.deleted_at),
    )


def _scope(workspace: WorkspaceContext, collection: str) -> tuple[Any, ...]:
    return (
        EcomCanvasRecord.workspace_id == workspace.workspace_id,
        EcomCanvasRecord.owner_user_id == workspace.principal.user_id,
        EcomCanvasRecord.collection == collection,
    )


def project_summary(value: Any) -> dict[str, Any] | None:
    """画布列表页用的摘要：不带节点内容。"""
    if not isinstance(value, dict):
        return None
    raw_nodes = value.get("nodes")
    nodes: list[Any] = raw_nodes if isinstance(raw_nodes, list) else []
    kinds: dict[str, int] = {}
    cover: str | None = None
    for node in nodes:
        if not isinstance(node, dict):
            continue
        kind = str(node.get("type") or "")
        kinds[kind] = kinds.get(kind, 0) + 1
        meta = node.get("metadata") if isinstance(node.get("metadata"), dict) else {}
        key = meta.get("storageKey") if isinstance(meta, dict) else None
        if cover is None and kind == "image" and isinstance(key, str):
            cover = key
    return {
        "id": value.get("id"),
        "title": value.get("title") or "未命名画布",
        "createdAt": value.get("createdAt"),
        "updatedAt": value.get("updatedAt"),
        "node_count": len(nodes),
        "node_kinds": kinds,
        "cover_key": cover,
    }


def _cover_assets(
    session: Any, workspace: WorkspaceContext, summaries: list[dict[str, Any] | None]
) -> dict[str, str]:
    """封面键 → 资产 id：生成结果的键本身就是资产 id，上传原件要查 blobs。"""
    keys = {str(item["cover_key"]) for item in summaries if item and item["cover_key"]}
    out = {key: key for key in keys if ASSET_KEY.fullmatch(key)}
    pending = keys - set(out)
    if pending:
        rows = session.scalars(
            select(EcomCanvasRecord).where(
                *_scope(workspace, "blobs"),
                EcomCanvasRecord.key.in_(pending),
                EcomCanvasRecord.deleted_at.is_(None),
            )
        ).all()
        for row in rows:
            asset = row.value.get("asset_id") if isinstance(row.value, dict) else None
            if isinstance(asset, str) and ASSET_KEY.fullmatch(asset):
                out[row.key] = asset
    return out


# ---------------------------------------------------------------- 存储


@router.get("/storage/{collection}", response_model=list[CanvasRecordOut])
def list_records(
    request: Request,
    collection: str,
    workspace: VideoWorkspace,
    session: SessionDependency,
    include_deleted: bool = Query(False),
    summary: bool = Query(False),
) -> list[CanvasRecordOut]:
    _settings(request)
    _check(collection)
    query = select(EcomCanvasRecord).where(*_scope(workspace, collection))
    if not include_deleted:
        query = query.where(EcomCanvasRecord.deleted_at.is_(None))
    rows = session.scalars(
        query.order_by(EcomCanvasRecord.updated_at.desc(), EcomCanvasRecord.key)
    ).all()
    if summary and collection == "projects":
        summaries = [project_summary(row.value) for row in rows]
        covers = _cover_assets(session, workspace, summaries)
        for item in summaries:
            if item is not None:
                item["cover_asset_id"] = covers.get(str(item.get("cover_key") or ""))
        return [_out(row, item) for row, item in zip(rows, summaries, strict=True)]
    return [_out(row) for row in rows]


@router.get("/storage/{collection}/{key}", response_model=CanvasRecordOut)
def get_record(
    request: Request,
    collection: str,
    key: str,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> CanvasRecordOut:
    _settings(request)
    _check(collection, key)
    row = session.scalar(
        select(EcomCanvasRecord).where(
            *_scope(workspace, collection), EcomCanvasRecord.key == key
        )
    )
    if row is None:
        raise ApiError(404, "CANVAS_RECORD_NOT_FOUND", "没有找到这条画布数据。")
    return _out(row)


def _conflict() -> ApiError:
    return ApiError(
        409,
        "CANVAS_VERSION_CONFLICT",
        "这份画布在别的窗口里改过了，请刷新后再保存。",
    )


@router.put("/storage/{collection}/{key}", response_model=CanvasRecordOut)
def put_record(
    request: Request,
    collection: str,
    key: str,
    body: CanvasRecordWrite,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> CanvasRecordOut:
    _settings(request)
    _check(collection, key)
    require_workspace_write(workspace)
    if body.value is None:
        raise ApiError(
            400, "CANVAS_VALUE_REQUIRED", "要保存的内容为空；删除请用 DELETE。"
        )
    text = _canonical(body.value)
    if len(text.encode()) > MAX_VALUE_BYTES:
        raise ApiError(
            413, "CANVAS_RECORD_TOO_LARGE", "单个画布内容超过 5MB，请拆成多个画布。"
        )
    if collection == "projects":
        # 格式不对的工程画布读不出来，写入时就拒绝并说清是哪一项
        try:
            check_canvas_document(body.value, key)
        except DocumentError as error:
            raise ApiError(
                400,
                "CANVAS_DOCUMENT_INVALID",
                f"画布内容格式不对：{error.path} {error.expected}。",
            ) from error
    digest = hashlib.sha256(text.encode()).hexdigest()
    now = utc_now()
    where = (*_scope(workspace, collection), EcomCanvasRecord.key == key)
    values = {
        "value": body.value,
        "digest": digest,
        "updated_at": now,
        "deleted_at": None,
    }
    if body.expected_digest is not None:
        # 条件更新：只有库里的摘要仍是调用方读到的那份才写入
        result = session.execute(
            update(EcomCanvasRecord)
            .where(*where, EcomCanvasRecord.digest == body.expected_digest)
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        if getattr(result, "rowcount", 0) != 1:
            session.rollback()
            raise _conflict()
        session.commit()
    else:
        existing = session.scalar(select(EcomCanvasRecord).where(*where))
        if existing is not None:
            for name, value in values.items():
                setattr(existing, name, value)
            session.commit()
        else:
            count = session.scalar(
                select(EcomCanvasRecord.key)
                .where(*_scope(workspace, collection))
                .offset(MAX_RECORDS - 1)
                .limit(1)
            )
            if count is not None:
                raise ApiError(
                    409, "CANVAS_RECORDS_FULL", "这类画布数据已达上限，请先清理旧画布。"
                )
            session.add(
                EcomCanvasRecord(
                    workspace_id=workspace.workspace_id,
                    owner_user_id=workspace.principal.user_id,
                    collection=collection,
                    key=key,
                    created_at=now,
                    **values,
                )
            )
            try:
                session.commit()
            except IntegrityError:
                # 另一个请求同时新建了同一条：按冲突处理，前端刷新后再写
                session.rollback()
                raise _conflict() from None
    row = session.scalar(select(EcomCanvasRecord).where(*where))
    assert row is not None
    return _out(row)


@router.delete("/storage/{collection}/{key}", status_code=204, response_model=None)
def delete_record(
    request: Request,
    collection: str,
    key: str,
    workspace: VideoWorkspace,
    session: SessionDependency,
) -> None:
    _settings(request)
    _check(collection, key)
    require_workspace_write(workspace)
    row = session.scalar(
        select(EcomCanvasRecord).where(
            *_scope(workspace, collection), EcomCanvasRecord.key == key
        )
    )
    if row is None or row.deleted_at is not None:
        return
    now = utc_now()
    row.value = None
    row.digest = digest_of(None)
    row.deleted_at = now
    row.updated_at = now
    session.commit()


# ---------------------------------------------------------------- 模板


@lru_cache(maxsize=1)
def _templates() -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for path in sorted(TEMPLATE_DIR.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        out[str(data["id"])] = data
    return dict(sorted(out.items(), key=lambda item: int(item[1].get("order", 0))))


def _template_summary(data: dict[str, Any]) -> CanvasTemplateSummary:
    document = data["document"]
    return CanvasTemplateSummary(
        id=str(data["id"]),
        title=str(data["title"]),
        category=str(data["category"]),
        summary=str(data["summary"]),
        steps=[str(step) for step in data.get("steps", [])],
        node_count=len(document.get("nodes", [])),
        cover=data.get("cover"),
    )


@router.get("/templates", response_model=list[CanvasTemplateSummary])
def list_templates(
    request: Request, workspace: VideoWorkspace
) -> list[CanvasTemplateSummary]:
    _settings(request)
    return [_template_summary(data) for data in _templates().values()]


@router.get("/templates/{template_id}")
def get_template(
    request: Request, template_id: str, workspace: VideoWorkspace
) -> dict[str, Any]:
    """完整工程 JSON（infinite-canvas 的 CanvasDocument）；新建时前端换 id 后保存。"""
    settings = _settings(request)
    data = _templates().get(template_id)
    if data is None:
        raise ApiError(404, "CANVAS_TEMPLATE_NOT_FOUND", "没有找到这个模板。")
    document: dict[str, Any] = json.loads(json.dumps(data["document"]))
    return open_models(document, settings.ecom_video_mock)


def open_models(document: dict[str, Any], mock: bool = False) -> dict[str, Any]:
    """模板下发时按上线状态换模型：节点默认的模型「即将上线」就换成同类的默认模型。

    节点上的模型写作「分组::模型 id」（也收只写 id 的）；登记表里没有的不动。
    模板文件不用跟着上线状态改：恢复可用后照原样下发。
    """
    for node in document.get("nodes", []):
        meta = node.get("metadata")
        value = meta.get("model") if isinstance(meta, dict) else None
        if not isinstance(value, str) or not value:
            continue
        group, separator, model_id = value.rpartition("::")
        spec = gen_catalog.MODEL_IDS.get(model_id)
        if spec is None or gen_catalog.is_available(spec):
            continue
        target = gen_catalog.default_for(spec.kind, mock)
        if target is not None:
            meta["model"] = f"{group}{separator}{target.id}"
    return document


@router.get("/templates/{template_id}/cover", response_model=None)
def get_template_cover(
    request: Request, template_id: str, workspace: VideoWorkspace
) -> Response:
    """模板封面。

    模板 JSON 的 ``cover`` 指定了 covers/ 里的图片就用图片，否则按节点布局画缩略图。
    """
    _settings(request)
    data = _templates().get(template_id)
    if data is None:
        raise ApiError(404, "CANVAS_TEMPLATE_NOT_FOUND", "没有找到这个模板。")
    name = data.get("cover")
    if isinstance(name, str) and name:
        path = (COVER_DIR / name).resolve()
        media_type = COVER_TYPES.get(path.suffix.lower())
        if media_type and path.parent == COVER_DIR.resolve() and path.is_file():
            return FileResponse(path, media_type=media_type, headers=COVER_HEADERS)
    return Response(
        _cover_svg(template_id),
        media_type="image/svg+xml",
        headers=COVER_HEADERS,
    )


@lru_cache(maxsize=32)
def _cover_svg(template_id: str) -> str:
    return template_cover_svg(_templates()[template_id]["document"])
