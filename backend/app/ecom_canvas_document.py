"""画布工程文档（CanvasDocument）的格式检查。

规则照抄画布前端的 ``canvasDocumentSchema``（vendor/infinite-canvas/packages/shared/
src/canvas/schema/canvas.ts），只查前端会拒绝的项，不比前端更严：画布自己保存的
文档一定能过；外部程序（比如「项目 → 在画布中打开」）写进来的文档格式不对时，
在写入时就拒绝并说清哪一项，而不是等画布打开时读不出来。
"""

from __future__ import annotations

import math
from typing import Any

NODE_STATUS = {"idle", "success", "loading", "error"}
MEDIA_KINDS = {"image", "video", "audio"}
STRING_FIELDS = [
    "content",
    "composerContent",
    "prompt",
    "errorDetails",
    "model",
    "size",
    "quality",
    "background",
    "primaryTextId",
    "seconds",
    "vquality",
    "generateAudio",
    "watermark",
    "videoMode",
    "audioVoice",
    "audioFormat",
    "audioSpeed",
    "audioInstructions",
    "primaryImageId",
    "storageKey",
    "mimeType",
    "groupId",
]
NUMBER_FIELDS = [
    "fontSize",
    "count",
    "textCount",
    "naturalWidth",
    "naturalHeight",
    "bytes",
    "durationMs",
]
BOOL_FIELDS = ("freeResize", "interactive")
ENUM_FIELDS = {
    "status": NODE_STATUS,
    "generationType": {"generation", "edit"},
    "reasoningEffort": {"auto", "low", "medium", "high", "xhigh"},
    "mediaKind": MEDIA_KINDS,
}


class DocumentError(ValueError):
    """``path`` 指出哪一项不对，例如 ``nodes[2].metadata.images[0].bytes``。"""

    def __init__(self, path: str, expected: str):
        super().__init__(f"{path} {expected}")
        self.path = path
        self.expected = expected


def _is_number(value: Any) -> bool:
    return (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _require(condition: bool, path: str, expected: str) -> None:
    if not condition:
        raise DocumentError(path, expected)


def _string(value: Any, path: str, *, min_length: int = 0) -> None:
    _require(isinstance(value, str) and len(value) >= min_length, path, "应为文字")


def _check_image(item: Any, path: str) -> None:
    _require(isinstance(item, dict), path, "应为对象")
    for key in ("id", "content", "mimeType"):
        _string(item.get(key), f"{path}.{key}")
    _require(
        item.get("status") in NODE_STATUS,
        f"{path}.status",
        "应为 idle/success/loading/error",
    )
    for key in ("naturalWidth", "naturalHeight", "bytes"):
        _require(_is_number(item.get(key)), f"{path}.{key}", "应为数字")
    for key in ("storageKey", "errorDetails"):
        if key in item:
            _string(item[key], f"{path}.{key}")


def _check_text(item: Any, path: str) -> None:
    _require(isinstance(item, dict), path, "应为对象")
    _string(item.get("id"), f"{path}.id")
    _string(item.get("content"), f"{path}.content")
    _require(
        item.get("status") in NODE_STATUS,
        f"{path}.status",
        "应为 idle/success/loading/error",
    )


def _check_reference(item: Any, path: str) -> None:
    _require(isinstance(item, dict), path, "应为对象")
    _require(item.get("kind") in MEDIA_KINDS, f"{path}.kind", "应为 image/video/audio")
    keys = set(item) - {"kind"}
    _require(
        keys in ({"storageKey"}, {"url"}),
        path,
        "只能有 kind 加 storageKey 或 url 其中一个",
    )
    (key,) = keys
    _string(item[key], f"{path}.{key}", min_length=1)


def _check_task(item: Any, path: str) -> None:
    _require(isinstance(item, dict), path, "应为对象")
    for key in ("taskId", "projectId", "nodeId", "sourceId"):
        _string(item.get(key), f"{path}.{key}")
    if "slotId" in item:
        _string(item["slotId"], f"{path}.slotId")


def _list(value: Any, path: str, check: Any) -> None:
    _require(isinstance(value, list), path, "应为数组")
    for index, item in enumerate(value):
        check(item, f"{path}[{index}]")


def _check_metadata(meta: Any, path: str) -> None:
    _require(isinstance(meta, dict), path, "应为对象")
    for key in STRING_FIELDS:
        if key in meta:
            _string(meta[key], f"{path}.{key}")
    for key in NUMBER_FIELDS:
        if key in meta:
            _require(_is_number(meta[key]), f"{path}.{key}", "应为数字")
    for key in BOOL_FIELDS:
        if key in meta:
            _require(isinstance(meta[key], bool), f"{path}.{key}", "应为 true/false")
    for key, allowed in ENUM_FIELDS.items():
        if key in meta:
            _require(
                meta[key] in allowed,
                f"{path}.{key}",
                f"应为 {'/'.join(sorted(allowed))} 之一",
            )
    if "images" in meta:
        _list(meta["images"], f"{path}.images", _check_image)
    if "texts" in meta:
        _list(meta["texts"], f"{path}.texts", _check_text)
    if "references" in meta:
        _list(meta["references"], f"{path}.references", _check_reference)
    if "tasks" in meta:
        _list(meta["tasks"], f"{path}.tasks", _check_task)
    if "attachments" in meta:

        def attachment(item: Any, at: str) -> None:
            _require(isinstance(item, dict), at, "应为对象")
            _string(item.get("slot"), f"{at}.slot")
            _string(item.get("storageKey"), f"{at}.storageKey")

        _list(meta["attachments"], f"{path}.attachments", attachment)
    if "webVideoTask" in meta:
        _require(
            isinstance(meta["webVideoTask"], dict), f"{path}.webVideoTask", "应为对象"
        )


def _check_node(node: Any, path: str) -> None:
    _require(isinstance(node, dict), path, "应为对象")
    for key in ("id", "type", "title"):
        _string(node.get(key), f"{path}.{key}")
    position = node.get("position")
    _require(isinstance(position, dict), f"{path}.position", "应为 {x, y}")
    for key in ("x", "y"):
        _require(_is_number(position.get(key)), f"{path}.position.{key}", "应为数字")
    for key in ("width", "height"):
        value = node.get(key)
        _require(_is_number(value) and value > 0, f"{path}.{key}", "应为大于 0 的数字")
    if "metadata" in node:
        _check_metadata(node["metadata"], f"{path}.metadata")


def _check_connection(item: Any, path: str) -> None:
    _require(isinstance(item, dict), path, "应为对象")
    for key in ("id", "fromNodeId", "toNodeId"):
        _string(item.get(key), f"{path}.{key}")


def check_canvas_document(document: Any, key: str) -> None:
    """格式不对时抛 :class:`DocumentError`。"""
    _require(isinstance(document, dict), "文档", "应为对象")
    _require(document.get("schemaVersion") == 1, "schemaVersion", "应为 1")
    _string(document.get("id"), "id")
    _require(document.get("id") == key, "id", f"应与保存的键一致（{key}）")
    _string(document.get("title"), "title")
    for name in ("createdAt", "updatedAt"):
        _string(document.get(name), name)
    _list(document.get("nodes"), "nodes", _check_node)
    _list(document.get("connections"), "connections", _check_connection)
    if "pluginDomains" in document:
        _require(
            isinstance(document["pluginDomains"], list), "pluginDomains", "应为数组"
        )
