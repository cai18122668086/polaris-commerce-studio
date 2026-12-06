"""手持讲解 · E3-C：一键生成的编排（预扣、配音、首帧、视频、合成、失败和重启）。

模拟通道 + 文字模型打桩；配音、合成、扣费用 E1 的真实现（合成真跑 ffmpeg）。
"""

import re
from datetime import timedelta

import pytest
from sqlalchemy import select

from app import ecom_talk_flow as flow
from app import ecom_talk_usage as usage
from app import ecom_video_provider as provider
from app import gen_project_billing, gen_voice
from app.ecom_video_engine import EcomVideoEngine
from app.ecom_video_models import EcomVideoProjectRecord, EcomVideoShotRecord
from app.models import CreditReservationRecord
from tests.test_ecom_talk_script import create, talk  # noqa: F401
from tests.test_ecom_video_scenarios import FFMPEG
from tests.test_gen_project_billing import account, set_balance

pytestmark = pytest.mark.skipif(not FFMPEG, reason="needs ffmpeg")

START = 100_000


def get(client, root, project_id):
    return client.get(root + f"/projects/{project_id}").json()


def scripted(client, root, **form):
    """A talk project whose script is written (the stub writes it at once)."""
    project = create(client, root, **form).json()
    return get(client, root, project["id"])


def all_holds(app):
    with app.state.session_factory() as session:
        rows = session.scalars(
            select(CreditReservationRecord).order_by(CreditReservationRecord.created_at)
        )
        return [
            (r.owner_type, r.charge_action, r.status, r.reserved_credits) for r in rows
        ]


def live(app):
    return [item for item in all_holds(app) if item[2] == "active"]


def run_clips(app, monkeypatch, project_id, fail=()):
    """Let the clip engine finish every queued clip; positions in ``fail`` fail."""
    engine = EcomVideoEngine(app.state.session_factory, app.state.settings)
    with app.state.session_factory() as session:
        shots = flow._ordered(session, project_id)
        queued = [(s.id, s.position) for s in shots if s.video_status == "running"]
    for shot_id, position in queued:
        state = "failed" if position in fail else "done"
        monkeypatch.setattr(
            provider, "video_result", lambda *a, _s=state, **k: provider.VideoState(_s)
        )
        engine.step(shot_id)  # 提交
        engine.step(shot_id)  # 查询 → 下载 / 失败 → 编排的 advance


def clip_prices(app, project_id):
    """What each shot's clip costs at the length it is really submitted with."""
    with app.state.session_factory() as session:
        return [
            flow._video_price(str(shot.video_model), int(shot.seconds))
            for shot in flow._ordered(session, project_id)
        ]


def saved(app, project_id, quote):
    """报价按字数估的档位算；配音出来后按真实时长取档位，省下的这部分退回。"""
    return quote["parts"]["videos"] - sum(clip_prices(app, project_id))


def produce(client, root, project_id):
    return client.post(root + f"/projects/{project_id}/produce")


def test_quote_adds_up_the_voice_frames_and_clips(talk):  # noqa: F811
    client, root, *_ = talk
    project = scripted(client, root)
    quote = client.get(root + f"/projects/{project['id']}/quote").json()
    assert set(quote) == {"credits", "parts", "lip"} and quote["lip"] is None
    assert set(quote["parts"]) == {"voice", "images", "videos", "lip"}
    assert quote["parts"]["lip"] == 0  # 只有口播带货有口型精修
    assert quote["parts"]["voice"] > 0 and quote["parts"]["images"] > 0
    assert quote["credits"] == sum(quote["parts"].values())
    # 每镜 40 字 ≈ 8.1 秒 → 10 秒档 × 4
    per_clip = quote["parts"]["videos"] / 4
    assert per_clip == int(per_clip) and per_clip > 0


def test_produce_runs_to_the_finished_film_without_any_further_action(
    talk,  # noqa: F811
    monkeypatch,
):
    client, root, app, writer = talk
    project = scripted(client, root)
    pid = project["id"]
    quote = client.get(root + f"/projects/{pid}/quote").json()
    calls = len(writer.calls)
    started = produce(client, root, pid)
    assert started.status_code == 200, started.text
    body = started.json()
    # 配音、4 张首帧都已做完（测试里后台任务立刻执行），4 个片段在排队
    assert body["produce"]["stage"] == "videos" and body["produce"]["error"] is None
    assert body["produce"]["started_at"] and body["produce"]["typical_seconds"]
    assert [s["image_status"] for s in body["shots"]] == ["ready"] * 4
    assert [s["video_status"] for s in body["shots"]] == ["running"] * 4
    # 每镜提交的秒数按真实配音时长取最小档位（不是按字数估的 10 秒），不短于配音
    seconds = [s["seconds"] for s in body["shots"]]
    with app.state.session_factory() as session:
        record = session.get(EcomVideoProjectRecord, pid)
        needs = [spec["need"] for spec in record.analysis["script"]["shots"]]
        model = record.settings["video_model"]
    assert seconds == [
        provider.seconds_at_least(model, need + flow.CLIP_MARGIN) for need in needs
    ]
    assert all(need < value for need, value in zip(needs, seconds, strict=True))
    assert sum(seconds) < 40 and max(seconds) <= 10
    assert saved(app, pid, quote) > 0
    assert all(line["start"] is not None for line in body["script"]["lines"])
    assert body["script"]["lines"][0]["start"] == 0
    # 预扣一次下完：配音已结算，首帧已结算，片段还挂着（已按真实档位改小，多的退了）
    assert account(app, root) == (
        START - quote["parts"]["voice"] - quote["parts"]["images"],
        sum(clip_prices(app, pid)),
    )
    assert len([hold for hold in live(app) if hold[1] == "gen_video"]) == 4
    # 提示词里的动作时间不超过提交的秒数
    for shot in body["shots"]:
        ends = [int(end) for end in re.findall(r"–(\d+) 秒：", shot["video_prompt"])]
        assert ends and max(ends) <= shot["seconds"]
    # 第 2 镜起带第 1 镜首帧做参考
    assert body["shots"][1]["image_prompt"].startswith(flow.scripts.FOLLOW)
    assert not body["shots"][0]["image_prompt"].startswith(flow.scripts.FOLLOW)
    # 视频提示词按配音时间写
    assert "0–" in body["shots"][0]["video_prompt"]
    assert "第 0 秒手就已经在动" in body["shots"][0]["video_prompt"]
    # 生成中不能改稿、不能再点生成
    assert produce(client, root, pid).status_code == 409
    line = root + f"/projects/{pid}/script/lines/0"
    assert client.patch(line, json={"text": "改一句"}).status_code == 409

    run_clips(app, monkeypatch, pid)
    done = get(client, root, pid)
    assert done["produce"]["stage"] == "ready", done["produce"]
    assert done["final_status"] == "ready" and done["final_file"]
    assert [s["video_status"] for s in done["shots"]] == ["ready"] * 4
    assert account(app, root) == (START - quote["credits"] + saved(app, pid, quote), 0)
    assert live(app) == []
    assert len(writer.calls) == calls  # 生成阶段不再调文字模型
    film = client.get(root + f"/projects/{pid}/files/" + done["final_file"])
    assert film.status_code == 200 and len(film.content) > 10_000
    # 尺子记在项目里，不返回前端
    with app.state.session_factory() as session:
        record = session.get(EcomVideoProjectRecord, pid)
        ruler = record.analysis["ruler"]
        track = record.analysis["script"]["voice_track"]
    assert "ruler" not in done and "ruler" not in (done["script"] or {})
    assert ruler["total"] == 8 and ruler["program"]["shots"] == 4
    assert ruler["checks"]["时长与目标相差不超过 3 秒"]
    assert ruler["checks"]["0.5 秒内开口"] and ruler["checks"]["3 秒内说出商品"]
    assert ruler["checks"]["至少两种景别且相邻不同"]
    assert ruler["checks"]["合成时没有补帧"]
    assert abs(ruler["program"]["duration"] - track["total"]) <= 0.15
    # 已经好了：再点生成没有可做的
    assert produce(client, root, pid).status_code == 409
    # 已出片的项目不能再改稿、重写
    assert client.patch(line, json={"text": "改一句"}).status_code == 409
    rewrite = client.post(root + f"/projects/{pid}/script", json={"change": "rewrite"})
    assert rewrite.status_code == 409


def test_short_balance_is_402_and_nothing_is_held_or_started(talk):  # noqa: F811
    client, root, app, _ = talk
    project = scripted(client, root)
    pid = project["id"]
    quote = client.get(root + f"/projects/{pid}/quote").json()
    set_balance(app, root, quote["credits"] - 1)
    refused = produce(client, root, pid)
    assert refused.status_code == 402, refused.text
    error = refused.json()["error"]
    assert error["code"] == "GEN_CREDITS_INSUFFICIENT"
    assert str(quote["credits"]) in error["message"]  # 提示的是总额
    assert account(app, root) == (quote["credits"] - 1, 0)
    assert all_holds(app) == []
    after = get(client, root, pid)
    assert after["produce"]["stage"] == "idle"
    assert {s["image_status"] for s in after["shots"]} == {"idle"}
    assert all(line["start"] is None for line in after["script"]["lines"])
    # 充够了再点就能走
    set_balance(app, root, quote["credits"])
    assert produce(client, root, pid).status_code == 200


def test_one_failed_clip_only_costs_that_shot_and_can_be_retried(
    talk,  # noqa: F811
    monkeypatch,
):
    client, root, app, _ = talk
    project = scripted(client, root)
    pid = project["id"]
    quote = client.get(root + f"/projects/{pid}/quote").json()
    assert produce(client, root, pid).status_code == 200
    run_clips(app, monkeypatch, pid, fail={2})
    failed = get(client, root, pid)
    assert [s["video_status"] for s in failed["shots"]] == [
        "ready",
        "ready",
        "failed",
        "ready",
    ]
    assert failed["produce"]["stage"] == "failed"
    assert "第 3 个镜头的视频没有生成成功" in failed["produce"]["error"]
    assert failed["produce"]["failed_stage"] == "videos"
    assert failed["final_status"] == "idle"
    # 只退这一镜
    per_clip = clip_prices(app, pid)[2]
    assert account(app, root) == (
        START - quote["credits"] + saved(app, pid, quote) + per_clip,
        0,
    )
    assert live(app) == []
    # 单独重试这一镜（沿用旧的单镜接口）：好了以后自动合成
    shot = failed["shots"][2]["id"]
    retry = client.post(root + f"/projects/{pid}/shots/{shot}/video")
    assert retry.status_code == 200, retry.text
    assert retry.json()["produce"]["stage"] == "videos"
    run_clips(app, monkeypatch, pid)
    done = get(client, root, pid)
    assert done["produce"]["stage"] == "ready" and done["final_status"] == "ready"
    assert account(app, root) == (START - quote["credits"] + saved(app, pid, quote), 0)


def test_failed_frame_of_a_later_shot_only_stops_that_shot(talk, monkeypatch):  # noqa: F811
    client, root, app, _ = talk
    project = scripted(client, root)
    pid = project["id"]
    quote = client.get(root + f"/projects/{pid}/quote").json()
    per_image = quote["parts"]["images"] // 4
    with app.state.session_factory() as session:
        shot = session.get(EcomVideoShotRecord, project["shots"][1]["id"])
        shot.image_prompt += flow.MOCK_FAIL
        session.commit()
    assert produce(client, root, pid).status_code == 200
    run_clips(app, monkeypatch, pid)
    failed = get(client, root, pid)
    assert [s["image_status"] for s in failed["shots"]] == [
        "ready",
        "failed",
        "ready",
        "ready",
    ]
    assert [s["video_status"] for s in failed["shots"]] == [
        "ready",
        "idle",
        "ready",
        "ready",
    ]
    assert failed["produce"]["stage"] == "failed"
    assert "第 2 个镜头的首帧图没有生成成功" in failed["produce"]["error"]
    assert failed["produce"]["failed_stage"] == "frames"
    per_clip = clip_prices(app, pid)[1]
    assert account(app, root) == (
        START - quote["credits"] + saved(app, pid, quote) + per_image + per_clip,
        0,
    )
    # 「重出画面」：首帧 → 这一镜的视频 → 成片，全自动
    with app.state.session_factory() as session:
        shot = session.get(EcomVideoShotRecord, project["shots"][1]["id"])
        shot.image_prompt = shot.image_prompt.replace(flow.MOCK_FAIL, "")
        session.commit()
    redo = client.post(
        root + f"/projects/{pid}/shots/{project['shots'][1]['id']}/image"
    )
    assert redo.status_code == 200, redo.text
    assert redo.json()["shots"][1]["video_status"] == "running"
    run_clips(app, monkeypatch, pid)
    done = get(client, root, pid)
    assert done["produce"]["stage"] == "ready"
    assert account(app, root) == (START - quote["credits"] + saved(app, pid, quote), 0)


@pytest.mark.parametrize("via", ["produce", "shot"])
def test_failed_first_frame_stops_the_stage_and_refunds_the_rest(
    talk,  # noqa: F811
    monkeypatch,
    via,
):
    client, root, app, _ = talk
    project = scripted(client, root)
    pid = project["id"]
    quote = client.get(root + f"/projects/{pid}/quote").json()
    first = project["shots"][0]["id"]
    with app.state.session_factory() as session:
        session.get(EcomVideoShotRecord, first).image_prompt += flow.MOCK_FAIL
        session.commit()
    body = produce(client, root, pid).json()
    assert body["produce"]["stage"] == "failed"
    assert "第 1 个镜头的首帧图没有生成成功" in body["produce"]["error"]
    # 提示和实际一致：退的是首帧图和视频，配音照常扣；不说「积分已退回」
    assert "首帧图和视频的积分已退回" in body["produce"]["error"]
    assert "不再扣配音" in body["produce"]["error"]
    assert [s["image_status"] for s in body["shots"]] == ["failed"] + ["idle"] * 3
    assert {s["video_status"] for s in body["shots"]} == {"idle"}
    # 只花了配音；其余全部退回
    assert account(app, root) == (START - quote["parts"]["voice"], 0)
    assert live(app) == []
    # 「重新生成」：补齐缺的，配音不再配、不再扣
    with app.state.session_factory() as session:
        shot = session.get(EcomVideoShotRecord, first)
        shot.image_prompt = shot.image_prompt.replace(flow.MOCK_FAIL, "")
        session.commit()
    again = client.get(root + f"/projects/{pid}/quote").json()
    assert again["parts"]["voice"] == 0
    # 配音已经有了：片段按真实配音时长的档位报价，比第一次按字数估的少
    assert again["credits"] == (
        quote["credits"] - quote["parts"]["voice"] - saved(app, pid, quote)
    )
    if via == "produce":
        assert produce(client, root, pid).status_code == 200
    else:  # 在第 1 镜上点重试：一样把其余镜头接着做完
        redo = client.post(root + f"/projects/{pid}/shots/{first}/image")
        assert redo.status_code == 200, redo.text
    run_clips(app, monkeypatch, pid)
    done = get(client, root, pid)
    assert done["produce"]["stage"] == "ready"
    assert account(app, root) == (START - quote["credits"] + saved(app, pid, quote), 0)


def test_voice_that_does_not_fit_refunds_everything(talk, monkeypatch):  # noqa: F811
    client, root, app, _ = talk
    project = scripted(client, root)
    pid = project["id"]

    def unfit(*_args, **_kwargs):
        raise provider.EcomVideoError(
            "ECOM_TALK_VOICE_FIT", "第 1 镜配音 10.4 秒，最多 9.7 秒。"
        )

    monkeypatch.setattr(gen_voice, "speak_lines", unfit)
    body = produce(client, root, pid).json()
    assert body["produce"]["stage"] == "failed"
    assert (
        body["produce"]["error"] == "第 1 镜配音 10.4 秒，最多 9.7 秒。积分已全部退回。"
    )
    assert body["produce"]["failed_stage"] == "voice"
    assert {s["image_status"] for s in body["shots"]} == {"idle"}
    assert account(app, root) == (START, 0) and live(app) == []
    # 配音没成：稿子还能改，改完再点生成
    line = root + f"/projects/{pid}/script/lines/0"
    assert client.patch(line, json={"text": "杯子改短一点"}).status_code == 200
    monkeypatch.undo()


def test_lines_too_long_for_the_longest_clip_are_refused_before_any_hold(
    talk,  # noqa: F811
):
    client, root, app, _ = talk
    project = scripted(client, root)
    pid = project["id"]
    for index in (2, 3):
        url = root + f"/projects/{pid}/script/lines/{index}"
        assert client.patch(url, json={"text": "长" * 40}).status_code == 200
    refused = produce(client, root, pid)
    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == "ECOM_TALK_LINES_TOO_LONG"
    assert "第 2 个镜头" in refused.json()["error"]["message"]
    assert all_holds(app) == [] and account(app, root) == (START, 0)


def test_a_restarted_process_picks_the_project_up_where_it_stopped(
    talk,  # noqa: F811
    monkeypatch,
):
    client, root, app, _ = talk
    project = scripted(client, root)
    pid = project["id"]
    quote = client.get(root + f"/projects/{pid}/quote").json()
    factory, settings = app.state.session_factory, app.state.settings
    dropped = []
    # 进程在配音刚被领走时死掉：任务没有执行
    monkeypatch.setattr(flow, "submit", lambda job, *args: dropped.append(job.__name__))
    body = produce(client, root, pid).json()
    # 配音和第 1 镜首帧是同时发起的
    assert dropped == ["run_voice", "run_frame"]
    assert body["produce"]["stage"] == "voice"
    assert account(app, root) == (START, quote["credits"])
    # 兜底扫描：租约没到不重复发起，预扣也不动
    flow.sweep(factory, settings)
    assert dropped == ["run_voice", "run_frame"]
    gen_project_billing.sweep(factory, settings)
    assert account(app, root) == (START, quote["credits"])
    # 新进程：租约过期后由 sweep 接手配音
    monkeypatch.setattr(flow, "VOICE_LEASE", timedelta(0))
    flow.sweep(factory, settings)
    assert dropped == ["run_voice", "run_frame", "run_voice"]
    # 这次配音做完了；第 1 镜首帧早先被领走后进程死掉了，租约内不重复发起
    flow._run_voice(factory, settings, pid)
    flow.advance(factory, settings, pid)
    assert dropped == ["run_voice", "run_frame", "run_voice"]
    assert get(client, root, pid)["produce"]["stage"] == "frames"
    flow.sweep(factory, settings)
    assert dropped.count("run_frame") == 1  # 租约内不重复
    monkeypatch.setattr(flow, "FRAME_LEASE", timedelta(0))
    monkeypatch.setattr(flow, "submit", lambda job, *args: job(*args))
    flow.sweep(factory, settings)  # 接手：4 张首帧出完，片段排队
    body = get(client, root, pid)
    assert [s["image_status"] for s in body["shots"]] == ["ready"] * 4
    assert [s["video_status"] for s in body["shots"]] == ["running"] * 4
    # 片段由引擎自己续（它本来就能跨重启）；最后一镜好了之后合成被领走时又死掉
    monkeypatch.setattr(flow, "submit", lambda job, *args: dropped.append(job.__name__))
    run_clips(app, monkeypatch, pid)
    assert dropped[-1] == "run_talk_compose"
    assert get(client, root, pid)["produce"]["stage"] == "compose"
    flow.sweep(factory, settings)
    assert dropped.count("run_talk_compose") == 1
    monkeypatch.setattr(flow, "COMPOSE_LEASE", timedelta(0))
    monkeypatch.setattr(flow, "submit", lambda job, *args: job(*args))
    flow.sweep(factory, settings)
    done = get(client, root, pid)
    assert done["produce"]["stage"] == "ready" and done["final_status"] == "ready"
    assert account(app, root) == (START - quote["credits"] + saved(app, pid, quote), 0)
    # 做完以后 sweep 和 advance 随便调都不再动它
    flow.sweep(factory, settings)
    flow.advance(factory, settings, pid)
    assert get(client, root, pid)["final_file"] == done["final_file"]


def test_advance_and_sweep_never_raise(talk):  # noqa: F811
    _client, _root, app, _ = talk
    factory, settings = app.state.session_factory, app.state.settings
    flow.advance(factory, settings, "no-such-project")
    flow.sweep(factory, settings)

    def broken():
        raise RuntimeError("database is gone")

    flow.advance(broken, settings, "x")  # type: ignore[arg-type]
    flow.sweep(broken, settings)  # type: ignore[arg-type]


def finished(client, root, app, monkeypatch):
    project = scripted(client, root)
    assert produce(client, root, project["id"]).status_code == 200
    run_clips(app, monkeypatch, project["id"])
    done = get(client, root, project["id"])
    assert done["produce"]["stage"] == "ready"
    return done


def test_subtitles_switch_recomposes_for_free(talk, monkeypatch):  # noqa: F811
    client, root, app, _ = talk
    done = finished(client, root, app, monkeypatch)
    balance = account(app, root)
    url = root + f"/projects/{done['id']}/talk"
    off = client.patch(url, json={"subtitles": False})
    assert off.status_code == 200, off.text
    body = off.json()
    assert body["script"]["subtitles"] is False
    assert body["final_status"] == "ready" and body["final_file"] != done["final_file"]
    assert [s["video_file"] for s in body["shots"]] == [
        s["video_file"] for s in done["shots"]
    ]
    assert account(app, root) == balance


def test_changing_the_voice_revoices_and_recomposes_without_new_clips(
    talk,  # noqa: F811
    monkeypatch,
):
    client, root, app, _ = talk
    done = finished(client, root, app, monkeypatch)
    balance, _reserved = account(app, root)
    quote_voice = flow.voice_price(done["script"]["chars"])
    url = root + f"/projects/{done['id']}/talk"
    other = flow.VOICE_IDS[2]
    changed = client.patch(url, json={"voice": other})
    assert changed.status_code == 200, changed.text
    body = changed.json()
    assert body["script"]["voice"] == other and body["produce"]["stage"] == "ready"
    assert body["final_file"] != done["final_file"]
    assert [s["video_file"] for s in body["shots"]] == [
        s["video_file"] for s in done["shots"]
    ]
    assert account(app, root) == (balance - quote_voice, 0)

    # 新音色放不进现有镜头：换回原来的，成片不动，配音的钱退回
    def unfit(*_args, **_kwargs):
        raise provider.EcomVideoError("ECOM_TALK_VOICE_FIT", "这个音色语速偏慢。")

    monkeypatch.setattr(gen_voice, "speak_lines", unfit)
    back = client.patch(url, json={"voice": flow.VOICE_IDS[1]}).json()
    assert back["script"]["voice"] == other
    assert back["final_file"] == body["final_file"] and back["final_status"] == "ready"
    assert "换音色没有成功" in back["produce"]["error"]
    assert back["produce"]["stage"] == "ready"
    assert account(app, root) == (balance - quote_voice, 0)
    assert client.patch(url, json={"voice": "nope"}).status_code == 422


def test_voice_and_subtitles_before_producing_are_just_stored(talk):  # noqa: F811
    client, root, app, _ = talk
    project = scripted(client, root)
    url = root + f"/projects/{project['id']}/talk"
    body = client.patch(
        url, json={"voice": flow.VOICE_IDS[1], "subtitles": False}
    ).json()
    assert body["script"]["voice"] == flow.VOICE_IDS[1]
    assert body["script"]["subtitles"] is False
    assert body["produce"]["stage"] == "idle" and all_holds(app) == []


def test_redoing_a_frame_after_the_film_remakes_that_clip_and_the_film(
    talk,  # noqa: F811
    monkeypatch,
):
    client, root, app, _ = talk
    done = finished(client, root, app, monkeypatch)
    balance, _ = account(app, root)
    shot = done["shots"][3]
    # 页面确认框里写的积分 = 这次重出实际预扣的积分
    assert shot["image_credits"] > 0 and shot["video_credits"] > 0
    redo = client.post(root + f"/projects/{done['id']}/shots/{shot['id']}/image")
    assert redo.status_code == 200, redo.text
    body = redo.json()
    # 首帧当场出完已结算（余额减少），视频还在预扣里：两项合起来就是确认框里的数
    after, held = account(app, root)
    assert (balance - after) + held == shot["image_credits"] + shot["video_credits"]
    assert body["shots"][3]["image_file"] != shot["image_file"]
    assert body["shots"][3]["video_status"] == "running"
    assert body["produce"]["stage"] == "videos"
    assert body["produce"]["started_at"] > done["produce"]["started_at"]
    assert body["final_file"] == done["final_file"]  # 重做期间保留上一版成片
    run_clips(app, monkeypatch, done["id"])
    again = get(client, root, done["id"])
    assert again["produce"]["stage"] == "ready"
    assert again["final_file"] != done["final_file"]
    assert again["shots"][3]["video_file"] != shot["video_file"]
    assert [s["video_file"] for s in again["shots"][:3]] == [
        s["video_file"] for s in done["shots"][:3]
    ]
    # 只多花一张首帧和一个片段
    with app.state.session_factory() as session:
        rows = [
            r.settled_credits
            for r in session.scalars(
                select(CreditReservationRecord).where(
                    CreditReservationRecord.owner_id == shot["id"]
                )
            )
        ]
    assert len(rows) == 4 and balance - account(app, root)[0] == sum(rows) // 2
    # 手动「重新合成」
    recomposed = client.post(root + f"/projects/{done['id']}/compose")
    assert recomposed.status_code == 200, recomposed.text
    assert recomposed.json()["final_status"] == "ready"
    assert recomposed.json()["final_file"] != again["final_file"]


def test_falls_back_to_stand_ins_when_the_real_pieces_are_missing(monkeypatch):
    """E1 的函数取不到时：替身的签名和返回形状与合同一致。"""
    monkeypatch.setattr(flow, "_module", lambda name: None)
    speak, line_type = flow.voice_api()
    compose, clip_type = flow.compose_api()
    assert speak is flow.fake_speak_lines and line_type is flow.Line
    assert compose is flow.fake_compose_talk and clip_type is flow.Clip
    monkeypatch.undo()
    speak, line_type = flow.voice_api()
    assert speak is gen_voice.speak_lines and line_type is gen_voice.Line
    assert flow.pick_model() == "muse-video"


def test_stand_in_voice_follows_the_contract(tmp_path):
    class Mock:
        ecom_video_mock = True

    lines = [flow.Line("这一句话正好十个字呀", 0), flow.Line("第二句也是十个字的呀", 1)]
    track = flow.fake_speak_lines(
        Mock(),  # type: ignore[arg-type]
        voice="v",
        lines=lines,
        directory=tmp_path,
        target_seconds=5,
        shot_limits=[9.7, 9.7],
    )
    assert len(track.lines) == 2 and track.lines[0].start == 0
    assert all((tmp_path / spoken.file).is_file() for spoken in track.lines)
    assert abs(sum(track.shot_seconds) - track.total) < 0.01
    with pytest.raises(provider.EcomVideoError) as caught:
        flow.fake_speak_lines(
            Mock(),  # type: ignore[arg-type]
            voice="v",
            lines=lines,
            directory=tmp_path,
            target_seconds=5,
            shot_limits=[1.0, 1.0],
        )
    assert caught.value.code == "ECOM_TALK_VOICE_FIT"

    class Real:
        ecom_video_mock = False

    with pytest.raises(provider.EcomVideoError):
        flow.fake_speak_lines(
            Real(),  # type: ignore[arg-type]
            voice="v",
            lines=lines,
            directory=tmp_path,
            target_seconds=5,
            shot_limits=[9.7, 9.7],
        )


def test_clip_length_follows_the_real_voice_not_the_estimate(talk, monkeypatch):  # noqa: F811
    """修复轮：配音在出视频之前就有了，镜头按真实配音时长取 Muse 收的最小档位。"""
    model = flow.pick_model()
    pick = flow.seconds_for_voice
    # Muse 收 3/4/5/6/8/10：取不短于「配音 + 0.1 秒」的最小档位
    assert [
        pick(model, need, 10) for need in (2.5, 3.6, 4.85, 5.8, 5.95, 7.6, 7.95)
    ] == [
        3,
        4,
        5,
        6,
        8,
        8,
        10,
    ]
    # 不会超过点生成时预扣的档位（配音就是按那个档位的上限配的）
    assert pick(model, 8.4, 8) == 8 and pick(model, 99.0, 10) == 10
    client, root, app, _ = talk
    project = scripted(client, root)
    pid = project["id"]
    quote = client.get(root + f"/projects/{pid}/quote").json()
    assert produce(client, root, pid).status_code == 200
    with app.state.session_factory() as session:
        record = session.get(EcomVideoProjectRecord, pid)
        needs = [spec["need"] for spec in record.analysis["script"]["shots"]]
        shots = flow._ordered(session, pid)
        planned = flow.planned_seconds(record.analysis["script"], model)
        submitted = [int(shot.seconds) for shot in shots]
    assert all(a <= b for a, b in zip(submitted, planned, strict=True))
    assert sum(submitted) < sum(planned)
    # 视频不短于配音，合成不用放慢、不用补帧
    run_clips(app, monkeypatch, pid)
    done = get(client, root, pid)
    assert done["produce"]["stage"] == "ready"
    with app.state.session_factory() as session:
        script = session.get(EcomVideoProjectRecord, pid).analysis["script"]
    for spec, need, length in zip(script["shots"], needs, submitted, strict=True):
        assert need + flow.CLIP_MARGIN <= length and spec["stretch"] == 1.0
    # 少提交的秒数，钱也少扣
    assert account(app, root) == (START - quote["credits"] + saved(app, pid, quote), 0)
    assert saved(app, pid, quote) > 0 and live(app) == []


def test_revoice_aims_at_the_existing_film_length_and_the_clips(talk, monkeypatch):  # noqa: F811
    """修复轮：镜头按真实配音取了最小档位以后，换音色不能再去凑 30 秒。

    真实通道上换音色曾经失败（「配音共 27.0 秒，目标 30 秒」）：每镜上限是 8 秒片段，
    总长又要在 30±2.2 秒里，两头卡死。换音色的目标改成现有配音的总长。
    """
    client, root, app, _ = talk
    project = scripted(client, root)
    pid = project["id"]
    assert produce(client, root, pid).status_code == 200
    run_clips(app, monkeypatch, pid)
    with app.state.session_factory() as session:
        record = session.get(EcomVideoProjectRecord, pid)
        total = record.analysis["script"]["voice_track"]["total"]
        lengths = [int(shot.seconds) for shot in flow._ordered(session, pid)]
    seen = {}
    real = gen_voice.speak_lines

    def spy(settings, **kwargs):
        seen.update(kwargs)
        return real(settings, **kwargs)

    monkeypatch.setattr(gen_voice, "speak_lines", spy)
    url = root + f"/projects/{pid}/talk"
    changed = client.patch(url, json={"voice": flow.VOICE_IDS[1]})
    assert changed.status_code == 200, changed.text
    assert seen["target_seconds"] == total
    assert seen["shot_limits"] == [value - flow.CLIP_MARGIN for value in lengths]
    done = get(client, root, pid)
    assert done["produce"]["stage"] == "ready" and done["produce"]["error"] is None
    assert done["script"]["voice"] == flow.VOICE_IDS[1]


# ------------------------------------------------------------------ 打磨二轮


def _channel(monkeypatch, answers):
    calls: list[str] = []

    def image(_settings, prompt, _references, _aspect, _model, fail_fast=False):
        calls.append(prompt)
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(provider, "storyboard_image", image)
    monkeypatch.setattr(flow, "FRAME_RETRY_WAIT", 0)
    return calls


def _review():
    return provider.ImageRejected("ECOM_VIDEO_IMAGE_REJECTED", "被拒", final=True)


def _draw(tmp_path):
    return flow.draw_frame(None, tmp_path, 1, "first", "提示词", [], "9:16", "m")


def test_a_frame_refused_for_review_is_sent_again_once_unchanged(tmp_path, monkeypatch):
    calls = _channel(monkeypatch, [_review(), (b"img", "https://x/1.png")])
    assert _draw(tmp_path) == (b"img", "https://x/1.png")
    assert calls == ["提示词", "提示词"]  # 提示词一个字不改
    totals = usage.totals(tmp_path)
    assert totals["images"] == 1 and totals["image_refused"] == 1


def test_a_frame_refused_twice_fails(tmp_path, monkeypatch):
    calls = _channel(monkeypatch, [_review(), _review(), (b"img", None)])
    with pytest.raises(provider.EcomVideoError) as caught:
        _draw(tmp_path)
    assert caught.value.code == "ECOM_VIDEO_IMAGE_REJECTED" and len(calls) == 2
    totals = usage.totals(tmp_path)
    assert totals["images"] == 0 and totals["image_refused"] == 2


def test_an_unavailable_image_service_is_tried_once_more(tmp_path, monkeypatch):
    busy = provider.EcomVideoError("ECOM_VIDEO_IMAGE_UNAVAILABLE", "不可用")
    calls = _channel(monkeypatch, [busy, (b"img", None)])
    assert _draw(tmp_path) == (b"img", None) and len(calls) == 2


def test_other_rejections_are_not_sent_again_here(tmp_path, monkeypatch):
    # 不提审核的 4xx：storyboard_image 自己已经原样重发过两次
    plain = provider.ImageRejected("ECOM_VIDEO_IMAGE_REJECTED", "被拒", final=False)
    calls = _channel(monkeypatch, [plain, (b"img", None)])
    with pytest.raises(provider.EcomVideoError):
        _draw(tmp_path)
    assert len(calls) == 1
    # 没配置这类错误也不重发
    off = provider.EcomVideoError("ECOM_VIDEO_NOT_CONFIGURED", "没配置")
    calls = _channel(monkeypatch, [off, (b"img", None)])
    with pytest.raises(provider.EcomVideoError):
        _draw(tmp_path)
    assert len(calls) == 1


def test_the_first_frame_starts_with_the_voice_and_clips_wait_for_the_voice(
    talk,  # noqa: F811
    monkeypatch,
):
    client, root, app, _ = talk
    pid = scripted(client, root)["id"]
    jobs: list[tuple] = []
    monkeypatch.setattr(flow, "submit", lambda job, *args: jobs.append((job, args)))
    body = produce(client, root, pid).json()
    assert [job.__name__ for job, _ in jobs] == ["run_voice", "run_frame"]
    assert body["produce"]["stage"] == "voice"
    voice, frame = jobs
    jobs.clear()
    # 第 1 镜首帧先回来：配音还没好，这一镜的秒数和提示词没定，视频不排
    frame[0](*frame[1])
    body = get(client, root, pid)
    assert body["produce"]["stage"] == "voice"
    assert body["shots"][0]["image_status"] == "ready"
    assert [s["video_status"] for s in body["shots"]] == ["idle"] * 4
    # 其余 3 张首帧不用等配音，第 1 镜好了就开始
    assert [job.__name__ for job, _ in jobs] == ["run_frame"] * 3
    others = list(jobs)
    jobs.clear()
    others[0][0](*others[0][1])
    assert get(client, root, pid)["shots"][1]["video_status"] == "idle"
    # 配音好了：已经有首帧的两镜马上排视频
    voice[0](*voice[1])
    body = get(client, root, pid)
    assert [s["video_status"] for s in body["shots"]] == [
        "running",
        "running",
        "idle",
        "idle",
    ]
    for job, args in others[1:]:
        job(*args)
    body = get(client, root, pid)
    assert body["produce"]["stage"] == "videos"
    assert [s["video_status"] for s in body["shots"]] == ["running"] * 4
    assert all(s["seconds"] for s in body["shots"])


def test_a_voice_failure_drops_the_frame_that_is_still_being_drawn(
    talk,  # noqa: F811
    monkeypatch,
):
    client, root, app, _ = talk
    pid = scripted(client, root)["id"]
    jobs: list[tuple] = []
    monkeypatch.setattr(flow, "submit", lambda job, *args: jobs.append((job, args)))

    def unfit(*_args, **_kwargs):
        raise provider.EcomVideoError("ECOM_TALK_VOICE_FIT", "配音没对上。")

    monkeypatch.setattr(gen_voice, "speak_lines", unfit)
    produce(client, root, pid)
    voice, frame = jobs
    voice[0](*voice[1])  # 配音失败时第 1 镜首帧还在出
    frame[0](*frame[1])  # 它回来以后不留图、不计费
    body = get(client, root, pid)
    assert body["produce"]["stage"] == "failed"
    assert body["produce"]["error"] == "配音没对上。积分已全部退回。"
    assert {s["image_status"] for s in body["shots"]} == {"idle"}
    assert not any(s["image_file"] for s in body["shots"])
    assert account(app, root) == (START, 0) and live(app) == []


def test_the_finished_project_says_what_it_really_used(talk, monkeypatch):  # noqa: F811
    client, root, app, _ = talk
    pid = scripted(client, root)["id"]
    assert get(client, root, pid)["produce"]["usage"] is None
    directory = flow.pipeline.project_dir(app.state.settings, pid)
    # 真实通道下出图时记的账（模拟通道不调生图，这里手写三行）
    usage.note(directory, "image", shot=0, why="first")
    usage.note(directory, "image", shot=0, why="redraw")
    usage.note(directory, "image_refused", shot=1, code="ECOM_VIDEO_IMAGE_REJECTED")
    produce(client, root, pid)
    run_clips(app, monkeypatch, pid)
    body = get(client, root, pid)
    assert body["produce"]["stage"] == "ready"
    assert body["produce"]["usage"] == {
        "images": 2,
        "image_refused": 1,
        "frame_redraws": 1,
        "frame_checks": 0,
        "respoken_lines": 0,
        "tempo_lines": 0,
        "video_resubmits": 0,
        "voice_retries": 0,
        "compose_retries": 0,
        "image_fallbacks": 0,
        "clip_checks": 0,
        "clip_redos": 0,
        "clip_redo_seconds": 0,
        "clip_minors": 0,
        "clip_redo_capped": 0,
        "clip_redo_cap": 0,  # 只有稳定性 full 的项目合成时写上限
        "clip_redo_fallbacks": 0,
        "action_fixes": 0,  # 口播 full 主播镜头动作被代码改写的句数
    }
