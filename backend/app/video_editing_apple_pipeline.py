"""Apple suite adapter for the existing durable planning and delivery queues.

This engine owns its bundle identity. It never registers fabricated groups in
the preserved 132-group motion catalog and never makes per-frame model calls.
"""

import copy
import hashlib
import json
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from .config import Settings
from .errors import ApiError
from .motion_library import atomic_json, read_json, sha256
from .video_assistance_provider import (
    VideoAssistanceProvider,
    planner_configured,
    planner_endpoint,
)
from .video_editing_contracts import Transcript
from .video_editing_delivery_checkpoint import delivery_file
from .video_editing_editorial_suite import ENGINE as EDITORIAL_ENGINE
from .video_editing_editorial_suite import bundle as editorial_bundle
from .video_editing_materials import verify_material_cards
from .video_editing_pipeline import EditingFailure, decode_av, probe, run
from .video_editing_preview import build_preview
from .video_editing_task_models import (
    EditingArtifactRecord,
    EditingPlanningTaskRecord,
    EditingSourceRecord,
    EditingTaskRecord,
)
from .video_editing_transcript_store import read_transcript_artifact
from .video_planner_policy import (
    json_planning_options,
    normalize_suite_output,
)

TEMPLATE_ID = "apple-minimal-v1"
ENGINE = "apple-minimal-suite"
TEMPLATE_NAME = "科技发布 · 苹果极简"
FONT_IDS = {
    "support": "font-fbecfacdfac33982",
    "main": "font-62383707c086a32f",
    "caption": "font-9c62ceb174d7529a",
    "caption_bold": "font-62383707c086a32f",
}


def suite_engine(snapshot: dict) -> bool:
    return snapshot.get("engine") in {ENGINE, "bihuo-full-suite", EDITORIAL_ENGINE}


def suite_fonts(settings: Settings) -> dict[str, str]:
    root = settings.video_editing_library_dir.resolve()
    assets = {
        row["id"]: row for row in read_json(root / "asset-manifest.json")["assets"]
    }
    result = {}
    for role, asset_id in FONT_IDS.items():
        row = assets[asset_id]
        path = (root / row["path"]).resolve()
        if (
            row.get("kind") != "font"
            or not row["sha256"].startswith(asset_id.removeprefix("font-"))
            or not path.is_relative_to(root)
            or not path.is_file()
            or sha256(path) != row["sha256"]
        ):
            raise ApiError(
                409,
                "EDITING_APPLE_FONT_CHANGED",
                "模板字体暂不可用，请恢复字体文件后重试。",
            )
        result[role] = str(path)
    return result


def suite_bundle(settings: Settings, template_id: str | None = None) -> dict:
    if template_id is not None and template_id != TEMPLATE_ID:
        from .bihuo_suite.registry import bundle_identity as bihuo_bundle_identity

        return bihuo_bundle_identity(template_id)
    from .video_editing_apple_contracts import bundle_identity

    identity = bundle_identity()
    if identity.get("engine") != ENGINE or not identity.get("sha256"):
        raise ValueError("Invalid Apple engine bundle identity")
    fonts = suite_fonts(settings)
    return {
        **identity,
        "font_sha256": {role: sha256(Path(path)) for role, path in fonts.items()},
    }


def assert_bundle(snapshot: dict, settings: Settings) -> None:
    if snapshot.get("engine") == "bihuo-full-suite":
        current = suite_bundle(settings, snapshot["template_id"])
    else:
        current = suite_bundle(settings)
        if snapshot.get("engine") == EDITORIAL_ENGINE:
            current = editorial_bundle(snapshot["template_id"], current)
    if current != snapshot["engine_bundle"]:
        raise ApiError(
            409,
            "EDITING_APPLE_BUNDLE_CHANGED",
            "模板版本已变化，请重新检查素材后继续。",
        )


def suite_card(settings: Settings, workspace_id: str) -> dict | None:
    try:
        bundle = suite_bundle(settings)
        if (
            not Path(__file__)
            .with_name("apple_minimal")
            .joinpath("render.py")
            .is_file()
        ):
            return None
    except (ImportError, OSError, ValueError, KeyError, ApiError):
        return None
    return {
        "id": TEMPLATE_ID,
        "version": bundle["version"],
        "engine": ENGINE,
        "name": TEMPLATE_NAME,
        "category": "科技发布",
        "featured": True,
        "description": "统一的渐白标题、人物让位、资料窗口、要点与结论编排。",
        "visual_features": ["蓝白极简", "双层标题", "人物小窗与素材接力"],
        "material_requirements": [
            "无烧字的9:16竖屏口播",
            "可选：有名称或说明的图片、录屏",
        ],
        "material_mode": "speech",
        "group_ids": [],
        "sampled_group_count": 0,
        "pending_original_group_ids": [],
        "status": "unverified",
        "status_label": "成套模板 · 本期效果待预览",
        "business_review": "pending",
        "example": None,
        "signature_group_ids": [],
        "style_preview": None,
        "capabilities": [
            "title",
            "subtitle",
            "name_card",
            "cover",
            "reference_script",
            "music",
            # The apple body relays named pictures and recordings (人物小窗与
            # 素材接力); the editor greyed material out without this. The
            # catalog adds video_materials itself.
            "images",
        ],
    }


def _request_digest(body: dict) -> str:
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def material_placement(plan: dict, transcript: Transcript, cards: list[dict]) -> dict:
    positions = {token.id: i for i, token in enumerate(transcript.tokens)}
    assets = {card["id"]: card for card in cards}
    assignments = []
    used = set()
    for item in plan.get("materials", []):
        asset = assets[item["asset_id"]]
        first, last = (
            positions[item["first_token_id"]],
            positions[item["last_token_id"]],
        )
        show = transcript.tokens[positions[item["show_at_token_id"]]]
        used.add(item["asset_id"])
        assignments.append(
            {
                "asset_id": item["asset_id"],
                "sha256": asset["sha256"],
                "label": asset["viewed_identity"],
                "description": asset["semantic_use"],
                "first_token_id": item["first_token_id"],
                "last_token_id": item["last_token_id"],
                "spoken_text": "".join(
                    token.text for token in transcript.tokens[first : last + 1]
                ),
                "start_ms": transcript.tokens[first].start_ms,
                "end_ms": transcript.tokens[last].end_ms,
                "show_at_token_id": show.id,
                "show_at_ms": show.end_ms
                if item.get("edge") == "end"
                else show.start_ms,
                "edge": item.get("edge", "start"),
            }
        )
    return {
        "version": "tengli.apple-material-placement/1",
        "planning": "single full-script request before rendering",
        "assignments": assignments,
        "unused_asset_ids": sorted(
            card["id"]
            for card in cards
            if card["kind"] in {"image", "video"} and card["id"] not in used
        ),
    }


def apple_probe(settings: Settings) -> Any:
    """Render-capacity probe with the template fonts; None if fonts are missing
    (the render would then stop on its own font check, as before)."""
    from .video_editing_plan_recovery import apple_capacity_probe

    try:
        return apple_capacity_probe(suite_fonts(settings))
    except (ApiError, OSError, KeyError, ValueError):
        return None


def plan_suite(
    root: Path,
    attempt: Path,
    snapshot: dict,
    transcript: Transcript,
    model: str,
    mode: str,
    settings: Settings,
    provider: Any,
    guard: Callable[..., None],
    prepared_request: dict | None = None,
) -> tuple[str, dict]:
    from .bihuo_suite.kaipai import planning as kaipai_planning
    from .bihuo_suite.kaipai.fonts import style_number
    from .video_editing_apple_contracts import build_request, verify_plan

    assert_bundle(snapshot, settings)
    profile = None
    if snapshot.get("engine") == "bihuo-full-suite":
        from .bihuo_suite.planning import verify_plan
        from .bihuo_suite.registry import definition
        from .bihuo_suite.video_materials import capabilities

        meta = definition(snapshot["template_id"])
        profile = {
            **meta,
            "capabilities": capabilities(meta),
            "engine": snapshot["engine"],
            "version": snapshot["engine_bundle"]["version"],
            "flow": meta["description"],
        }
    if snapshot.get("engine") == EDITORIAL_ENGINE:
        from .video_editing_template_styles import STYLES

        profile = {
            "id": snapshot["template_id"],
            "name": snapshot["template_name"],
            "engine": EDITORIAL_ENGINE,
            "version": snapshot["engine_bundle"]["version"],
            "flow": STYLES[snapshot["template_id"]]["description"],
            "capabilities": ["images"],
        }
    request_options = {"template_profile": profile} if profile is not None else {}
    body, evidence = build_request(
        transcript,
        model,
        snapshot["asset_cards"],
        snapshot.get("creative_options"),
        **request_options,
    )
    from .video_editing_tutorial_plan import augment_request

    body = augment_request(
        body,
        snapshot.get("tutorial_context"),
        snapshot.get("tutorial_shared_plan"),
        adaptive=snapshot.get("adaptive_tutorial_playback", False),
    )
    portrait_id = snapshot.get("template_id")
    portrait = isinstance(portrait_id, str) and style_number(portrait_id) is not None
    bilingual = portrait and kaipai_planning.bilingual(portrait_id)
    if (
        not portrait
        and snapshot.get("material_layout_version")
        and not any(card["kind"] == "image" for card in snapshot["asset_cards"])
    ):
        body["messages"][0]["content"] += (
            "\n本期没有静态配图。正文用真实口播词点组织points，materials留空。"
            "如有教程录屏，只通过tutorial_steps绑定，不占用配图槽。"
        )
    from .video_editing_plan_recovery import keywords_only_request

    if bilingual:
        body = kaipai_planning.augment_request(body)
    else:
        # E1: full-script captions are cut by code; the model only picks keywords.
        body = keywords_only_request(body, transcript)
    if prepared_request is None or "thinking" in prepared_request:
        body = {**body, **json_planning_options(model)}
    if prepared_request is not None:
        if "thinking" not in prepared_request:
            body.pop("thinking", None)
        # Reuse the exact prepared body instead of silently changing model input.
        if body != prepared_request:
            raise ApiError(
                409, "EDITING_PLAN_INPUT_CHANGED", "规划输入已变化，请重新检查素材。"
            )
        body = prepared_request
    evidence = {**evidence, "request_sha256": _request_digest(body)}
    result = {**evidence, "text_status": transcript.text_status}
    if mode == "prepare":
        atomic_json(attempt / "semantic-request.json", body)
        atomic_json(attempt / "semantic-request-evidence.json", evidence)
        return "prepared", result
    if evidence["request_sha256"] != snapshot["expected_request_sha256"]:
        raise ApiError(409, "EDITING_PLAN_INPUT_CHANGED", "规划输入与检查记录不一致。")
    guard("planning")
    folder = root / "provider"
    folder.mkdir(parents=True, exist_ok=True)
    intent, response_path = (
        folder / "semantic-submit-intent.json",
        folder / "semantic-response.json",
    )
    if intent.exists():
        if read_json(intent).get("request_sha256") != evidence["request_sha256"]:
            raise ApiError(
                409, "EDITING_PLAN_INPUT_CHANGED", "已提交请求与本次输入不一致。"
            )
        if not response_path.is_file():
            raise ApiError(
                409, "EDITING_PLAN_ALREADY_SUBMITTED", "模型结果待确认，请勿重复提交。"
            )
        response = read_json(response_path)
    else:
        if not settings.video_editing_planning_enabled or (
            isinstance(provider, VideoAssistanceProvider)
            and not planner_configured(settings)
        ):
            raise ApiError(503, "EDITING_PLANNING_DISABLED", "自动剪辑暂不可用。")
        guard()
        try:
            with intent.open("x", encoding="utf8") as stream:
                json.dump(
                    {**evidence, "gateway": planner_endpoint(settings)},
                    stream,
                    ensure_ascii=False,
                    indent=2,
                )
        except FileExistsError:
            raise ApiError(
                409, "EDITING_PLAN_ALREADY_SUBMITTED", "本次规划已提交，请等待结果。"
            ) from None
        atomic_json(folder / "semantic-request.json", body)
        guard()
        from .video_editing_plan_recovery import lease_heartbeat

        with lease_heartbeat(guard):
            data = provider.request(
                "planner",
                "POST",
                "/v1/chat/completions",
                json=body,
                read_timeout=settings.video_editing_plan_read_timeout_seconds,
            )
        choices = data.get("choices")
        message = (
            choices[0].get("message")
            if isinstance(choices, list) and choices and isinstance(choices[0], dict)
            else None
        )
        content = message.get("content") if isinstance(message, dict) else None
        response = {
            "request_sha256": evidence["request_sha256"],
            "content": content if isinstance(content, str) else None,
            "provider_envelope_valid": isinstance(content, str)
            and bool(content.strip()),
            "model": data.get("model"),
            "usage": data.get("usage"),
            "provider_id": data.get("id"),
            "finish_reason": choices[0].get("finish_reason")
            if isinstance(choices, list) and choices and isinstance(choices[0], dict)
            else None,
            "gateway": planner_endpoint(settings),
            "provider_route": data.get("_polaris_planner_route"),
        }
        atomic_json(response_path, response)
    if response.get("request_sha256") != evidence["request_sha256"]:
        raise ApiError(
            409, "EDITING_PLAN_RESPONSE_MISMATCH", "已保存响应与本次规划不一致。"
        )
    guard()
    from .video_editing_plan_recovery import (
        CAPTION_REQUEST_MARK,
        SuiteContext,
        feedback_request,
        paid_call,
        recover_suite,
    )

    tutorial = None
    tutorial_state: dict[str, Any] = {}

    def preprocess(raw: Any) -> Any:
        # Shared tutorial steps are accepted once, from the first usable answer.
        nonlocal tutorial
        if bilingual and isinstance(raw, dict):
            raw = {
                key: value for key, value in raw.items() if key != "kaipai_translations"
            }
        if snapshot.get("tutorial_context") is None or not isinstance(raw, dict):
            return raw
        if tutorial_state.get("done"):
            raw = dict(raw)
            raw.pop("tutorial_steps", None)
            return raw
        from .video_editing_tutorial_plan import accept_output

        raw, tutorial = accept_output(
            raw,
            snapshot["tutorial_context"],
            transcript,
            settings.video_editing_tasks_dir,
            {"response_sha256": sha256(response_path)},
        )
        atomic_json(folder / "tutorial-plan.json", tutorial)
        tutorial_state["done"] = True
        return raw

    engine = snapshot.get("engine", ENGINE)
    ctx = SuiteContext(
        transcript=transcript,
        cards=snapshot["asset_cards"],
        engine=engine,
        verify=verify_plan,
        normalize=normalize_suite_output,
        mixed_body=engine in {"bihuo-full-suite", EDITORIAL_ENGINE},
        independent_features=engine == "bihuo-full-suite",
        code_captions=CAPTION_REQUEST_MARK in str(body["messages"][0].get("content")),
        probe=apple_probe(settings) if engine == ENGINE else None,
    )

    def retry_call(violations: list, content: Any) -> dict | None:
        if not settings.video_editing_plan_feedback_retry:
            return None
        return paid_call(
            folder,
            "semantic-retry",
            feedback_request(body, content, violations),
            provider,
            gateway=planner_endpoint(settings),
            read_timeout=settings.video_editing_plan_read_timeout_seconds,
            guard=guard,
        )

    plan, recovery = recover_suite(
        response.get("content"),
        ctx,
        retry_call=None if bilingual else retry_call,
        first_usage=response.get("usage"),
        preprocess=preprocess,
    )
    if bilingual:
        kaipai_planning.from_saved_response(response, plan)
    adaptations = recovery.pop("_adaptations", None) or []
    atomic_json(folder / "plan-recovery.json", recovery)
    path = folder / "suite-plan.json"
    atomic_json(path, plan)
    if adaptations:
        atomic_json(
            folder / "semantic-adaptation.json",
            {
                "policy": "recorded-suite-boundaries/1",
                "response_sha256": sha256(response_path),
                "changes": adaptations,
            },
        )
    atomic_json(
        folder / "material-placement.json",
        material_placement(plan, transcript, snapshot["asset_cards"]),
    )
    atomic_json(folder / "semantic-request-evidence.json", evidence)
    atomic_json(
        folder / "semantic-validated.json",
        {
            "engine": snapshot.get("engine", ENGINE),
            "engine_bundle": snapshot["engine_bundle"],
            "request_sha256": evidence["request_sha256"],
            "response_sha256": sha256(response_path),
            "plan_sha256": sha256(path),
            **({"tutorial_plan_sha256": tutorial["sha256"]} if tutorial else {}),
            "validation": "contract_only",
            "semantic_review": "unreviewed",
            "visual_review": "unreviewed",
        },
    )
    result.update(
        suite_plan=plan,
        suite_plan_sha256=sha256(path),
        native_render_state="not_compiled",
        repairs=recovery["repairs"],
        fallback_layout=recovery["fallback_layout"],
        plan_recovery=recovery,
    )
    if tutorial:
        result["tutorial_plan_sha256"] = tutorial["sha256"]
    return "completed", result


def verified_suite(
    session: Session,
    settings: Settings,
    plan_id: str,
    source: EditingSourceRecord,
) -> tuple[EditingPlanningTaskRecord, Transcript, dict[str, dict]]:
    row = session.get(EditingPlanningTaskRecord, plan_id)
    if (
        not row
        or not suite_engine(row.snapshot)
        or row.status != "completed"
        or row.mode != "generate"
        or not row.prepared_task_id
        or (row.workspace_id, row.owner_user_id, row.project_id, row.source_id)
        != (source.workspace_id, source.owner_user_id, source.project_id, source.id)
    ):
        raise ApiError(
            404, "EDITING_SUITE_PLAN_NOT_FOUND", "未找到此口播的完整模板规划。"
        )
    assert_bundle(row.snapshot, settings)
    base = session.get(EditingTaskRecord, row.base_task_id)
    record = session.get(EditingArtifactRecord, row.base_transcript_artifact_id)
    if (
        not base
        or not record
        or record.sha256 != row.base_transcript_sha256
        or base.source_id != source.id
    ):
        raise ApiError(409, "EDITING_PLAN_SOURCE_CHANGED", "口播或规划输入已变化。")
    transcript = read_transcript_artifact(
        record, base, settings.video_editing_tasks_dir
    )
    if (
        transcript.source_sha256 != source.media_sha256
        or sha256(Path(source.media_path)) != source.media_sha256
    ):
        raise ApiError(409, "EDITING_SOURCE_CHANGED", "原片已变化，请重新选择视频。")
    root = (
        settings.video_editing_tasks_dir / "_planning" / row.id / "provider"
    ).resolve()
    path = root / "suite-plan.json"
    receipt = read_json(root / "semantic-validated.json")
    if (
        not path.is_file()
        or sha256(path) != row.result.get("suite_plan_sha256")
        or sha256(path) != receipt.get("plan_sha256")
        or receipt.get("request_sha256") != row.result.get("request_sha256")
        or receipt.get("engine_bundle") != row.snapshot["engine_bundle"]
    ):
        raise ApiError(
            409, "EDITING_PLANNING_PROVENANCE_CHANGED", "无法核对已保存的模板规划。"
        )
    if sha256(root / "semantic-response.json") != receipt.get("response_sha256"):
        raise ApiError(
            409, "EDITING_PLANNING_PROVENANCE_CHANGED", "已保存规划响应发生变化。"
        )
    from .video_editing_apple_contracts import verify_plan

    if row.snapshot.get("engine") == "bihuo-full-suite":
        from .bihuo_suite.planning import verify_plan

    plan = verify_plan(
        read_json(path),
        transcript,
        row.snapshot["asset_cards"],
        allow_mixed_body=row.snapshot.get("engine")
        in {"bihuo-full-suite", EDITORIAL_ENGINE},
    )
    if plan != row.result.get("suite_plan"):
        raise ApiError(
            409, "EDITING_PLANNING_PROVENANCE_CHANGED", "规划内容与校验记录不一致。"
        )
    if row.snapshot.get("tutorial_context") is not None:
        from .video_editing_tutorial_plan import verify_capture

        verify_capture(
            root,
            row.snapshot["tutorial_context"],
            transcript,
            settings,
            row.result,
            receipt,
        )
    assets = verify_material_cards(
        session, settings, source, row.snapshot["asset_cards"], verify_bytes=True
    )
    return row, transcript, assets


def render_suite(
    root: Path,
    snapshot: dict,
    settings: Settings,
    session: Session,
    guard: Callable[..., None],
    stage: Callable[..., None],
) -> tuple[dict, dict]:
    from .video_editing_apple_contracts import compile_render_input

    source = session.get(EditingSourceRecord, snapshot["source_id"])
    if source is None:
        raise EditingFailure("EDITING_SOURCE_CHANGED")
    row, transcript, assets = verified_suite(
        session, settings, snapshot["options"]["suite_plan_id"], source
    )
    plan, frozen = row.result["suite_plan"], dict(row.snapshot)
    source_path, source_sha = source.media_path, source.media_sha256
    original_source_path = Path(source_path)
    tutorial = None
    if ids := snapshot["options"].get("tutorial_material_ids"):
        from .video_editing_tutorial_plan import task_context

        tutorial = task_context(session, settings, source.id, ids, transcript)
    # The source and planning rows above are now frozen in local values. Do not
    # hold a database transaction through preparation, inference and encoding.
    session.rollback()
    compiler = None
    mg_resolved: list[dict] = []
    selected_fonts = None
    source_reframe: dict | None = None
    render_module = "app.apple_minimal.render"
    if frozen.get("engine") == "bihuo-full-suite":
        from .bihuo_suite.kaipai import planning as kaipai_planning
        from .bihuo_suite.planning import compile_render_input as bihuo_compile
        from .bihuo_suite.registry import compile_request, definition, fonts

        # 12-13: the same preparation, encoded ultrafast (see the module).
        from .video_editing_suite_source_fast import prepare as prepare_suite_source

        template_id = frozen["template_id"]
        compile_render_input = partial(
            bihuo_compile,
            template_id=template_id,
            sync_policy=settings.video_editing_sync_policy,
            frame_policy=settings.video_editing_frame_policy,
        )
        selected_fonts = fonts(template_id)
        render_module = "app.video_editing_bihuo_cached_render"
        creative_options = dict(frozen.get("creative_options") or {})
        translations = None
        if kaipai_planning.bilingual(template_id):
            response = (
                settings.video_editing_tasks_dir
                / "_planning"
                / row.id
                / "provider"
                / "semantic-response.json"
            )
            translations = kaipai_planning.from_saved_response(
                read_json(response), plan
            )
        stage("preparing_source", engine=frozen["engine"])
        from .video_editing_suite_prewarm import adopt as adopt_prepared

        # 12-13: the same chain usually ran already while the plan was written.
        prewarmed = adopt_prepared(
            Path(source_path),
            source_sha,
            transcript.duration_ms / 1000,
            root,
            settings,
            guard,
        )
        if prewarmed is not None:
            prepared_path, source_reframe = prewarmed
            source_path = str(prepared_path)
        else:
            source_path = str(
                prepare_suite_source(
                    Path(source_path),
                    transcript.duration_ms / 1000,
                    root,
                    settings,
                    guard,
                )
            )
            from .video_editing_suite_source_hold import hold_tail

            # A lipsync video may end a frame or two before its audio.
            source_path = str(
                hold_tail(
                    Path(source_path),
                    transcript.duration_ms / 1000,
                    root,
                    settings,
                    guard,
                )
            )
        if prewarmed is None and settings.video_editing_frame_policy != "off":
            from .bihuo_suite.reframe import prepare as reframe_source

            # Static face framing for windowed templates (bihuo-reframe/1).
            reframed, source_reframe = reframe_source(
                Path(source_path), root, settings, guard
            )
            source_path = str(reframed)
        if definition(template_id).get("requires_foreground"):
            # 12-13: the matte is made after a dry compile has shown which
            # frames the template reads (often none), see foreground_fast.
            from .video_editing_foreground_fast import FrameProbe

            creative_options["foreground_cache"] = FrameProbe(
                Path(source_path), root / "foreground-probe"
            )

        def compiler(resolved: dict, **kwargs: Any) -> dict:
            # E3: the timed plan sections, for MG card-time avoidance only.
            mg_resolved[:] = [resolved]
            from .bihuo_suite.title_fit import fitted_compiler
            from .bihuo_suite.video_materials import compile_request as compile_media
            from .video_editing_caption_retry import shortening

            kwargs.pop("fonts", None)
            kwargs.pop("music", None)
            # 12-12: captions longer than the bundle draws become consecutive
            # cues. Kept out of registry.py: that file is part of every suite
            # bundle identity, which frozen tasks must still match on retry.
            from .bihuo_suite.caption_capacity import applies, fit_captions
            from .bihuo_suite.registry import fonts as bundle_fonts
            from .bihuo_suite.registry import runtime as bundle_runtime

            if applies(template_id):
                resolved = fit_captions(
                    template_id,
                    bundle_runtime(template_id),
                    resolved,
                    bundle_fonts(template_id),
                )
            if not template_id.startswith("kaipai-"):
                # 12-13: no punctuation in main subtitles. Open-shoot (kaipai)
                # styles split long sentences at the marks first and strip
                # them in their own adapter.
                from .video_editing_bare_captions import bare_captions

                resolved = {**resolved, "captions": bare_captions(resolved["captions"])}
            # 12-13: three bundles draw at most four matched pictures and raise
            # past that, while the planner may place ten.
            from .bihuo_suite.material_capacity import cap_materials

            resolved = cap_materials(template_id, resolved)
            from .video_editing_foreground_fast import FrameProbe

            probe = (kwargs.get("creative_options") or {}).get("foreground_cache")
            if isinstance(probe, FrameProbe):
                from .video_editing_foreground_fast import prepare as prepare_foreground

                try:
                    compile_media(
                        template_id,
                        copy.deepcopy(resolved),
                        shortening(
                            fitted_compiler(
                                compile_request, lambda tid: definition(tid)["bundle"]
                            )
                        ),
                        root=root,
                        settings=settings,
                        guard=guard,
                        **kwargs,
                    )
                    frames: set[int] | None = probe.asked
                except Exception:  # noqa: BLE001 — unknown needs: make every frame
                    frames = None
                if frames is None or frames:
                    stage("preparing_foreground", engine=frozen["engine"])
                kwargs["creative_options"] = {
                    **kwargs["creative_options"],
                    "foreground_cache": prepare_foreground(
                        probe.source,
                        transcript.duration_ms / 1000,
                        settings,
                        guard,
                        frames,
                    ),
                }
            if translations is not None:
                kwargs["creative_options"] = {
                    **kwargs["creative_options"],
                    "kaipai_translations": translations,
                }
            return compile_media(
                template_id,
                resolved,
                # Fit the planned title to this suite's width before compiling;
                # rendering must never fail on title width after paid planning.
                shortening(
                    fitted_compiler(
                        compile_request, lambda tid: definition(tid)["bundle"]
                    )
                ),
                root=root,
                settings=settings,
                guard=guard,
                **kwargs,
            )

    else:
        selected_fonts = suite_fonts(settings)
        creative_options = dict(frozen.get("creative_options") or {})

    if frozen.get("engine") == EDITORIAL_ENGINE:

        def editorial_compiler(resolved: dict, **options: Any) -> dict:
            from .video_editing_bare_captions import bare_captions

            resolved = {**resolved, "captions": bare_captions(resolved["captions"])}
            return {
                "template_id": frozen["template_id"],
                "resolved": resolved,
                "fonts": options["fonts"],
                "source_path": options["source_path"],
                "source_subtitles": frozen["source_subtitles"],
            }

        compiler = editorial_compiler

    config = compile_render_input(
        plan,
        transcript,
        assets,
        source_path,
        selected_fonts,
        creative_options=creative_options,
        music=frozen.get("music", "template"),
        ffmpeg=settings.video_editing_ffmpeg,
        recipe_compiler=compiler,
    )
    session.rollback()
    if frozen.get("engine", ENGINE) == ENGINE and isinstance(
        config.get("captions"), list
    ):
        # 12-13: no punctuation in main subtitles (the apple bundle files stay
        # as frozen; only the compiled render input changes).
        from .video_editing_bare_captions import bare_captions

        config["captions"] = bare_captions(config["captions"])
    if source_reframe is not None and isinstance(config.get("config"), dict):
        config["config"]["source_reframe"] = source_reframe
    if frozen.get("engine") == "bihuo-full-suite":
        # 12-12: a suite without its own picture slot shows the selected
        # materials as picture-in-picture cards after the template render.
        from .video_editing_picture_overlay import suite_request

        if pictures := suite_request(
            frozen["template_id"], transcript, assets, settings
        ):
            config["supplement_pictures"] = pictures
    if frozen.get("engine") in ("bihuo-full-suite", ENGINE) and (
        frozen.get("supplement") or {}
    ).get("mg"):
        # W4: MG cues from the actual transcript, overlaid after the suite render.
        # E3 (11-29): also apple-minimal, through a wrapper outside the frozen
        # apple bundle files so the template identity stays unchanged.
        from .mg.plan import supplement_mg_payload

        if mg := supplement_mg_payload(
            settings, frozen["supplement"]["mg"], transcript
        ):
            if mg_resolved:
                from .mg.windows import card_plan

                mg["card_plan"] = card_plan(mg_resolved[-1])
            config["supplement_mg"] = mg
            if frozen.get("engine") == ENGINE:
                render_module = "app.mg.apple_render"
    config_path = root / "suite-input.json"
    atomic_json(config_path, config)
    atomic_json(root / "suite-plan.json", plan)
    atomic_json(root / "transcript.json", transcript.model_dump(mode="json"))
    stage(
        "rendering",
        engine=frozen.get("engine", ENGINE),
        engine_bundle=frozen["engine_bundle"],
    )
    output = root / "suite-render"
    if frozen.get("engine") == EDITORIAL_ENGINE:
        from .video_editing_editorial_suite import render as render_editorial

        render_editorial(config, output, settings, guard)
    else:
        run(
            [
                settings.video_editing_python,
                "-B",
                "-X",
                "utf8",
                "-m",
                render_module,
                "--input",
                str(config_path),
                "--output",
                str(output),
            ],
            root,
            settings,
            guard,
            "apple_suite_render",
        )
    final = output / "final.mp4"
    receipt = read_json(output / "render-receipt.json")
    if not final.is_file() or receipt.get("final_sha256") != sha256(final):
        raise EditingFailure("EDITING_APPLE_OUTPUT_CHANGED")
    assert_bundle(frozen, settings)
    if sha256(original_source_path) != source_sha:
        raise EditingFailure("EDITING_SOURCE_CHANGED")
    stage("validating")
    decode_av(final, root, settings, guard, "decode_apple_suite")
    info = probe(final, settings)
    video = next(
        stream for stream in info["streams"] if stream["codec_type"] == "video"
    )
    if (video.get("width"), video.get("height")) != (1080, 1920) or video.get(
        "codec_name"
    ) != "h264":
        raise EditingFailure("EDITING_APPLE_OUTPUT_INVALID")
    duration = round(float(video["duration"]) * 1000)
    if abs(duration - transcript.duration_ms) > 80:
        raise EditingFailure("EDITING_APPLE_CLOCK_CHANGED")
    validation = {
        "engine": frozen.get("engine", ENGINE),
        "engine_bundle": frozen["engine_bundle"],
        "input_sha256": sha256(config_path),
        "plan_sha256": sha256(root / "suite-plan.json"),
        "source_sha256": source_sha,
        "sha256": sha256(final),
        "duration_ms": duration,
        "width": video["width"],
        "height": video["height"],
        "decoded": True,
        "visual_review": "unreviewed",
        "listening_review": "unreviewed",
    }
    if receipt.get("supplement_mg"):
        from .mg.windows import note as mg_note

        mg_receipt = receipt["supplement_mg"]
        validation["supplement_mg"] = {
            "status": mg_receipt.get("status"),
            "requested": mg_receipt.get("requested"),
            "applied": len(mg_receipt.get("applied") or []),
            "timing": (mg_receipt.get("timing") or {}).get("status"),
            "free_ms": (mg_receipt.get("timing") or {}).get("free_ms"),
            "note": mg_note(mg_receipt),
        }
    from .video_editing_suite_actions import SUITE_FAMILIES

    bihuo_mix = (
        frozen.get("engine") == "bihuo-full-suite"
        and frozen["template_id"] in SUITE_FAMILIES
    )

    def mix_native_sound(base: Path, clock: dict | None = None) -> Path:
        from .video_editing_suite_sound import enhance_suite_sound

        mixed, audio = enhance_suite_sound(
            base,
            config,
            duration,
            source_sha,
            root / "suite-audio",
            settings,
            guard,
            scan_recordings=clock is None,
            tutorial_clock=clock,
        )
        if mixed != base:
            decode_av(mixed, root, settings, guard, "decode_suite_audio")
        validation.update(sha256=sha256(mixed), template_sound=audio)
        return mixed

    if tutorial is None:
        final = mix_native_sound(final)
    if tutorial is not None:
        from .video_editing_tutorial_render import render_tutorial

        stage("rendering")
        final, tutorial_validation = render_tutorial(
            final,
            original_source_path,
            transcript,
            tutorial[1],
            tutorial[0],
            frozen.get("template_id", TEMPLATE_ID),
            root / "tutorial",
            settings,
            guard,
            mix_native_sound=mix_native_sound,
        )
        validation = {**tutorial_validation, "base_native_validation": validation}
        duration = validation["duration_ms"]
    if bihuo_mix:
        from .video_editing_suite_music import mix_suite_music

        music = mix_suite_music(
            final,
            root / "tutorial/narration.wav"
            if tutorial is not None
            else original_source_path,
            frozen["template_id"],
            frozen.get("music") or "template",
            duration,
            root / "suite-music",
            settings,
            guard,
        )
        if music is not None:
            final, track = music
            decode_av(final, root, settings, guard, "decode_suite_music")
            validation.update(sha256=sha256(final), template_music=track)
    (root / "outputs").mkdir(exist_ok=True)
    stage("building_preview")
    preview, preview_receipt = build_preview(final, root, validation, settings, guard)
    atomic_json(root / "suite-validation.json", validation)
    files = {
        "staged_final": delivery_file(final),
        "preview": delivery_file(preview),
        "preview_receipt": delivery_file(root / "preview-validation.json"),
        "receipt": delivery_file(root / "suite-validation.json"),
        "suite_plan": delivery_file(root / "suite-plan.json"),
        "render_receipt": delivery_file(output / "render-receipt.json"),
        "transcript": delivery_file(root / "transcript.json"),
    }
    if frozen.get("creative_options", {}).get("cover", "auto") != "none":
        poster = root / "outputs/poster.jpg"
        run(
            [
                settings.video_editing_ffmpeg,
                "-v",
                "error",
                "-ss",
                str(min(1.6, duration / 2000)),
                "-i",
                str(final),
                "-frames:v",
                "1",
                "-vf",
                "scale=540:960",
                "-q:v",
                "2",
                "-y",
                str(poster),
            ],
            root,
            settings,
            guard,
            "apple_cover",
        )
        files["poster"] = delivery_file(poster)
    return files, {
        "staged_final": validation,
        "preview": preview_receipt,
        "transcript": {"duration_ms": transcript.duration_ms},
    }
