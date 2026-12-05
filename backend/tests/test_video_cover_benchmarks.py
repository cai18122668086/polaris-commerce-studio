"""负责人 11-29：做封面时可以参考写文案时找到的对标封面（只借风格）。"""

from types import SimpleNamespace

from app import video_cover_benchmarks as bench
from app.video_assistance_models import VideoAssistanceRecord
from app.video_writing_models import VideoScriptLibraryEntry, VideoWritingDocument
from tests.test_video_covers import finished_talk, generate, work_item

pytest_plugins = ["tests.test_video_covers"]


class FakeSession:
    def __init__(self, rows):
        self.rows = rows

    def get(self, model, key):
        return self.rows.get((model, key))


def _rows(owner="u1", ws="w1"):
    entry = SimpleNamespace(
        workspace_id=ws, owner_user_id=owner, run_id="run1", platform="douyin"
    )
    run = SimpleNamespace(
        workspace_id=ws,
        owner_user_id=owner,
        kind="auto_writing",
        result={
            "lanes": {
                "xiaohongshu": {
                    "search_task_id": "s-xhs",
                    "benchmarks": [
                        {
                            "platform_id": "65fb90e800000000120311e5",
                            "reference_id": "d2",
                        }
                    ],
                },
                "douyin": {
                    "search_task_id": "s-dy",
                    "ranked": [
                        {
                            "platform_id": "7212506675486543142",
                            "search_task_id": "s-dy-p2",
                        }
                    ],
                    "benchmarks": [
                        {
                            "platform_id": "7212506675486543142",
                            "reference_id": "d1",
                            "reason": "同品类",
                        },
                        {"platform_id": "7212506675486543142"},
                    ],
                },
            }
        },
    )
    doc = SimpleNamespace(
        workspace_id=ws, body={"source_metrics": {"title": "欧式沙发这样选"}}
    )
    return {
        (VideoScriptLibraryEntry, "lib1"): entry,
        (VideoAssistanceRecord, "run1"): run,
        (VideoWritingDocument, "d1"): doc,
    }


def test_work_item_lists_its_writing_run_benchmarks_own_platform_first():
    rows = bench.item_benchmark_covers(FakeSession(_rows()), "w1", "u1", "lib1")
    assert [(r["platform"], r["search_task_id"], r["platform_id"]) for r in rows] == [
        ("douyin", "s-dy-p2", "7212506675486543142"),
        ("xiaohongshu", "s-xhs", "65fb90e800000000120311e5"),
    ]
    assert rows[0]["title"] == "欧式沙发这样选" and rows[0]["reason"] == "同品类"
    assert (
        bench.item_benchmark_covers(FakeSession(_rows()), "w1", "other", "lib1") == []
    )
    assert bench.item_benchmark_covers(FakeSession(_rows()), "w1", "u1", None) == []


def test_reference_prompt_borrows_style_only():
    text = bench.reference_prompt("配色：暖橙高对比；背景：虚化门店")
    assert "暖橙高对比" in text and "Do not copy any person, face, text, logo" in text
    assert bench.reference_prompt("") == ""


def test_ai_cover_follows_the_picked_benchmark_style(env, clip, monkeypatch, tmp_path):
    client, ws, user, images = env
    cover = tmp_path / "ref.jpg"
    cover.write_bytes(b"jpeg")
    monkeypatch.setattr(
        "app.video_cover_routes.owned_cover_file",
        lambda session, settings, w, u, task, pid: (
            cover if pid == "7212506675486543142" else None
        ),
    )
    monkeypatch.setattr(
        "app.video_cover_routes.cover_style",
        lambda settings, path: "配色：暖橙高对比；背景：虚化门店",
    )
    talk = finished_talk(client, ws, user, clip)
    item = work_item(client, ws, talk)
    ref = {
        "search_task_id": "0643c9a9-a5c0-4950-b043-7b27d0a014aa",
        "platform_id": "7212506675486543142",
    }
    created = generate(client, ws, work_item_id=item["id"], reference_cover=ref)
    assert created.status_code == 200, created.text
    assert len(images.calls) == 1 and "暖橙高对比" in images.calls[0]
    assert "Do not copy any person" in images.calls[0]
    missing = generate(
        client,
        ws,
        work_item_id=item["id"],
        reference_cover={**ref, "platform_id": "1234567890"},
    )
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "VIDEO_COVER_REFERENCE_NOT_FOUND"
    listing = client.get(
        f"/api/v1/video-studio/workspaces/{ws}/work-items/{item['id']}/benchmark-covers"
    )
    assert listing.status_code == 200 and listing.json() == []
