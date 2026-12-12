import assert from "node:assert/strict";
import test from "node:test";
import { isVideoJob, videoRecords, videoRecordsRunning } from "../lib/jobs/video-records.ts";

const links = {
  talking: batch => `/video-studio/voice?batch=${batch}`,
  editing: batch => `/video-studio/editing?batch=${batch}`,
  finishing: item => `/video-studio/finish?item=${item}`,
  ecom: id => `/ecom-video?p=${id}`,
  replica: id => `/video/replica/projects/${id}`,
  ecomCover: (id, name) => `/ecom/${id}/${name}`,
  replicaCover: id => `/replica/${id}/cover`,
};
const item = { id: "w1", batch_id: "b1", stage: "editing", status: "failed", publish_title: "", script_text: "宝宝核桃油怎么挑，看这三点就够了", error: "画面编排没有通过检查", created_at: "2026-12-12T12:30:00Z", updated_at: "2026-12-12T12:38:00Z" };

test("task center lists editing work items as video tasks that open the editing page", () => {
  const [job] = videoRecords({ workItems: [item] }, "ws", links);
  assert.ok(isVideoJob(job));
  assert.equal(job.status, "failed");
  assert.equal(job.video.kindLabel, "视频剪辑");
  assert.equal(job.video.href, "/video-studio/editing?batch=b1");
  assert.match(job.video.note, /剪辑失败：画面编排没有通过检查/);
  assert.equal(job.display_name, "宝宝核桃油怎么挑，看这三点就够了");
  assert.deepEqual(job.allowed_actions, []);
});

test("talking, finished, ecom and replica records map to their own pages and statuses", () => {
  const jobs = videoRecords({
    workItems: [{ ...item, id: "w2", stage: "talking", status: "running" }, { ...item, id: "w3", stage: "done", status: "succeeded", publish_title: "成片标题" }],
    ecom: [{ id: "e1", title: "桌拍", mode: "auto", scenario_title: "桌拍带货", final_status: "", plan_status: "planned", status: "generating", queued: true, cover: "c.jpg", updated_at: "2026-12-12T11:00:00Z" }],
    replicas: [{ id: "r1", title: "", status: "composing", updated_at: "2026-12-12T10:00:00Z", has_cover: true, batch_name: null }],
  }, "ws", links);
  const byId = Object.fromEntries(jobs.map(job => [job.id, job]));
  assert.equal(byId["video-work:w2"].status, "processing");
  assert.equal(byId["video-work:w2"].video.href, "/video-studio/voice?batch=b1");
  assert.equal(byId["video-work:w3"].status, "completed");
  assert.equal(byId["video-work:w3"].video.href, "/video-studio/finish?item=w3");
  assert.equal(byId["video-ecom:e1"].status, "queued");
  assert.equal(byId["video-ecom:e1"].video.cover, "/ecom/e1/c.jpg");
  assert.equal(byId["video-replica:r1"].status, "processing");
  assert.equal(byId["video-replica:r1"].display_name, "视频复刻");
  assert.equal(videoRecordsRunning(jobs), true);
});
