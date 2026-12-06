import type { components } from "@/lib/api/generated/openapi";

/* 设定功能新增的接口字段。openapi 由总控集成时统一重新生成，在那之前这里手写，
   生成后可以直接换成 components["schemas"][…]。 */

type Generated = components["schemas"];

export type EcomScenario = {
  id: string;
  group: string;
  group_title: string;
  title: string;
  summary: string;
  goal: string;
  voiceover: boolean;
  /** 建议成片时长 [最短, 最长]（秒） */
  seconds: [number, number] | number[];
  shots: number;
  pace: "fast" | "normal" | string;
  roles: string[];
  placeholder: string;
};

/** 登记表（合同 3）里的模型能力；页面只按这些判断选项能不能用。 */
export type EcomVideoCaps = {
  text_only: boolean;
  first_frame: boolean;
  last_frame: boolean;
  max_ref_images: number;
  max_ref_videos: number;
  max_ref_audios: number;
  audio_out: boolean;
  /** 首帧/尾帧能不能和参考图同一次一起用；没有这个字段 = 能 */
  refs_with_frames?: boolean;
};

/** 自由创作提交前的预览（POST /free/plan）：分几段、每段几秒、共多少秒、约多少积分。 */
export type EcomFreePlan = {
  segments: { index: number; start: number; end: number; seconds: number; action: string }[];
  total_seconds: number;
  wanted_seconds: number;
  /** 所选模型一段最长几秒（登记表） */
  max_clip: number;
  /** timeline = 按提示词里的时间线拆；total = 按选的总时长均分；single = 一段 */
  source: "timeline" | "total" | "single" | string;
  /** text = 不用图；refs = 图作参考图直接给视频模型；frame = 每段先出一张首帧 */
  inputs: "text" | "refs" | "frame" | string;
  frames: number;
  credits: number;
  global_text?: string;
  notes?: string[];
  error?: string | null;
};

export type EcomVideoCredits = { base: number; per_second: number; per_item: number };

export type EcomVideoModel = Omit<Generated["EcomVideoModelOption"], "caps" | "credits"> & {
  /** 本机图片可直接作首帧（宫格分镜图、上一镜尾帧、上传的图） */
  local_frames?: boolean;
  /** 上传的图能直接作参考图交给这个模型（登记表的参考图传法）；没有这个字段 = 不能 */
  local_refs?: boolean;
  /** 登记表查不到的模型没有 caps，按只收首帧处理 */
  caps?: EcomVideoCaps | null;
  credits?: EcomVideoCredits | null;
  /** 这个型号能出的画幅；没有或为空 = 不限 */
  aspects?: string[];
};

export type EcomCatalog = Omit<Generated["EcomVideoCatalog"], "video_models"> & {
  video_models: EcomVideoModel[];
  scenarios?: EcomScenario[];
  /** 电商视频的功能（第一期只有手持讲解）；后端还没接时没有这个字段 */
  features?: EcomFeature[];
  /** 手持讲解可选的配音音色，第一个是默认 */
  voices?: EcomVoice[];
};

export type EcomMode = "benchmark" | "auto" | "single" | "talk";

export type EcomShot = Omit<Generated["EcomVideoShot"], "video_status" | "video_stage"> & {
  /** idle | waiting（接上一镜，等上一镜出片）| running | ready | failed */
  video_status: string;
  video_stage?: "queued" | "generating" | "waiting" | null;
  voiceover?: string;
  chain_previous?: boolean;
  /** 「接上一镜」为什么不能打开（null = 可以；已开的总能关） */
  chain_block?: string | null;
  /** running / waiting 时开始等的时间（ISO）；自动重提不重置，手动重试重新计时 */
  video_waiting_since?: string | null;
  /** 手持讲解：景别（近景 / 特写 / 中景） */
  scale?: string;
  /** 手持讲解：镜头用途（手持展示 / 细节特写 / 使用场景） */
  kind?: string;
  /** 手持讲解：这一镜对应的口播句子下标 */
  lines?: number[];
  /** 单独重做这一镜要扣的积分：一张首帧图、这一镜的视频；算不出时为空 */
  image_credits?: number | null;
  video_credits?: number | null;
  /** 桌拍 / 口播（稳定性）：视频抽帧核对自动重出过一次仍不过的那句问题（片段照用） */
  drift?: string | null;
  /** 给不给「跳过这一镜，直接合成」（没生成成功或被标记的镜头；第 1 镜不能跳） */
  can_skip?: boolean;
};

/** 商品定妆（稳定性开关开着时新建的桌拍 / 口播项目才有）：视频里每个画面的商品都照标准图画。 */
export type TalkCanon = {
  /** 标准图文件名：挑中的上传图，或用上传图合成的白底图 */
  standard: string;
  /** upload 从上传的图里挑的 / made 合成的 */
  source: "upload" | "made" | string;
  /** auto 不用确认 / pending 等用户确认（确认前不能生成）/ confirmed */
  confirm: "auto" | "pending" | "confirmed" | string;
  /** 没有合格的单件正面图时：「建议补一张单件正面图」 */
  hint?: string;
  /** 合成的标准图还能不能重出（最多 1 次） */
  can_redo?: boolean;
  /** 多部件商品（盒 + 内袋）另带的部件图 */
  part?: string | null;
  kit?: string;
  dropped?: string[];
  /** 没送进生图的图和原因（背面、整箱多配色、外包装） */
  unused?: { file: string; why: string }[];
};

export type EcomProject = Omit<Generated["EcomVideoProject"], "mode" | "shots" | "canon"> & {
  mode: EcomMode;
  shots: EcomShot[];
  /** 商品定妆（旧项目、开关关着时为空） */
  canon?: TalkCanon | null;
  scenario?: string | null;
  scenario_title?: string;
  grids?: string[];
  /** 手持讲解（mode = "talk"）才有下面三个字段 */
  feature?: string | null;
  script?: TalkScript | null;
  produce?: TalkProduce | null;
};

export type EcomCardStatus = "planning" | "planned" | "generating" | "ready" | "failed";

export type EcomSummary = Omit<Generated["EcomVideoProjectSummary"], "mode"> & {
  mode: EcomMode;
  scenario_title?: string;
  status?: EcomCardStatus;
  clips_ready?: number;
};

export type EcomShotUpdate = Generated["EcomVideoShotUpdate"] & {
  voiceover?: string;
  chain_previous?: boolean;
};

export type EcomSettingsUpdate = Generated["EcomVideoSettingsUpdate"];

export type PolishKind = Generated["EcomVideoPolishRequest"]["kind"] | "free";

/* —— 第一期 · 手持讲解 ——
   集成时已和后端核对（openapi 里的 EcomVideoFeature / EcomVideoVoice / EcomTalkScript /
   EcomTalkProduce / EcomTalkQuote）。这里保留手写类型只为收窄几个字段，字段名和后端一致。 */

/** GET /catalog 的 features[]：一个电商视频功能。 */
export type EcomFeature = {
  id: string;
  title: string;
  summary: string;
  /** 可选成片时长（秒）；第一期只有 [30] */
  seconds: number[];
  default_seconds: number;
  /** 时长是大约的（页面写「约 N 秒」） */
  about_seconds?: boolean;
  max_images: number;
  enabled: boolean;
  /** 已合进别的功能的旧功能（手持讲解合进了桌拍带货）：旧项目照常打开，左栏不显示、不能新建 */
  legacy?: boolean;
};

/** GET /catalog 的 voices[]：一个配音音色。 */
export type EcomVoice = {
  id: string;
  name: string;
  gender: string;
  /** 现成的试听文件地址，不调配音、不花钱 */
  preview_url?: string | null;
};

/** 一句口播。start / end 在配音完成前为空。 */
export type TalkLine = {
  index: number;
  /** 属于第几个镜头（从 0 起） */
  shot: number;
  text: string;
  /** 这一句对应的画面动作 */
  action: string;
  tag: string;
  start?: number | null;
  end?: number | null;
  /** 共用的逐句字段：这句讲的是哪条卖点（用户写的原文），不讲卖点为空 */
  point?: string | null;
  /** 画面怎么配合这句：插入特写 / 上手 / 效果 / 往镜头前送 / 拿着展示 / 只讲；旧稿子是空串 */
  shows?: string;
  /** 桌拍带货：这句期间手做的动作（动作可行性表的 key） */
  op?: string;
};

export type TalkScene = { key: string; name: string; text: string; can_change: boolean };

export type TalkScript = {
  /** 识别出的品类（只读，第一期不能改） */
  category: string;
  /** 满版文字包装：小字可能走样 */
  dense_text: boolean;
  target_seconds: number;
  /** 最近一次合成出来的成片实际时长（秒）；还没合成过没有 */
  final_seconds?: number | null;
  chars: number;
  chars_min: number;
  chars_max: number;
  scene: TalkScene;
  use_scene: string;
  light: string;
  hand: string;
  product_word: string;
  /** 音色 id */
  voice: string;
  subtitles: boolean;
  /** 不加配音的片子（穿搭上身可选）：没有口播、配音和字幕，lines 里只有画面说明（action） */
  silent?: boolean;
  warnings: string[];
  /** 成片后个别镜头上的一句提示（按镜头顺序；没有就是空串）。例如口播带货里口型可能没对上的那一镜 */
  shot_notes?: string[];
  /** 桌拍带货：standard 标准版 / short 短版（能演示的卖点不到 2 条时自动降级） */
  mode?: string;
  /** 桌拍带货：只能讲、画面里演示不了的卖点 */
  speak_only?: string[];
  /** 桌拍带货：顶部标题条的两行，和这条片子加不加标题条 */
  title?: string[];
  title_bar?: boolean;
  lines: TalkLine[];
  /** 「重写一版」「换场景」合计还能用几次（上限 10）；超限时接口返回 429 和中文提示 */
  rewrites_left: number;
};

export type TalkStage = "idle" | "voice" | "frames" | "videos" | "compose" | "ready" | "failed";

export type TalkProduce = {
  stage: TalkStage | string;
  /** failed 时是原因；ready 时也可能有（换音色没成功：仍是原来的配音） */
  error?: string | null;
  /** 这一次（生成、重做、换配音、改字幕）的开始时间 */
  started_at?: string | null;
  /** 同时在做的项目到上限了，这一条排在后面还没开始（轮到后自动开始） */
  queued?: boolean;
  /** 取自登记表，页面按它们换等待文案；登记表查不到时为空 */
  typical_seconds?: number | null;
  slow_seconds?: number | null;
  /** stage = failed 时是哪一步 */
  failed_stage?: "voice" | "frames" | "videos" | "compose" | null;
};

/** GET /projects/{id}/quote */
export type TalkQuote = {
  credits: number;
  /** lip：口型精修（开着才有数） */
  parts: { voice: number; images: number; videos: number; lip?: number };
  /** 有口型精修选项的功能（口播带货）：打开它多花多少积分、精修几个人物镜头、大约多等几分钟 */
  lip?: { credits: number; shots: number; minutes: number } | null;
};

/** GET /talk/person-sources：创建页「出镜人物」能从形象库选的（我的形象、固定形象；公共数字人不列） */
export type TalkPersonSource = { kind: "avatar" | "persona"; id: string; name: string; cover_url: string; voice?: string | null };

/** PATCH /projects/{id}/talk */
export type TalkSettingsUpdate = { voice?: string; subtitles?: boolean; lip_refine?: boolean };

/** POST /projects/{id}/script */
export type TalkScriptChange = "rewrite" | "scene";
