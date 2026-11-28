"""Check project image availability for current automatic Motion templates."""

from typing import Any

from PIL import Image

from .video_editing_browser_clocks import (
    CARD_GROUP,
    FRUIT_LIST_GROUP,
    FRUIT_LIST_HEADER,
    FRUIT_LIST_TEMPLATE_ID,
    LIVE_SPLIT_GROUPS,
    LIVE_SPLIT_TEMPLATE_ID,
    NUMBERED_GROUP,
    fruit_header_fits,
)
from .video_editing_browser_rotation import (
    BROWSER_CARD_GROUPS,
    CIRCULAR_MEDIA_GROUP,
    ROTATION_GROUP,
)
from .video_editing_collage_scene import (
    COLLAGE_GROUP,
    COLLAGE_IMAGES,
    COLLAGE_TEMPLATE_ID,
    collage_image_slots,
    validate_collage_images,
)
from .video_editing_contracts import SemanticPlan, Transcript
from .video_editing_crowd_scene import (
    CROWD_GROUP,
    CROWD_IMAGE_PATHS,
    CROWD_TEMPLATE_ID,
    crowd_image_slots,
    validate_crowd_images,
)
from .video_editing_first_groups import PRODUCT_GROUP_ID
from .video_editing_hypit import HY_PICTURE_TEMPLATE_ID, PICTURE_GROUP
from .video_editing_hypit_strips import (
    DETAIL_CARDS_TEMPLATE_ID,
    PRICE_CARD_GROUP,
    SLANT_BACKGROUND,
    SLANT_GROUP,
)
from .video_editing_judgment import JUDGMENT_GROUP, JUDGMENT_IMAGES
from .video_editing_line_branch import (
    LINE_DIRECTOR_PATH,
    LINE_GROUP,
    LINE_HAND_PATH,
    LINE_PREVIOUS_PATH,
    line_sheet_frames,
    line_sheet_shape,
)
from .video_editing_materials import project_image_digests
from .video_editing_native_content import (
    FILM_FEEDBACK_GROUP,
    FILM_FEEDBACK_TEMPLATE_ID,
    FILM_PHOTOS,
    PACKAGE_GROUP,
    ROLE_CHAIN_GROUP,
    WHY_GROUP,
    WHY_PROP_PATHS,
    film_feedback_cards,
    film_feedback_matches,
    why_prop_shape,
)
from .video_editing_overlay_templates import (
    JUDGMENT_TEMPLATE_ID,
    LINE_TEMPLATE_ID,
    NUMBERED_TEMPLATE_ID,
    PACKAGE_TEMPLATE_ID,
    PICTURE_TEMPLATE_ID,
    ROTATION_TEMPLATE_ID,
    STRIP_CARD_TEMPLATE_ID,
    THREE_ITEM_SCENE_TEMPLATE_ID,
)
from .video_editing_role_scene import (
    ROLE_IMAGES,
    ROLE_TEMPLATE_ID,
    role_action_words,
    validate_role_action_words,
)
from .video_editing_unified_scenes import WHY_TEMPLATE_ID

_IMAGE_GROUPS = {
    PICTURE_TEMPLATE_ID: ((CARD_GROUP, 3),),
    ROTATION_TEMPLATE_ID: ((ROTATION_GROUP, 3),),
    STRIP_CARD_TEMPLATE_ID: tuple((group, 3) for group in BROWSER_CARD_GROUPS),
    THREE_ITEM_SCENE_TEMPLATE_ID: ((CIRCULAR_MEDIA_GROUP, 3), (ROTATION_GROUP, 3)),
    JUDGMENT_TEMPLATE_ID: ((JUDGMENT_GROUP, 2),),
    PACKAGE_TEMPLATE_ID: ((PACKAGE_GROUP, 4),),
    LINE_TEMPLATE_ID: ((LINE_GROUP, 3), (PACKAGE_GROUP, 4)),
    NUMBERED_TEMPLATE_ID: ((NUMBERED_GROUP, 3),),
    LIVE_SPLIT_TEMPLATE_ID: tuple((group, 3) for group in LIVE_SPLIT_GROUPS),
    PRODUCT_GROUP_ID: tuple((group, 3) for group in LIVE_SPLIT_GROUPS),
    FRUIT_LIST_TEMPLATE_ID: ((FRUIT_LIST_GROUP, 4),),
    HY_PICTURE_TEMPLATE_ID: ((SLANT_GROUP, 4), (PICTURE_GROUP, 3)),
    DETAIL_CARDS_TEMPLATE_ID: ((PRICE_CARD_GROUP, 3),),
    WHY_TEMPLATE_ID: ((WHY_GROUP, 2),),
    CROWD_TEMPLATE_ID: ((CROWD_GROUP, len(CROWD_IMAGE_PATHS)),),
    FILM_FEEDBACK_TEMPLATE_ID: ((FILM_FEEDBACK_GROUP, len(FILM_PHOTOS)),),
    COLLAGE_TEMPLATE_ID: ((COLLAGE_GROUP, len(COLLAGE_IMAGES)),),
    ROLE_TEMPLATE_ID: ((ROLE_CHAIN_GROUP, len(ROLE_IMAGES)),),
}
_ADDITIONAL_IMAGE_PATHS = {
    FRUIT_LIST_GROUP: FRUIT_LIST_HEADER,
    SLANT_GROUP: SLANT_BACKGROUND,
}


def has_transparent_pixels(path: str) -> bool:
    try:
        with Image.open(path) as image:
            if "A" not in image.getbands() and "transparency" not in image.info:
                return False
            low, high = image.convert("RGBA").getchannel("A").getextrema()
            return (
                isinstance(low, int)
                and isinstance(high, int)
                and low < 255
                and high > 0
            )
    except (OSError, ValueError):
        return False


def signature_image_minimum(
    template_id: str, signature_group_ids: list[str]
) -> int | None:
    """Fewest distinct product images that make the template's signature
    picture possible (``style_blockers`` refuses the template only when every
    signature group lacks its images). ``None``: no image precondition."""
    specs = dict(_IMAGE_GROUPS.get(template_id, ()))
    if not signature_group_ids or not all(g in specs for g in signature_group_ids):
        return None
    return min(specs[group] for group in signature_group_ids)


def template_image_requirements(
    template: dict | None,
    cards: list[dict],
    material_files: dict[str, dict[str, Any]] | None = None,
    *,
    transcript: Transcript | None = None,
) -> list[dict[str, Any]]:
    if template is None:
        return []
    specs = _IMAGE_GROUPS.get(template["id"], ())
    if not specs:
        return []
    images = project_image_digests(cards)
    files = {
        key: value for key, value in (material_files or {}).items() if key in images
    }
    result = []
    for group_id, count in specs:
        row: dict[str, Any] = {
            "group_id": group_id,
            "required_distinct_images": count,
            "selected_distinct_images": len(set(images.values())),
        }
        if group_id == JUDGMENT_GROUP:
            row["transparent_image_ids"] = [
                image_id
                for image_id, asset in sorted(files.items())
                if has_transparent_pixels(asset["path"])
            ]
        elif group_id == LINE_GROUP:
            row["native_image_slot_ids"] = line_image_slots(files)
        elif group_id == FRUIT_LIST_GROUP:
            row["native_image_slot_ids"] = {
                FRUIT_LIST_HEADER: [
                    image_id
                    for image_id, asset in sorted(files.items())
                    if fruit_header_fits(
                        asset.get("width") or 0, asset.get("height") or 0
                    )
                ]
            }
        elif group_id == WHY_GROUP:
            eligible = []
            for image_id, asset in sorted(files.items()):
                try:
                    with Image.open(asset["path"]) as image:
                        if why_prop_shape(image):
                            eligible.append(image_id)
                except (OSError, ValueError):
                    continue
            row["selected_distinct_images"] = len({images[key] for key in eligible})
            row["native_image_slot_ids"] = dict.fromkeys(WHY_PROP_PATHS, eligible)
        elif group_id == FILM_FEEDBACK_GROUP:
            evidence = film_feedback_cards(cards)
            matches = film_feedback_matches(evidence, transcript) if transcript else {}
            row["feedback_word_matches"] = matches
            row["selected_distinct_images"] = len({images[key] for key in matches})
        elif group_id == ROLE_CHAIN_GROUP and transcript is not None:
            row["role_action_word_matches"] = role_action_words(transcript)
        elif group_id in {CROWD_GROUP, COLLAGE_GROUP}:
            slots = (
                crowd_image_slots(files)
                if group_id == CROWD_GROUP
                else collage_image_slots(files)
            )
            row["native_image_slot_ids"] = slots
            row["selected_distinct_images"] = len(
                {images[key] for candidates in slots.values() for key in candidates}
            )
        result.append(row)
    return result


def line_image_slots(files: dict[str, dict[str, Any]]) -> dict[str, list[str]]:
    slots: dict[str, list[str]] = {
        LINE_PREVIOUS_PATH: [],
        LINE_DIRECTOR_PATH: [],
        LINE_HAND_PATH: [],
    }
    for asset_id, asset in sorted(files.items()):
        try:
            with Image.open(asset["path"]) as image:
                if line_sheet_shape(image):
                    for _ in line_sheet_frames(image):
                        pass
                    slots[LINE_HAND_PATH].append(asset_id)
                    continue
                low, high = image.convert("RGBA").getchannel("A").getextrema()
                if low == 255:
                    slots[LINE_PREVIOUS_PATH].append(asset_id)
                elif isinstance(high, int) and high > 0:
                    slots[LINE_DIRECTOR_PATH].append(asset_id)
        except (OSError, ValueError):
            continue
    return slots


def runtime_payload(runtime: dict) -> dict[str, Any]:
    payload = {
        "version": runtime["version"],
        "unavailable_groups": runtime["unavailable_template_groups"],
    }
    if "project_image_requirements" in runtime:
        payload["project_image_requirements"] = runtime["project_image_requirements"]
    if "presenter_motion_windows" in runtime:
        payload["presenter_motion_windows"] = runtime["presenter_motion_windows"]
    if "azl_panel_windows" in runtime:
        payload["azl_panel_windows"] = runtime["azl_panel_windows"]
    if "chenxi_broll_windows" in runtime:
        payload["chenxi_broll_windows"] = runtime["chenxi_broll_windows"]
    if "yy6_scene_inputs" in runtime:
        payload["yy6_scene_inputs"] = runtime["yy6_scene_inputs"]
    if "template_style" in runtime:
        payload["template_style"] = runtime["template_style"]
    return payload


def validate_template_images(
    plan: SemanticPlan, runtime: dict | None, cards: list[dict]
) -> None:
    requirements = {
        row["group_id"]: row
        for row in (runtime or {}).get("project_image_requirements", [])
    }
    if not requirements:
        return
    images = project_image_digests(cards)
    for beat in plan.beats:
        requirement = requirements.get(beat.group_id)
        if requirement is None:
            continue
        required_images = requirement["required_distinct_images"]
        if requirement["selected_distinct_images"] < required_images:
            raise ValueError("Selected template group lacks distinct project images")
        if (
            beat.group_id == ROLE_CHAIN_GROUP
            and "role_action_word_matches" in requirement
        ):
            validate_role_action_words(beat, requirement["role_action_word_matches"])
        if beat.group_id == LINE_GROUP:
            media = {anchor.path: anchor.asset_id for anchor in beat.native_media}
            slots = requirement["native_image_slot_ids"]
            if any(
                media.get(path) not in candidates for path, candidates in slots.items()
            ):
                raise ValueError(
                    "Line scene needs its selected art, frame sheet and previous still"
                )
            continue
        if beat.group_id == WHY_GROUP:
            media = {anchor.path: anchor.asset_id for anchor in beat.native_media}
            slots = requirement["native_image_slot_ids"]
            if (
                any(media.get(path) not in slots[path] for path in WHY_PROP_PATHS)
                or len({images[media[path]] for path in WHY_PROP_PATHS}) != 2
            ):
                raise ValueError(
                    "Question relay needs two distinct verified alpha props"
                )
            continue
        if beat.group_id == CROWD_GROUP:
            validate_crowd_images(
                {anchor.path: anchor.asset_id for anchor in beat.native_media},
                images,
                requirement["native_image_slot_ids"],
            )
            continue
        if beat.group_id == COLLAGE_GROUP:
            validate_collage_images(
                {anchor.path: anchor.asset_id for anchor in beat.native_media},
                images,
                requirement["native_image_slot_ids"],
            )
            continue
        if beat.group_id == FILM_FEEDBACK_GROUP and any(
            len(item.asset_ids) != 1
            or item.asset_ids[0] not in requirement["feedback_word_matches"]
            for item in beat.relation_items
        ):
            raise ValueError(
                "Film items need selected evidence with a measured spoken label"
            )
        bound = [
            images.get(item.asset_ids[0])
            for item in beat.relation_items
            if len(item.asset_ids) == 1
        ]
        required_items = required_images
        if extra_path := _ADDITIONAL_IMAGE_PATHS.get(beat.group_id):
            extra_id = next(
                (
                    anchor.asset_id
                    for anchor in beat.native_media
                    if anchor.path == extra_path
                ),
                "",
            )
            if (
                beat.group_id == FRUIT_LIST_GROUP
                and extra_id
                not in requirement["native_image_slot_ids"][FRUIT_LIST_HEADER]
            ):
                raise ValueError("Fruit list needs a full-sized project header")
            bound.append(images.get(extra_id))
            required_items -= 1
        if (
            len(beat.relation_items) != required_items
            or len(bound) != required_images
            or None in bound
            or len(set(bound)) != len(bound)
        ):
            raise ValueError("Each spoken card item needs its own project image")
        if "transparent_image_ids" in requirement:
            media = {anchor.path: anchor.asset_id for anchor in beat.native_media}
            if (
                media.get(JUDGMENT_IMAGES[0])
                not in requirement["transparent_image_ids"]
            ):
                raise ValueError("The upper judgment image needs real transparency")
