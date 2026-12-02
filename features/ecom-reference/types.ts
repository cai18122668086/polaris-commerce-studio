/* 对标做同款的接口类型（手写，与 backend/app/ecom_ref_routes.py 一致）。
   集成时总控重新生成 openapi 后，可换成 components["schemas"][…]。 */

import type { components } from "@/lib/api/generated/openapi";

export type EcomProject = components["schemas"]["EcomVideoProject"];
export type EcomShot = components["schemas"]["EcomVideoShot"];

export type RefStatus = "queued" | "running" | "ready" | "failed";
export type RefStage = "cutting" | "transcribing" | "describing" | "summarizing";

export type RefShot = {
  index: number; start: number; end: number;
  frame: string; frames: string[]; first_frame: string;
  scale: string; camera: string; subject: string; action: string; scene: string;
  role: string; speech: string; onscreen_text: string;
};

export type RefWord = { word: string; start: number; end: number };
export type RefSentence = { text: string; start: number; end: number };

export type RefPrompts = {
  status: "idle" | "running" | "ready" | "failed";
  error: string | null;
  overall: string;
  shots: string[];
};

export type RefAnalysis = {
  id: string; title: string; status: RefStatus; stage: RefStage | null; error: string | null;
  video_file: string; duration: number | null; aspect: string | null; has_audio: boolean;
  shots: RefShot[]; speech: RefWord[]; sentences: RefSentence[]; speech_note: string;
  music: { has_music: boolean; tempo: string; bpm: number | null };
  summary: string; hooks: string[]; prompts: RefPrompts;
  created_at: string; updated_at: string;
};

export type RefAnalysisSummary = {
  id: string; title: string; status: RefStatus; stage: RefStage | null; cover: string | null;
  duration: number | null; shot_count: number; has_prompts: boolean; updated_at: string;
};

export type RefMapItem = {
  shot_id: string; sources: number[]; start: number; end: number; target: number;
  part: number | null; parts: number | null; keep: string; change: string; line: string;
  first_frame: string | null;
};

export type RefKind = "replicate" | "remake";
export type RemakeKind = "product" | "person" | "person_product" | "person_product_scene";
export type AudioChoice = "clips" | "original_music" | "mute";
export type Slot = "person" | "product" | "scene";

export type RefProject = {
  kind: RefKind; kind_id: RemakeKind | null; kind_label: string; analysis_id: string;
  audio: AudioChoice; subtitles: boolean; can_keep_music: boolean;
  map: RefMapItem[]; project: EcomProject; analysis: RefAnalysis | null;
};

export type RefProjectSummary = {
  id: string; kind: RefKind; kind_label: string; title: string; cover: string | null;
  plan_status: string; final_status: string; shot_count: number; updated_at: string;
};

export type RefOption = { id: string; label: string; note: string; seconds: number[] };

export type RefCatalog = {
  enabled: boolean; generate_enabled: boolean; consent_text: string;
  video_models: RefOption[]; image_models: RefOption[]; markets: RefOption[]; aspects: string[];
  remake_kinds: { id: RemakeKind; label: string; slots: Slot[] }[];
  max_product_images: number; max_analysis_seconds: number; max_remake_seconds: number;
};

export type ReplicateInput = {
  analysisId: string; images: File[]; requirement: string; market: string;
  seconds: number; aspect: string; videoModel: string;
};

export type RemakeInput = {
  analysisId: string; kind: RemakeKind; files: Partial<Record<Slot, File>>; note: string; audio: AudioChoice;
};
