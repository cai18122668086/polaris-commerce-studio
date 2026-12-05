"""手持讲解用的数据：对标库、场景池、话术库（第一期，合同 v2 第 1 节第 6 条）。

The data files hold fragments of other people's videos, so they are NOT in the
repository. They live in the directory ``ecom_library_dir`` points at (E5's
``export_runtime.py`` writes it): ``benchmarks.json``, ``scene_pool.json``,
``category_defaults.json``, ``script_patterns.json``, ``VERSION.json``.

When the directory, or one file in it, is missing or unreadable, that file falls
back to the small built-in table in ``data/ecom_library/`` (no sample text at
all: no exemplars, generic scenes, a placeholder pattern table marked
``builtin-0``). Each file falls back on its own.

Loaded once per directory (``lru_cache``); change the files → restart the API.
"""

from __future__ import annotations

import json
import logging
import os
import zlib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

BUILTIN_DIR = Path(__file__).parent / "data" / "ecom_library"
ENV_DIR = "POLARIS_ECOM_LIBRARY_DIR"
BUILTIN_VERSION = "builtin-0"
DIMS = ("opening", "structure", "selling", "ending", "persona")
# 手持讲解的范例只取这两种形式（E5 的精简版里两种都有，每条带 format）
HANDHELD_FORMATS = ("画外音讲解", "开箱")
DEFAULT_FORMAT = "画外音讲解"
OTHER = "其他"

GROUPS: dict[str, tuple[str, ...]] = {
    "靠讲": (
        "面部护肤",
        "身体护理",
        "香水香氛",
        "洗护发",
        "保健品",
        "家纺",
        "饮料冲调",
    ),
    "靠用一遍": (
        "3C数码",
        "清洁电器",
        "汽车用品",
        "手机配件",
        "厨房小家电",
        "玩具",
        "生鲜速食",
        "文具办公",
        "箱包配饰",
        "个护电器",
        "厨具餐具",
        "母婴用品",
        "宠物",
        "清洁用品",
        "运动户外",
        "珠宝饰品",
    ),
    "靠穿上身": ("女装", "男装", "鞋靴", "内衣家居服"),
    "常做合集开箱": ("家居日用收纳", "零食", "彩妆", "图书"),
}


def group_of(category: str) -> str:
    """品类组（E5 ``library.group_of``）：决定范例和话术分布从哪一组借。"""
    return next((g for g, cats in GROUPS.items() if category in cats), OTHER)


@dataclass(frozen=True)
class Library:
    benchmarks: tuple[dict[str, Any], ...]
    scene_pool: dict[str, Any]
    category_defaults: dict[str, Any]
    patterns: dict[str, Any]
    # 每个文件实际从哪来：dir = 数据目录，builtin = 仓库内置小表
    sources: dict[str, str]
    version: dict[str, Any]
    # 数据目录（没有就是空串）：各功能自己的话术表（桌拍的 desk_scripts.json）也从这里找
    directory: str = ""

    @property
    def patterns_version(self) -> str:
        """Stored with each script so we can tell which table shaped it."""
        if self.sources.get("script_patterns.json") != "dir":
            return BUILTIN_VERSION
        return f"e5-{self.patterns.get('version')}-{self.patterns.get('generated_at')}"

    @property
    def categories(self) -> list[str]:
        """The categories the scene pool knows (what ``identify`` may answer)."""
        return list(self.scene_pool["categories"])


# ------------------------------------------------------------------ 校验


def _need(condition: bool, name: str, what: str) -> None:
    if not condition:
        raise ValueError(f"{name}: {what}")


def _check_benchmarks(data: Any) -> list[dict[str, Any]]:
    name = "benchmarks.json"
    _need(isinstance(data, list), name, "应是数组")
    rows: list[dict[str, Any]] = []
    for row in data:
        _need(isinstance(row, dict), name, "每条应是对象")
        for key in ("id", "category", "lines"):
            _need(key in row, name, f"缺字段 {key}")
        _need(
            isinstance(row["lines"], list)
            and all(isinstance(line, dict) and "text" in line for line in row["lines"]),
            name,
            f"{row['id']} 的 lines 应是带 text 的数组",
        )
        rows.append(row)
    return rows


def _check_scene_pool(data: Any) -> dict[str, Any]:
    name = "scene_pool.json"
    _need(isinstance(data, dict), name, "应是对象")
    pools, categories = data.get("pools"), data.get("categories")
    _need(isinstance(pools, dict) and bool(pools), name, "缺 pools")
    _need(isinstance(categories, dict) and bool(categories), name, "缺 categories")
    for pool_name, pool in pools.items():
        scenes = pool.get("scenes") if isinstance(pool, dict) else None
        _need(isinstance(scenes, list) and bool(scenes), name, f"{pool_name} 缺 scenes")
        for scene in scenes or []:
            for key in ("key", "name", "prompt"):
                _need(bool(scene.get(key)), name, f"{pool_name} 的场景缺 {key}")
    for category, entry in categories.items():
        _need(entry.get("pool") in pools, name, f"{category} 的 pool 不存在")
        recommended = entry.get("recommended")
        _need(isinstance(recommended, list), name, f"{category} 缺 recommended")
        for item in recommended:
            _need(bool(item.get("key")), name, f"{category} 的 recommended 缺 key")
    _need(OTHER in categories, name, f"缺兜底品类「{OTHER}」")
    return data


def _check_patterns(data: Any) -> dict[str, Any]:
    name = "script_patterns.json"
    _need(isinstance(data, dict), name, "应是对象")
    for dim in DIMS:
        items = data.get(dim)
        _need(isinstance(items, list) and bool(items), name, f"缺维度 {dim}")
        for item in items:
            for key in ("key", "name", "share"):
                _need(key in item, name, f"{dim} 的条目缺 {key}")
    return data


def _check_defaults(data: Any) -> dict[str, Any]:
    _need(isinstance(data, dict), "category_defaults.json", "应是对象")
    return data


_CHECKS: dict[str, Any] = {
    "benchmarks.json": _check_benchmarks,
    "scene_pool.json": _check_scene_pool,
    "category_defaults.json": _check_defaults,
    "script_patterns.json": _check_patterns,
}


def _read(directory: Path | None, name: str) -> tuple[Any, str]:
    """One file: from the data directory when it is there and valid, else built in."""
    if directory is not None:
        path = directory / name
        if path.is_file():
            try:
                return _CHECKS[name](json.loads(path.read_text("utf-8"))), "dir"
            except (OSError, ValueError) as exc:
                logger.warning(
                    "ecom library %s is unusable (%s); using the built-in table",
                    path,
                    exc,
                )
        else:
            logger.warning("ecom library %s is missing; using the built-in table", path)
    # 内置小表坏了是代码问题：直接抛出，不再兜底
    return _CHECKS[name](json.loads((BUILTIN_DIR / name).read_text("utf-8"))), "builtin"


@lru_cache(maxsize=4)
def _load(directory: str) -> Library:
    root = Path(directory) if directory else None
    if root is not None and not root.is_dir():
        logger.warning(
            "ecom library dir %s does not exist; using built-in tables", root
        )
        root = None
    sources: dict[str, str] = {}
    loaded: dict[str, Any] = {}
    for name in _CHECKS:
        loaded[name], sources[name] = _read(root, name)
    version: dict[str, Any] = {}
    version_file = (root or BUILTIN_DIR) / "VERSION.json"
    if version_file.is_file():
        try:
            version = dict(json.loads(version_file.read_text("utf-8")))
        except (OSError, ValueError):
            version = {}
    return Library(
        benchmarks=tuple(loaded["benchmarks.json"]),
        scene_pool=loaded["scene_pool.json"],
        category_defaults=loaded["category_defaults.json"],
        patterns=loaded["script_patterns.json"],
        sources=sources,
        version=version,
        directory=str(root) if root is not None else "",
    )


def library_dir(settings: Any) -> str:
    """Where the data lives: ``settings.ecom_library_dir``, else the env var, else "".

    ``getattr`` because the config field is added by the integrator; until then
    the environment variable alone works.
    """
    value = getattr(settings, "ecom_library_dir", None) or os.environ.get(ENV_DIR)
    return str(value) if value else ""


def load(settings: Any) -> Library:
    return _load(library_dir(settings))


def reset() -> None:
    """Forget what was loaded (tests; after swapping files without a restart)."""
    _load.cache_clear()


# ------------------------------------------------------------------ 查询


def known_category(library: Library, category: str) -> str:
    """The category as the scene pool spells it; anything else is 「其他」."""
    return category if category in library.scene_pool["categories"] else OTHER


def scenes_of(library: Library, category: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """(the category's entry, {scene key: scene}) of the pool it belongs to."""
    entry = library.scene_pool["categories"][known_category(library, category)]
    scenes = {s["key"]: s for s in library.scene_pool["pools"][entry["pool"]]["scenes"]}
    return entry, scenes


def _labels(row: dict[str, Any]) -> dict[str, Any]:
    labels = row.get("labels")
    return labels if isinstance(labels, dict) else {}


def pick(
    library: Library, category: str, fmt: str = DEFAULT_FORMAT, k: int = 3
) -> list[dict[str, Any]]:
    """E5 ``library.pick``：同形式里同品类优先，其次同品类组；A 档、互动强的在前。"""
    group = group_of(category)
    pool = [row for row in library.benchmarks if row.get("format", fmt) == fmt]
    pool.sort(
        key=lambda row: (
            row["category"] != category,
            row.get("group") != group,
            row.get("grade") != "A",
            row.get("hot") != "强",
            -(row.get("like") or 0),
        )
    )
    return pool[:k]


_WEIGHTS = {"opening": 4, "structure": 4, "ending": 2, "persona": 1}


def pick_examples(
    library: Library,
    category: str,
    fmt: str | None,
    combo: dict[str, Any],
    exclude_ids: tuple[str, ...] | list[str] | set[str] = (),
    k: int = 3,
) -> list[dict[str, Any]]:
    """接入点 ②：按选中的话术组合取范例，排除最近用过的样本（E5 ``pick_varied``）。

    命中的条件越多越靠前（开头、结构权重大于结尾、人设）；再同品类、同品类组、
    A 档；同档内按 id 散列轮换，不再永远是点赞最高的那几条。``exclude_ids``
    里的排最后，只在不够 k 条时才用上。``fmt`` 为 None = 手持讲解的两种形式都要。
    样本没有标签（话术库没到、内置小表）时退回 ``pick`` 的排序，但仍然排除用过的。
    每条多一个 ``match``：命中了哪些条件、是不是被迫复用。
    """
    formats = HANDHELD_FORMATS if fmt is None else (fmt,)
    pool = [
        row
        for row in library.benchmarks
        if row.get("format", DEFAULT_FORMAT) in formats
    ]
    if not pool:
        return []
    excluded = set(exclude_ids)
    group = group_of(category)
    wanted = {dim: combo.get(dim) for dim in _WEIGHTS if combo.get(dim)}
    labelled = any(_labels(row) for row in pool)

    def hit(row: dict[str, Any]) -> list[str]:
        labels = _labels(row)
        return [dim for dim, value in wanted.items() if labels.get(dim) == value]

    def key(row: dict[str, Any]) -> tuple[Any, ...]:
        base = (
            row["id"] in excluded,
            -sum(_WEIGHTS[dim] for dim in hit(row)) if labelled else 0,
            row["category"] != category,
            row.get("group") != group,
            row.get("grade") != "A",
        )
        if labelled:
            spread = zlib.crc32(f"{row['id']}-{len(excluded)}".encode()) % 997
            return (*base, spread)
        return (*base, row.get("hot") != "强", -(row.get("like") or 0))

    result = []
    for row in sorted(pool, key=key)[:k]:
        item = dict(row)
        item["match"] = {
            "asked": sorted(wanted),
            "hit": hit(row),
            "reused": row["id"] in excluded,
        }
        result.append(item)
    return result


def pattern_items(library: Library, dim: str) -> list[dict[str, Any]]:
    return list(library.patterns.get(dim) or [])


def group_counts(library: Library, dim: str, group: str) -> dict[str, int]:
    """How often each key of ``dim`` shows up in this category group (may be empty)."""
    table = (library.patterns.get("by_group") or {}).get(dim) or {}
    counts: dict[str, int] = {}
    for item in table.get(group) or []:
        if isinstance(item, list | tuple) and len(item) == 2:
            counts[str(item[0])] = int(item[1])
    return counts
