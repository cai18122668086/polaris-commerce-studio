"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { VoicePicker } from "@/components/video-studio/voice-picker";
import studio from "@/components/video-studio/video-studio.module.css";
import type { EcomVoice } from "@/features/ecom-video/api";
import { ecomVoices, VOICE_LIBRARY_PATH, voiceCloneEntry, voiceName } from "@/features/ecom-video/rules";
import { expandVoices, LIST_TIMEOUT_MS, withRetry, type VideoVoice, type WireVoice } from "@/features/video-studio/library";
import { apiClient } from "@/lib/api/client";
import { mediaUrl } from "@/lib/api/base-url";
import { unwrapApiResponse } from "@/lib/api/request";
import { withBasePath } from "@/lib/base-path";

const root = "/api/v1/video-studio/workspaces/{workspace_id}" as const;

/** 音色库读不到时兜底用的 4 个固定音色（catalog.voices），换成选择器要的形状。 */
const asLibrary = (voices: EcomVoice[]): VideoVoice[] =>
  voices.map(item => ({ id: item.id, name: item.name, gender: item.gender, tag: "", description: "", language: "中文 (普通话)", preview_url: item.preview_url ?? null }));

/** 电商视频的音色来源，和数字人口播同一套：口播的 /voices（系统音色库 + 我的克隆音色）和克隆开关。 */
const NONE: EcomVoice[] = [];

function useVoiceLibrary(workspaceId: string, fallback: EcomVoice[] = NONE) {
  const legacy = useMemo(() => fallback.map(item => item.id), [fallback]);
  const [voices, setVoices] = useState<VideoVoice[]>(() => asLibrary(fallback));
  const [loaded, setLoaded] = useState(false);
  const [cloneOpen, setCloneOpen] = useState(false);
  const reload = useCallback(async () => {
    const options = (timeout: number) => ({ params: { path: { workspace_id: workspaceId } }, signal: AbortSignal.timeout(timeout), cache: "no-store" as const });
    const [list, config] = await Promise.allSettled([
      withRetry(() => apiClient.GET(`${root}/voices`, options(LIST_TIMEOUT_MS)).then(unwrapApiResponse)),
      apiClient.GET(`${root}/voice-clone-config`, options(15000)).then(unwrapApiResponse),
    ]);
    if (list.status === "fulfilled") {
      const usable = ecomVoices(expandVoices(list.value as WireVoice[], workspaceId), legacy);
      if (usable.length) { setVoices(usable); setLoaded(true); }
    }
    if (config.status === "fulfilled") setCloneOpen(config.value.available === true);
  }, [workspaceId, legacy]);
  useEffect(() => { let active = true; void Promise.resolve().then(() => { if (active) void reload(); }); return () => { active = false; }; }, [reload]);
  return { voices, loaded, cloneOpen, reload };
}

/** 口播那边的选择声音弹窗，原样复用。挂到 body 下、套上视频空间的主题类，样式和口播页一致，不受本页样式影响。 */
function Picker({ voices, value, cloneOpen, onApply, onClose }: { voices: VideoVoice[]; value: string; cloneOpen: boolean; onApply: (id: string) => void; onClose: () => void }) {
  const [selected, setSelected] = useState(value);
  const [playing, setPlaying] = useState("");
  const player = useRef<HTMLAudioElement | null>(null);
  useEffect(() => () => { player.current?.pause(); }, []);
  // 试听只播现成的样片（系统音色的缓存文件、克隆音色自己生成过的那一段），不调配音、不花钱
  const preview = (voice: VideoVoice) => {
    player.current?.pause();
    if (playing === voice.id || !voice.preview_url) { setPlaying(""); return; }
    const audio = new Audio(mediaUrl(voice.preview_url));
    player.current = audio;
    audio.onended = () => setPlaying("");
    audio.onerror = () => setPlaying("");
    setPlaying(voice.id);
    void audio.play().catch(() => setPlaying(""));
  };
  const entry = voiceCloneEntry(cloneOpen);
  return createPortal(<div className={studio.studio} style={{ display: "contents" }}>
    <VoicePicker voices={voices} selectedId={selected} playingId={playing} onSelect={voice => setSelected(voice.id)} onPreview={preview}
      onApply={() => { player.current?.pause(); if (selected) onApply(selected); }} onClose={() => { player.current?.pause(); onClose(); }}
      // 克隆不在这里做：新开一页去声音库，克隆好回来重新打开就能选
      onClone={() => { window.open(withBasePath(VOICE_LIBRARY_PATH), "_blank", "noopener"); }} cloneLabel={entry.label} cloneDisabledHint={entry.hint || undefined} />
  </div>, document.body);
}

/** 选音色：返回当前音色的显示名、打开选择器的函数和要渲染的弹窗。创建页和成片页共用。 */
export function useVoiceChoice({ workspaceId, fallback, value, onPick }: { workspaceId: string; fallback?: EcomVoice[]; value: string; onPick: (id: string) => void }) {
  const library = useVoiceLibrary(workspaceId, fallback);
  const [open, setOpen] = useState(false);
  // 音色库还没读回来时，不在兜底名单里的音色先不下「已下线」的结论
  const known = library.voices.some(item => item.id === value);
  const name = !value || known || library.loaded ? voiceName(library.voices, value) : "读取中";
  const dialog = open
    ? <Picker voices={library.voices} value={value} cloneOpen={library.cloneOpen} onClose={() => setOpen(false)} onApply={id => { setOpen(false); if (id !== value) onPick(id); }} />
    : null;
  // 每次打开都重读一遍：刚在声音库克隆好的音色回来就能选
  return { name, voices: library.voices, open: () => { void library.reload(); setOpen(true); }, dialog };
}
