import re
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .video_credit_prices import DEFAULT_PRICES as DEFAULT_VIDEO_CREDIT_PRICES

MAX_PROVIDER_ALLOWANCE = 20_000_000


def default_masked_skill_root() -> Path:
    """Return the project-owned, distributable masked repair runtime source."""

    return Path(__file__).resolve().parents[1] / "skill_sources" / "masked-image-repair"


def default_xinghe_skill_root() -> Path:
    """Return the project-owned, distributable Xinghe runtime source."""

    return (
        Path(__file__).resolve().parents[1]
        / "skill_sources"
        / "xinghe-ecommerce-detail"
    )


def default_skill_root(skill_id: str) -> Path:
    """Return a project-owned runtime source without changing existing roots."""

    if skill_id == "masked-image-repair":
        return default_masked_skill_root()
    if skill_id == "xinghe-ecommerce-detail":
        return default_xinghe_skill_root()
    return Path(__file__).resolve().parents[1] / "skill_sources" / skill_id


def default_aurora_work_root() -> Path:
    """Durable per-job workspaces for the Aurora Harness state machine."""

    return Path(__file__).resolve().parents[1] / ".data" / "aurora-main-image"


def default_ecommerce_session_dir() -> Path:
    return Path(__file__).resolve().parents[1] / ".data" / "ecommerce-session"


def default_ecommerce_1688_session_dir() -> Path:
    return default_ecommerce_session_dir() / "domestic-1688"


def default_ecommerce_jd_session_dir() -> Path:
    return default_ecommerce_session_dir() / "domestic-jd"


def default_ecommerce_pinduoduo_session_dir() -> Path:
    return default_ecommerce_session_dir() / "domestic-pinduoduo"


def default_aurora_v20_skill_root() -> Path:
    """Immutable source tree imported from the Aurora v2.0 ZIP."""

    return (
        Path(__file__).resolve().parents[1]
        / "skill_sources"
        / "aurora-domestic-ecommerce-main-image-v20"
    )


def default_development_provider_env_file() -> Path:
    return Path(__file__).resolve().parents[1] / ".env"


_IMAGE_ROUTE_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,39}$")
_IMAGE_ROUTE_KEYS = frozenset(
    {"name", "base_url", "api_key_file", "model", "concurrency", "size_map",
     "quality_map", "omit_fields"}
)
# Fields the gateway always needs; a route may never drop these.
_IMAGE_ROUTE_REQUIRED_FIELDS = frozenset({"model", "prompt", "n", "size"})


def parse_image_failover_routes(raw: str) -> list[dict]:
    """Validate POLARIS_IMAGE_FAILOVER_ROUTES; an empty value means "not set".

    Key files are only named here (never read): the gateway builder reads them.
    """
    import json
    from urllib.parse import urlparse

    if not raw or not raw.strip():
        return []
    try:
        routes = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"image_failover_routes is not valid JSON: {exc.msg}"
        ) from None
    if not isinstance(routes, list):
        raise ValueError("image_failover_routes must be a JSON array")
    normalized: list[dict] = []
    seen: set[str] = set()
    for index, item in enumerate(routes):
        where = f"image_failover_routes[{index}]"
        if not isinstance(item, dict):
            raise ValueError(f"{where} must be an object")
        unknown = set(item) - _IMAGE_ROUTE_KEYS
        if unknown:
            raise ValueError(f"{where} has unknown keys: {sorted(unknown)}")
        name = str(item.get("name") or "").strip().lower()
        if not _IMAGE_ROUTE_NAME.match(name) or name in {"primary", "image-failover"}:
            raise ValueError(
                f"{where}.name must be a short unique id other than primary"
            )
        if name in seen:
            raise ValueError(f"{where}.name {name!r} is duplicated")
        seen.add(name)
        base_url = str(item.get("base_url") or "").strip()
        parsed = urlparse(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError(f"{where}.base_url must be an absolute HTTP(S) URL")
        key_file = str(item.get("api_key_file") or "").strip()
        if not key_file.startswith("/"):
            raise ValueError(f"{where}.api_key_file must be an absolute path")
        model = str(item.get("model") or "").strip()
        if not model:
            raise ValueError(f"{where}.model is required")
        concurrency = item.get("concurrency", 4)
        if type(concurrency) is not int or not 1 <= concurrency <= 200:
            raise ValueError(
                f"{where}.concurrency must be an integer from 1 through 200"
            )
        maps: dict[str, dict[str, str]] = {}
        for key in ("size_map", "quality_map"):
            value = item.get(key) or {}
            if not isinstance(value, dict) or not all(
                isinstance(k, str) and isinstance(v, str) and k and v
                for k, v in value.items()
            ):
                raise ValueError(f"{where}.{key} must map strings to strings")
            maps[key] = dict(value)
        omit = item.get("omit_fields") or []
        if not isinstance(omit, list) or not all(isinstance(v, str) for v in omit):
            raise ValueError(f"{where}.omit_fields must be a list of field names")
        if set(omit) & _IMAGE_ROUTE_REQUIRED_FIELDS:
            raise ValueError(f"{where}.omit_fields cannot drop model/prompt/n/size")
        normalized.append({
            "name": name,
            "base_url": base_url.rstrip("/") + "/",
            "api_key_file": key_file,
            "model": model,
            "concurrency": concurrency,
            "size_map": maps["size_map"],
            "quality_map": maps["quality_map"],
            "omit_fields": sorted(set(omit)),
        })
    return normalized


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="POLARIS_",
        extra="ignore",
    )

    app_name: str = "Polaris Commerce Studio API"
    app_version: str = "1.1.0"
    video_providers_enabled: bool = False
    video_background_recovery_enabled: bool = False
    video_recovery_interval_seconds: float = Field(default=15, ge=1, le=300)
    # Batch talking safety net (restart-safe queue); independent of the flag above.
    video_talking_sweep_enabled: bool = True
    # Batch editing (W3): keeps confirmed editing batches moving in the API.
    video_editing_sweep_enabled: bool = True
    video_recovery_lease_seconds: float = Field(default=120, ge=30, le=600)
    video_recovery_workers: int = Field(default=2, ge=1, le=4)
    video_script_planning_enabled: bool = False
    video_script_api_key: SecretStr = SecretStr("")
    video_script_base_url: str = "https://api.jgshai.cn"
    video_script_model: str = "gpt-5.6-sol"
    video_script_fallback_base_url: str = ""
    video_script_fallback_api_key: SecretStr = SecretStr("")
    video_script_fallback_model: str = ""
    video_extract_enabled: bool = False
    video_benchmark_search_enabled: bool = False
    video_extract_api_key: SecretStr = SecretStr("")
    quanyu_api_key: SecretStr = SecretStr("")
    skyhuman_api_key: SecretStr = SecretStr("")
    video_lipsync_failover_enabled: bool = False
    video_skyhuman_auto_register: bool = False
    # Exact prepared-model IDs only: never substitute an unrelated avatar.
    video_skyhuman_avatar_map: dict[str, str] = Field(default_factory=dict)
    # 媒体下载的主机改道（默认不改）。只允许同一存储桶从地域入口改到全球加速入口，
    # 用于部署机器连不上某个地域 OSS 时，例如
    # {"sowa.oss-cn-beijing.aliyuncs.com": "sowa.oss-accelerate.aliyuncs.com"}。
    video_media_host_routes: dict[str, str] = Field(default_factory=dict)
    # 视频各操作的积分单价（POLARIS_VIDEO_CREDIT_PRICES，JSON；键见
    # video_credit_prices.ACTIONS）。未配置的操作不显示数字，也不扣积分；
    # 已定价的操作按 video_credit_billing 冻结、结算或退回。未设置该变量时用
    # video_credit_prices.DEFAULT_PRICES（推导见 docs/video-pricing-20261125.md）；
    # 设为 {} 则全部恢复为未定价、不扣积分。
    video_credit_prices: dict[str, int] = Field(
        default_factory=lambda: dict(DEFAULT_VIDEO_CREDIT_PRICES)
    )
    video_lipsync_long_wait_seconds: float = Field(default=600, ge=30, le=1800)
    video_lipsync_poll_window_seconds: float = Field(default=900, ge=30, le=3600)
    video_lipsync_breaker_seconds: float = Field(default=1800, ge=0, le=86400)
    video_tao_tts_enabled: bool = False
    tao_api_key: SecretStr = SecretStr("")
    video_hashsight_tts_enabled: bool = False
    video_hashsight_api_key: SecretStr = SecretStr("")
    video_tao_tts_model: Literal["speech-2.8-turbo", "speech-2.8-hd"] = (
        "speech-2.8-turbo"
    )
    video_editing_handoff_secret: SecretStr = SecretStr("")
    video_editing_enabled: bool = False
    video_editing_library_dir: Path = Path(".data/motion-library/c10429057a86/motion")
    video_editing_library_evidence_dir: Path | None = None
    video_editing_template_examples_dir: Path | None = None
    video_editing_native_bindings_file: Path | None = None
    video_editing_tasks_dir: Path = Path(".data/editing-tasks")
    video_editing_python: str = "python"
    video_editing_ffmpeg: str = "ffmpeg"
    video_editing_ffprobe: str = "ffprobe"
    # Speech-led overlay timing for full-suite renders; "off" restores the
    # original compiled times (rollback switch).
    video_editing_sync_policy: Literal["bihuo-sync/1", "off"] = "bihuo-sync/1"
    # Render-time face safety + overlay dissolves; "off" restores phase-1 output.
    video_editing_frame_policy: Literal["bihuo-frame/1", "off"] = "bihuo-frame/1"
    video_editing_asr_provider: Literal["faster-whisper", "funasr"] = "faster-whisper"
    video_editing_asr_model: str = "small"
    video_editing_asr_device: Literal["cpu", "cuda"] = "cpu"
    video_editing_alignment_enabled: bool = False
    video_editing_native_plan_enabled: bool = False
    video_editing_hypit_internal_workspace: str = ""
    video_editing_hypit_local_module: Path | None = None
    video_editing_hypit_local_chrome: Path | None = None
    video_editing_alignment_model_dir: Path = Path(".data/asr-alignment")
    video_editing_planning_enabled: bool = False
    video_editing_plan_model: str = "gpt-6.1-sol"
    # E1（剪辑路线 A）：编排专用模型路由（ooapi 文本 key）。地址与 key 都配置时
    # 编排请求走这里；文案仍走 video_script_*；
    # 原 fallback（video_script_fallback_*）保留为第二路。
    video_editing_plan_base_url: str = ""
    video_editing_plan_api_key: SecretStr = SecretStr("")
    video_editing_plan_api_key_file: Path | None = None
    # 单次编排调用的等待上限（期间后台续租约）。
    video_editing_plan_read_timeout_seconds: float = Field(default=300, ge=30, le=900)
    # 硬违规时把具体违规反馈给模型重答一次（同一次编排，第二次模型调用）。
    video_editing_plan_feedback_retry: bool = True
    # 电商视频生成（独立板块）：视频/生图走 ecom_video_base_url（new-api /v1/videos、
    # /v1/images/edits），分镜规划与看图走 ecom_video_llm_*。默认关闭。
    ecom_video_enabled: bool = False
    # 板块里还没上线的两块：爆款复刻（对标做同款）和无限画布。默认关：左栏显示
    # 「即将上线」，页面和接口都不开放；dev 上显式打开供继续开发。
    # 总开关关着时这两个无效。
    ecom_reference_enabled: bool = False
    ecom_canvas_enabled: bool = False
    ecom_video_base_url: str = ""
    ecom_video_api_key: SecretStr = SecretStr("")
    ecom_video_api_key_file: Path | None = None
    # 第二条视频线路（无夜，Seedance 等）：
    # /v1/videos 用 duration/ratio/referenceImages。
    ecom_video_wuye_base_url: str = "https://www.wuyeai.cn"
    ecom_video_wuye_api_key: SecretStr = SecretStr("")
    ecom_video_wuye_api_key_file: Path | None = None
    # 视频通道轮换的顺序（POLARIS_ECOM_VIDEO_ROUTE_ORDER，逗号分隔的通道名：
    # main = yy 主通道，wuye = 无夜）。登记了备用线路的型号（目前只有
    # muse-video → 无夜 Muse-15秒）
    # 提交时按这个顺序试：前一条「没受理」（无可用渠道、429、5xx、连不上、额度不足…）
    # 立即换下一条。只写 main = 关掉轮换；无夜没配密钥时也只走主通道。
    ecom_video_route_order: str = "main,wuye"
    # The standalone replica workbench uses its own Wuye video token.
    video_replica_wuye_api_key: SecretStr = SecretStr("")
    video_replica_wuye_api_key_file: Path | None = None
    video_replica_everyinfra_api_key: SecretStr = SecretStr("")
    video_replica_everyinfra_api_key_file: Path | None = None
    video_replica_delivery_origin: str = ""
    video_replica_delivery_upload_origin: str = ""
    video_replica_delivery_key: SecretStr = SecretStr("")
    video_replica_delivery_key_file: Path | None = None
    video_replica_delivery_storage_dir: Path | None = None
    video_replica_delivery_ttl_seconds: int = Field(default=3600, ge=120, le=7200)
    video_replica_renderful_api_key: SecretStr = SecretStr("")
    video_replica_renderful_api_key_file: Path | None = None
    # 启用的视频模型：逗号分隔的登记表 id（POLARIS_GEN_ENABLED_VIDEO_MODELS）；
    # 不配置 = gen_catalog.DEFAULT_ENABLED_VIDEO（主通道验收过的型号）。
    # 登记表没有的 id 启动时告警并忽略（gen_catalog.configure）
    gen_enabled_video_models: str = ""
    ecom_video_llm_base_url: str = ""
    ecom_video_llm_api_key: SecretStr = SecretStr("")
    ecom_video_llm_api_key_file: Path | None = None
    ecom_video_llm_model: str = "gpt-6.1-sol"
    # 单个镜头从提交到出片最多等多久（通道排队慢）。
    ecom_video_wait_seconds: float = Field(default=2400, ge=120, le=7200)
    # 同时交给视频模型的任务数上限（项目镜头和自由创作、画布的视频合在一起算）；
    # 超出的在库里排队，名额空出后自动提交。12-03 实测 16 个同时在途时单镜最慢
    # 等到 16 分钟，所以默认取保守的 12（约 3 条片子的镜头）。
    ecom_video_max_concurrent: int = Field(default=12, ge=1, le=500)
    # 同一个用户同时在做的电商视频项目数上限；超出的排队，前面的做完自动开始。
    ecom_talk_max_active_per_user: int = Field(default=3, ge=1, le=100)
    # 桌拍 / 口播的稳定性改动（12-05 小样，``ecom_talk_canon``）：空 = 关（默认，和原来
    # 一样）；canon = 只加商品定妆；full = 定妆 + 母版 + 少生成多裁切。只影响打开后
    # 新建的项目（建项目时记在项目设置的 ``stability`` 里），旧项目照旧
    ecom_talk_stability: Literal["", "canon", "full"] = ""
    # 分镜规划 / 分镜图 / 合成共用的线程数。
    ecom_video_job_workers: int = Field(default=24, ge=1, le=128)
    # 模拟通道（只用于联调和压测）：不调用视频模型，用首帧图合成一段推近镜头。
    ecom_video_mock: bool = False
    ecom_video_mock_seconds: float = Field(default=20, ge=0, le=600)
    # 首帧图备用线路（POLARIS_ECOM_FRAME_FALLBACK）：主通道生图额度不足、5xx、超时、
    # 连不上时，这一张改用 image_base_url（artflow）的改图；审核拒绝不切。备用出的
    # 图没有托管的公网地址，只给收 data URI 的视频型号（muse-video）用。默认关。
    ecom_frame_fallback: bool = False
    # 成片文件保留与清理（POLARIS_ECOM_CLEANUP_*，API 进程里的引擎每轮兜底扫描时按
    # 间隔执行）：成片完成 keep_days 天后删中间文件，保留成片、首帧、配音定稿；
    # 换音色留下的旧成片在新成片 1 天后删；失败或放弃超过 7 天的删全部中间文件；
    # 被杀留下的 .part 超过 1 天删。dry_run 只记日志不删。默认关。
    ecom_cleanup_enabled: bool = False
    ecom_cleanup_dry_run: bool = False
    ecom_cleanup_keep_days: float = Field(default=3, gt=0, le=365)
    ecom_cleanup_interval_seconds: int = Field(default=3600, ge=60, le=86400)
    # 片段原片同时硬链接在素材库（gen-assets）里：只删项目目录那一份腾不出磁盘。
    # 打开后连素材库里这些片段一起删（画布里引用到的显示「素材已删除」）。
    ecom_cleanup_library_clips: bool = False
    # 手持讲解的数据目录（对标库、场景池、话术库的运行时精简版，只放数据卷，不进仓库）。
    # 空 = 用仓库里不含样本原话的内置小表。环境变量 POLARIS_ECOM_LIBRARY_DIR。
    ecom_library_dir: Path | None = None
    video_writing_workflow_enabled: bool = False
    # 第三轮爆款文案（简报 v2）灰度：开关为真且用户在名单里（逗号分隔 user id）
    # 才走新流程；开关关时名单无效，行为与 b2199c02 一致。
    video_writing_brief_v2: bool = False
    video_writing_brief_v2_users: str = ""
    # 新流程找对标的规则预筛词表在 app/data/video_writing_screening_terms.json，
    # 这两项（逗号分隔）临时追加：面向同行的信号词 / 游戏等无关内容的词。
    video_writing_peer_terms: str = ""
    video_writing_off_topic_terms: str = ""
    # 爆款文案中断巡检（第三轮 F 线）：租约过期的 run 改为 awaiting_resume。
    video_writing_sweep_enabled: bool = True
    video_writing_library_dir: Path = Path(".data/motion-library/3b4d100ebf6c/writing")
    # W4 补充素材（v3）。免费素材库 key 只从服务器文件读（不进仓库/日志）；
    # 文件不存在或为空时该来源自动关闭，界面显示「暂未开通」。
    video_stock_pexels_key_file: Path | None = None
    video_stock_pixabay_key_file: Path | None = None
    # 无 key 兜底（CC0 / CC BY）。默认开；服务器访问被拒时按「暂不可用」处理。
    video_stock_openverse_enabled: bool = True
    video_stock_commons_enabled: bool = True
    # 素材下载缓存目录（默认 <video_editing_tasks_dir>/stock-cache），
    # 超上限按最久未用清理。
    video_stock_cache_dir: Path | None = None
    video_stock_cache_max_bytes: int = Field(default=1_073_741_824, ge=0)
    # 磁盘清理（B14，editing-maintenance 执行）：间隔 0 = 关闭。
    video_media_cleanup_interval_seconds: int = Field(default=3600, ge=0)
    # 未被作品引用的封面候选保留天数。
    video_cover_candidate_retention_days: float = Field(default=14, gt=0)
    # 作品海报缓存上限，超过按最近访问时间淘汰（随时可重新生成）。
    video_poster_cache_max_bytes: int = Field(default=536_870_912, ge=0)
    # 免费视频空镜：现有剪辑流水线把任何视频素材都按「录屏」整段播放，
    # 空镜会盖住人物，所以默认只取图片；剪辑线支持视频进图片槽后再打开。
    video_stock_include_video: bool = False
    # AI 配图（7 积分/张）。默认关，dev/灰度显式开启。
    video_supplement_ai_image_enabled: bool = False
    video_supplement_ai_image_max_per_video: int = Field(default=6, ge=1, le=6)
    # MG 动效成片后叠加（只对选了 MG 的 bihuo 成套模板任务生效）。默认关。
    video_supplement_mg_enabled: bool = False
    video_editing_lease_seconds: int = Field(default=120, ge=30, le=600)
    video_editing_subprocess_timeout: int = Field(default=3600, ge=30, le=14400)
    video_cosyvoice_enabled: bool = False
    # 「新建声音克隆」单独的开关（用户 11-28 决定保持关闭）。只管新建；已有克隆声音的
    # 列表、试听与口播合成仍只看 video_cosyvoice_enabled。
    video_voice_clone_enabled: bool = False
    video_cosyvoice_api_key: SecretStr = SecretStr("")
    video_cosyvoice_platform: Literal["qianwen", "bailian_beijing", "dashscope"] = (
        "qianwen"
    )
    video_cosyvoice_workspace_id: str = ""
    video_cosyvoice_model: Literal["cosyvoice-v3.5-flash"] = "cosyvoice-v3.5-flash"

    @field_validator("video_cosyvoice_workspace_id")
    @classmethod
    def valid_cosyvoice_workspace(cls, value: str) -> str:
        if value and not re.fullmatch(r"[A-Za-z0-9-]{1,80}", value):
            raise ValueError("Invalid CosyVoice workspace ID")
        return value

    wuye_api_key: SecretStr = SecretStr("")
    yiyuan_api_key: SecretStr = SecretStr("")
    video_media_dir: Path = (
        Path(__file__).resolve().parents[1] / ".data" / "video-studio"
    )

    legacy_detail_api_url: Literal["", "http://api:8000", "http://legacy-api:8000"] = ""
    domestic_detail_native_creation_enabled: bool = True
    ecommerce_startup_recovery_enabled: bool = True
    # Metrics remain disabled unless an operator provisions a dedicated scrape
    # token. Never expose request telemetry anonymously on the public edge.
    metrics_token: SecretStr = SecretStr("")
    environment: Literal["development", "test", "production"] = "development"
    auth_mode: Literal["development", "external"] = "development"
    supertokens_connection_uri: str = "http://localhost:3567"
    supertokens_api_key: SecretStr = SecretStr("")
    supertokens_api_domain: str = "https://www.jgshai.cn"
    supertokens_website_domain: str = "https://www.jgshai.cn"
    supertokens_api_base_path: str = "/api/auth"
    supertokens_website_base_path: str = "/auth"
    supertokens_cookie_secure: bool = True
    supertokens_cookie_same_site: Literal["lax", "none", "strict"] = "lax"
    auth_smtp_host: str = ""
    auth_smtp_port: int = Field(default=587, ge=1, le=65535)
    auth_smtp_username: str = ""
    auth_smtp_password: SecretStr = SecretStr("")
    auth_smtp_secure: bool = False
    auth_email_from_name: str = "Polaris Commerce Studio"
    auth_email_from_address: str = ""
    announcement_admin_emails: list[str] = Field(default_factory=list)
    development_user_id: str = "usr_development"
    development_user_email: str = "admin@example.com"
    development_workspace_id: str = "ws_development"
    development_workspace_name: str = "开发工作区"
    access_url_secret: str = "development-access-url-secret-change-me"
    database_url: str = (
        "postgresql+psycopg://polaris:polaris_dev_only@localhost:5432/polaris"
    )
    # Keep connection use bounded per process. Production overrides these
    # values because Celery creates one engine in each worker child.
    database_pool_size: int = Field(default=5, ge=1, le=50)
    database_max_overflow: int = Field(default=10, ge=0, le=50)
    database_pool_timeout_seconds: float = Field(default=5, gt=0, le=60)
    database_pool_recycle_seconds: int = Field(default=1800, ge=60, le=86400)
    auto_create_schema: bool = False
    storage_backend: Literal["local", "s3"] = "s3"
    storage_dir: Path = Path("backend/.data/storage")
    s3_endpoint_url: str | None = "http://localhost:9000"
    s3_region: str = "us-east-1"
    s3_access_key: str = "polaris_minio"
    s3_secret_key: str = "polaris_minio_dev_only"
    s3_bucket: str = "polaris-assets"
    s3_auto_create_bucket: bool = True
    asset_access_url_mode: Literal["auto", "same_origin"] = "auto"
    auto_process_jobs: bool = True
    task_dispatcher: Literal["inline", "celery"] = "celery"
    task_runner: Literal["mock", "tengli"] = "mock"
    product_image_provider_enabled: bool = Field(default=False)
    reference_remix_provider_enabled: bool = Field(default=False)
    model_pose_transfer_provider_enabled: bool = Field(default=False)
    creative_image_provider_enabled: bool = Field(default=False)
    amazon_visual_suite_provider_enabled: bool = Field(default=False)
    domestic_main_image_provider_enabled: bool = Field(default=False)
    aurora_execution_mode: Literal[
        "sequential_v017",
        "sequential_v20",
        "parallel_v20",
        "parallel_v20_calibrated",
    ] = "sequential_v20"
    aurora_max_transient_retries: int = Field(default=2, ge=0, le=2)
    aurora_retry_backoff_base_seconds: float = Field(default=2, ge=0, le=30)
    aurora_retry_backoff_max_seconds: float = Field(default=30, ge=0, le=300)
    # Troubleshooting switch.  When enabled, a planner response that could not be
    # decoded into an object also stores a bounded head/tail excerpt under the
    # job item's `aurora_gateway_diagnostics`, so the next investigation can see
    # what the model actually returned.  Keep it off in normal operation.
    diagnostic_content_sample: bool = Field(default=False)
    development_provider_env_file: Path = Field(
        default_factory=default_development_provider_env_file
    )
    aurora_work_root: Path = Field(default_factory=default_aurora_work_root)
    aurora_v20_skill_root: Path = Field(default_factory=default_aurora_v20_skill_root)
    crossborder_detail_provider_enabled: bool = Field(default=False)
    mock_job_delay_seconds: float = Field(default=0.35, ge=0, le=10)
    tengli_api_key: SecretStr = SecretStr("")
    tengli_base_url: str = "https://api.jgshai.cn"
    tengli_image_model: str = "gpt-image-2"
    tengli_vision_model: str = "gpt-5.6-terra"
    analysis_api_key: SecretStr = SecretStr("")
    analysis_base_url: str = "https://api.ooapi.cc"
    # `gpt-5.5` stopped serving on this relay (HTTP 502 "Upstream access
    # forbidden"), and `gpt-5.6-luna` now answers 503 or not at all.  A live
    # probe against the production relay on 2026-09-16 returned a healthy
    # completion for `gpt-5.6-sol`, so that is the shipped default.  The relay
    # rotates models without notice: change POLARIS_ANALYSIS_MODEL to move the
    # model instead of editing this default.
    analysis_model: str = "gpt-5.6-sol"
    # Main-image planning only (one-pass authored plan and native-fast
    # identity).  Empty keeps the shared analysis/failover models above, so
    # every other feature and an unset deployment behave exactly as before.
    # main_image_failover_planner_model applies to failover routes only, for a
    # failover account whose model catalogue differs from the primary's;
    # empty there falls back to main_image_planner_model.
    main_image_planner_model: str = ""
    main_image_failover_planner_model: str = ""
    analysis_timeout_seconds: float = Field(default=600, gt=0, le=1800)
    planner_streaming_enabled: bool = False
    planner_recovery_enabled: bool = False
    planner_transient_retries: int = Field(default=1, ge=0, le=1)
    planner_retry_backoff_seconds: float = Field(default=2, ge=0, le=10)
    planner_primary_timeout_seconds: float = Field(default=300, ge=30, le=600)
    # Per-call cap for page/style/set review calls (observed 20-140 s).  A hung
    # route fails over after this instead of holding the page for the full
    # planner budget.  Unset falls back to the general planner timeout.
    planner_review_timeout_seconds: float | None = Field(default=180, ge=30, le=900)
    image_api_key: SecretStr = SecretStr("")
    image_base_url: str = "https://api.artflow.vip"
    image_model: str = "gpt-image-2.5-flare"
    # Optional second OpenAI-compatible route. The primary analysis/image
    # settings above remain intact; this route is only used when explicitly
    # enabled and can be placed first through provider_rotation_order.
    provider_failover_enabled: bool = False
    provider_failover_api_key: SecretStr = SecretStr("")
    provider_failover_base_url: str = "https://api.jgshai.cn"
    provider_failover_model: str = "gpt-5.6-sol"
    provider_failover_image_model: str = "gpt-image-2"
    # Comma-separated route names; "failover-*" expands to every numbered
    # failover key (failover-1, failover-2, ...) in key order.
    provider_rotation_order: str = "primary,failover"
    # Opt in only on the isolated one-click replica API/worker.
    replica_image_failover_enabled: bool = False
    replica_image_failover_concurrency: int = Field(default=4, ge=1, le=20)
    # 出图备用通道（POLARIS_IMAGE_FAILOVER_ROUTES，JSON 数组，按顺序排在主通道
    # image_base_url 后面）：主图、详情、复刻出图都用。每项
    # {"name", "base_url", "api_key_file", "model", "concurrency",
    #  可选 "size_map": {"请求尺寸": "发给该通道的尺寸"}, "quality_map": {...},
    #  "omit_fields": ["input_fidelity", ...]}。
    # 只有「没被受理」的失败（连不上、429、502/503 没出图、overloaded / no available
    # accounts 之类）才换下一条；已受理但结果未知的照旧不重发。配置了它就不再用
    # 上面 replica_image_failover_* 的自家中转备用；留空 = 和原来完全一样。
    image_failover_routes: str = ""
    tengli_smoke_budget_usd: float = Field(
        default=200,
        gt=0,
        le=MAX_PROVIDER_ALLOWANCE,
    )
    provider_quota_enabled: bool = Field(default=True)
    workspace_credit_enforcement_enabled: bool = Field(default=False)
    workspace_credit_pilot_ids: list[str] = Field(default_factory=list)
    credit_payments_enabled: bool = False
    credit_epay_pid: str = ""
    credit_epay_active_key_id: str = ""
    credit_epay_keys: dict[str, SecretStr] = Field(default_factory=dict)
    credit_epay_base_url: str = "https://pay.jgshai.cn"
    credit_epay_notify_url: str = "https://www.jgshai.cn/api/v1/payments/epay/notify"
    credit_epay_return_url: str = "https://www.jgshai.cn/account"

    @field_validator("workspace_credit_pilot_ids")
    @classmethod
    def validate_credit_pilot_ids(cls, value: list[str]) -> list[str]:
        if any(re.fullmatch(r"ws_[A-Za-z0-9_-]{1,37}", item) is None for item in value):
            raise ValueError("credit pilot requires exact workspace IDs")
        return list(dict.fromkeys(value))

    tengli_daily_budget_usd: float = Field(
        default=0,
        ge=0,
        le=MAX_PROVIDER_ALLOWANCE,
    )
    tengli_monthly_budget_usd: float = Field(
        default=0,
        ge=0,
        le=MAX_PROVIDER_ALLOWANCE,
    )
    tengli_daily_request_limit: int = Field(
        default=0,
        ge=0,
        le=MAX_PROVIDER_ALLOWANCE,
    )
    tengli_planner_reserve_micros: int = Field(
        default=250_000,
        ge=1,
        le=2_000_000,
    )
    xinghe_concurrency: int = Field(default=6, ge=1, le=3000)
    # Fleet-wide cap on in-flight upstream image requests, shared through Redis
    # by every API and Celery process. 3000 meant "unlimited"; 40 is two full
    # detail batches (xinghe_concurrency=20) and stays below the supplier's
    # observed burst tolerance. Raise only together with the supplier quota.
    image_global_concurrency: int = Field(default=40, ge=1, le=3000)
    replica_analysis_concurrency: int = Field(default=4, ge=1, le=16)
    # Kept for compatibility with existing deployment environments. Exact
    # sessions now use the current protocol in every workspace.
    replica_exact_compact_workspaces: tuple[str, ...] = ()
    xinghe_medium_price_micros: int = Field(default=45_000, ge=0)
    xinghe_high_price_micros: int = Field(default=90_000, ge=0)
    xinghe_skill_root: Path = Field(default_factory=default_xinghe_skill_root)
    celery_broker_url: str = "redis://localhost:6379/0"
    celery_result_backend: str = "redis://localhost:6379/1"
    # Per-queue Celery soft limits (seconds). The hard limit is soft + grace.
    # Derived from upstream timeouts: one image call may take 600 s and is
    # retried up to twice with backoff (~1.9 ks); planning adds analysis
    # (600 s). Editing renders are bounded by video_editing_subprocess_timeout.
    celery_soft_time_limit_image_seconds: int = Field(default=2400, ge=60, le=86400)
    celery_soft_time_limit_detail_seconds: int = Field(default=3600, ge=60, le=86400)
    celery_soft_time_limit_replica_seconds: int = Field(default=3000, ge=60, le=86400)
    celery_soft_time_limit_editing_seconds: int = Field(default=4200, ge=60, le=86400)
    celery_soft_time_limit_planning_seconds: int = Field(default=1800, ge=60, le=86400)
    celery_soft_time_limit_cancel_seconds: int = Field(default=300, ge=30, le=3600)
    celery_time_limit_grace_seconds: int = Field(default=120, ge=10, le=3600)
    # Per-account running-job caps (image jobs per workspace, video
    # generations per user). 0 disables; production compose sets 3 and 1.
    user_active_image_job_limit: int = Field(default=0, ge=0, le=1000)
    user_active_video_job_limit: int = Field(default=0, ge=0, le=1000)
    # Fixed-window request rate limiting in Redis; fails open without Redis.
    rate_limit_enabled: bool = False
    rate_limit_redis_url: str | None = None
    rate_limit_window_seconds: int = Field(default=60, ge=1, le=3600)
    rate_limit_per_ip: int = Field(default=1800, ge=0, le=1_000_000)
    rate_limit_per_user: int = Field(default=600, ge=0, le=1_000_000)
    # Peers whose X-Forwarded-For is trusted (Caddy on the Docker network).
    rate_limit_trusted_proxies: list[str] = Field(
        default_factory=lambda: [
            "127.0.0.0/8",
            "::1/128",
            "10.0.0.0/8",
            "172.16.0.0/12",
            "192.168.0.0/16",
            "fc00::/7",
        ]
    )
    max_upload_bytes: int = Field(default=20 * 1024 * 1024, ge=1)
    max_image_pixels: int = Field(default=40_000_000, ge=1)
    justone_api_token: SecretStr = SecretStr("")
    ecommerce_browser_fallback: bool = False
    # Server-side policy switch only; domestic adapters fail closed when true.
    # This does not configure a proxy or permit automatic direct fallback.
    ecommerce_proxy_enabled: bool = False
    ecommerce_browser_timeout_ms: int = Field(default=30_000, ge=5_000, le=90_000)
    # Human-assisted production login is fail-closed and must be explicitly enabled.
    ecommerce_login_enabled: bool = False
    ecommerce_login_transport: Literal["local_visible", "headless_qr"] = "local_visible"
    # When enabled, every account login must be dispatched to its explicitly
    # enrolled workstation worker.  This prevents the API host (for example a
    # Hong Kong production VM) from ever opening a fallback browser session.
    ecommerce_login_require_worker: bool = False
    ecommerce_login_session_timeout_seconds: int = Field(default=600, ge=60, le=1800)
    ecommerce_session_dir: Path = Field(default_factory=default_ecommerce_session_dir)
    ecommerce_1688_session_dir: Path = Field(
        default_factory=default_ecommerce_1688_session_dir
    )
    ecommerce_jd_session_dir: Path = Field(
        default_factory=default_ecommerce_jd_session_dir
    )
    ecommerce_pinduoduo_session_dir: Path = Field(
        default_factory=default_ecommerce_pinduoduo_session_dir
    )
    # Local browser workers use short-lived, scope-bound enrollment/session
    # tokens.  These values are deliberately bounded to keep credentials
    # useful only for a narrow handoff window.
    ecommerce_worker_enrollment_ttl_seconds: int = Field(default=600, ge=60, le=1800)
    ecommerce_worker_token_ttl_seconds: int = Field(default=900, ge=60, le=3600)
    ecommerce_worker_recovery_token_ttl_seconds: int = Field(
        default=2_592_000, ge=86_400, le=31_536_000
    )
    ecommerce_worker_heartbeat_timeout_seconds: int = Field(default=90, ge=30, le=600)
    ecommerce_worker_task_lease_ttl_seconds: int = Field(default=900, ge=60, le=3600)
    retention_enabled: bool = False
    retention_days: int = Field(default=30, ge=30, le=30)
    retention_interval_seconds: int = Field(default=3600, ge=60, le=86400)
    retention_batch_size: int = Field(default=100, ge=1, le=1000)
    cors_origins: list[str] = Field(
        default_factory=lambda: [
            "http://localhost:3000",
            "http://localhost:3001",
        ]
    )

    @field_validator("image_failover_routes")
    @classmethod
    def validate_image_failover_routes(cls, value: str) -> str:
        parse_image_failover_routes(value)
        return value

    @field_validator("xinghe_concurrency", "image_global_concurrency", mode="before")
    @classmethod
    def parse_xinghe_concurrency(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("Image concurrency must be an integer from 1 through 3000")
        if isinstance(value, int):
            return value
        if isinstance(value, str):
            try:
                return int(value)
            except ValueError:
                pass
        return value

    @field_validator("announcement_admin_emails")
    @classmethod
    def normalize_announcement_admin_emails(cls, values: list[str]) -> list[str]:
        normalized: list[str] = []
        for value in values:
            email = value.strip().casefold()
            local, separator, domain = email.partition("@")
            if (
                not local
                or separator != "@"
                or not domain
                or "." not in domain
                or any(character.isspace() for character in email)
            ):
                raise ValueError("announcement admin emails must be valid addresses")
            if email not in normalized:
                normalized.append(email)
        return normalized

    def validate_runtime_safety(self) -> None:
        if (
            not self.domestic_detail_native_creation_enabled
            and not self.legacy_detail_api_url
        ):
            raise RuntimeError(
                "Domestic detail creation rollback requires its frozen API"
            )
        required_smtp = {
            "POLARIS_AUTH_SMTP_HOST": self.auth_smtp_host,
            "POLARIS_AUTH_SMTP_USERNAME": self.auth_smtp_username,
            "POLARIS_AUTH_SMTP_PASSWORD": self.auth_smtp_password.get_secret_value(),
            "POLARIS_AUTH_EMAIL_FROM_ADDRESS": self.auth_email_from_address,
        }
        smtp_configured = any(required_smtp.values())
        missing_smtp = [name for name, value in required_smtp.items() if not value]
        if smtp_configured and missing_smtp:
            raise RuntimeError(
                "transaction email configuration is incomplete: "
                + ", ".join(missing_smtp)
            )
        if self.environment != "production":
            return
        if self.auth_mode == "development":
            raise RuntimeError(
                "production must not use development authentication mode"
            )
        if self.task_dispatcher != "celery":
            raise RuntimeError(
                "production ecommerce tasks must use the independent worker"
            )
        if self.auto_create_schema:
            raise RuntimeError("production must not auto-create the database schema")
        if self.storage_backend != "s3":
            raise RuntimeError("production assets must use durable object storage")
        if self.s3_auto_create_bucket:
            raise RuntimeError(
                "production object storage buckets must be provisioned ahead of time"
            )
        if self.ecommerce_proxy_enabled:
            raise RuntimeError("domestic ecommerce traffic must remain direct-only")
        if (
            self.ecommerce_login_enabled
            and self.ecommerce_login_transport != "headless_qr"
        ):
            raise RuntimeError(
                "production ecommerce login must use the protected "
                "headless_qr transport"
            )
        if not self.supertokens_cookie_secure:
            raise RuntimeError("production SuperTokens cookies must use Secure")
        if not self.supertokens_api_domain.startswith("https://"):
            raise RuntimeError("production SuperTokens API domain must use HTTPS")
        if not self.supertokens_website_domain.startswith("https://"):
            raise RuntimeError("production SuperTokens website domain must use HTTPS")
        if not self.supertokens_api_key.get_secret_value():
            raise RuntimeError("production SuperTokens Core API key is required")
        if not smtp_configured:
            raise RuntimeError("production transaction email SMTP is required")
        if not self.announcement_admin_emails:
            raise RuntimeError(
                "production announcement admin email allowlist is required"
            )
        forbidden_secrets = {
            "polaris_minio_dev_only",
            "development-access-url-secret-change-me",
        }
        if self.s3_secret_key in forbidden_secrets:
            raise RuntimeError(
                "production S3 secret key must not use a development placeholder"
            )
        if self.access_url_secret in forbidden_secrets:
            raise RuntimeError(
                "production access URL secret must not use a development placeholder"
            )
