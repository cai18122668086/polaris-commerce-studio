"""Reference evidence, editorial analysis and declared facts are different objects."""

from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from .video_studio_schemas import StrictVideoModel, VideoWritingOrigin


class ReferenceSentence(StrictVideoModel):
    id: str
    text: str


class SourceMetrics(StrictVideoModel):
    """Public counts captured with the post; never a play-through rate."""

    platform: Literal["douyin", "xiaohongshu", "bilibili"]
    title: str = Field(default="", max_length=200)
    author_name: str | None = Field(default=None, max_length=200)
    author_follower_count: int | None = Field(default=None, ge=0)
    duration_seconds: float | None = Field(default=None, ge=0)
    posted_at: str | None = Field(default=None, max_length=40)
    like_count: int | None = Field(default=None, ge=0)
    comment_count: int | None = Field(default=None, ge=0)
    collect_count: int | None = Field(default=None, ge=0)
    share_count: int | None = Field(default=None, ge=0)
    view_count: int | None = Field(default=None, ge=0)
    readings: list[str] = Field(default_factory=list, max_length=6)


class WritingReference(StrictVideoModel):
    reference_id: UUID
    original_text: str = Field(min_length=1, max_length=6000)
    source_url: str = ""
    source_note: str = ""
    source_project_revision: int | None = Field(default=None, ge=1)
    sentences: list[ReferenceSentence]
    source_metrics: SourceMetrics | None = None
    visual_evidence: Literal["not_provided"] = "not_provided"
    interaction_evidence: Literal["not_provided", "public_counts"] = "not_provided"


class FactItem(StrictVideoModel):
    id: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")
    category: Literal["identity", "product", "story"]
    label: str = Field(min_length=1, max_length=100)
    value: str | None = Field(default=None, max_length=1000)
    status: Literal["user_declared", "unknown"] = "unknown"
    source_note: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def known_value(self) -> Self:
        if self.status == "unknown" and self.value:
            raise ValueError("Unknown facts must not carry a usable value")
        if self.status == "user_declared" and not (self.value or "").strip():
            raise ValueError("Declared facts require a value")
        return self


class WritingFacts(StrictVideoModel):
    facts: list[FactItem] = Field(min_length=1, max_length=60)
    forbidden_terms: list[str] = Field(default_factory=list, max_length=100)
    restricted_claims: list[Literal["price", "net_quantity", "health_effect"]] = Field(
        default_factory=list
    )

    @model_validator(mode="after")
    def unique_ids(self) -> Self:
        if len({f.id for f in self.facts}) != len(self.facts):
            raise ValueError("Fact IDs must be unique")
        if any(not term.strip() or len(term) > 100 for term in self.forbidden_terms):
            raise ValueError("Forbidden terms must be nonempty and bounded")
        return self


class AnalysisSection(StrictVideoModel):
    id: str = Field(min_length=1, max_length=80)
    first_sentence_id: str
    last_sentence_id: str
    function: str = Field(min_length=1, max_length=100)
    explanation: str = Field(min_length=1, max_length=1200)
    technique: str = Field(default="", max_length=200)
    emotion: str = Field(default="", max_length=60)


HookType = Literal[
    "痛点提问",
    "反常识",
    "结果前置",
    "身份代入",
    "悬念设问",
    "数字清单",
    "冲突对比",
    "利益承诺",
    "情绪共鸣",
    "场景代入",
    "其他",
]


class HookAnalysis(StrictVideoModel):
    sentence_ids: list[str] = Field(min_length=1, max_length=5)
    type: HookType
    technique: str = Field(min_length=1, max_length=200)
    why: str = Field(min_length=1, max_length=400)


class ExpressionTechnique(StrictVideoModel):
    name: str = Field(min_length=1, max_length=40)
    sentence_id: str
    quote: str = Field(min_length=1, max_length=300)
    effect: str = Field(min_length=1, max_length=300)
    how_to_reuse: str = Field(min_length=1, max_length=300)


class AudienceInsight(StrictVideoModel):
    who: str = Field(min_length=1, max_length=200)
    pain_points: list[str] = Field(default_factory=list, max_length=8)
    desire: str = Field(default="", max_length=200)


class ConversionCue(StrictVideoModel):
    sentence_id: str
    kind: Literal["关注", "点赞", "收藏", "评论", "转发", "下单", "私信", "其他"]
    note: str = Field(min_length=1, max_length=200)


class ReplaceSlot(StrictVideoModel):
    """A place in the source the user must fill with their own fact."""

    id: str = Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")
    category: Literal["identity", "product", "story"]
    sentence_id: str
    source_quote: str = Field(min_length=1, max_length=300)
    label: str = Field(min_length=1, max_length=40)
    question: str = Field(min_length=1, max_length=120)


class SourceClaim(StrictVideoModel):
    sentence_id: str
    quote: str = Field(min_length=1, max_length=1000)
    category: Literal["identity", "product", "story", "promise", "rights"]
    handling: Literal["requires_user_fact", "must_replace", "do_not_copy"]
    reason: str = Field(min_length=1, max_length=600)


class WritingAnalysis(StrictVideoModel):
    schema_version: Literal[
        "tengli.writing-analysis/1", "tengli.writing-analysis/2"
    ] = "tengli.writing-analysis/2"
    topic: str = Field(min_length=1, max_length=300)
    hook_sentence_ids: list[str] = Field(min_length=1, max_length=10)
    sections: list[AnalysisSection] = Field(min_length=1, max_length=60)
    source_claims: list[SourceClaim] = Field(default_factory=list, max_length=100)
    reusable_structure: list[str] = Field(min_length=1, max_length=30)
    limitations: list[str] = Field(min_length=1, max_length=30)
    title_formula: str = Field(default="", max_length=200)
    hook: HookAnalysis | None = None
    expressions: list[ExpressionTechnique] = Field(default_factory=list, max_length=10)
    audience: AudienceInsight | None = None
    conversion: list[ConversionCue] = Field(default_factory=list, max_length=8)
    replace_slots: list[ReplaceSlot] = Field(default_factory=list, max_length=20)
    why_hot: list[str] = Field(default_factory=list, max_length=6)
    visual_review: Literal["not_provided"] = "not_provided"
    cross_account_comparison: Literal["not_provided"] = "not_provided"
    interaction_analysis: Literal["not_provided", "public_counts"] = "not_provided"
    # 第三轮：转写后复核用（可空，旧拆解没有）。
    audience_type: Literal["consumer", "peer", "other"] | None = Field(
        default=None,
        description="这条内容说给谁听：consumer=普通消费者/顾客；"
        "peer=同行、商家、想开店或做账号的人；other=其他",
    )
    speaker_type: Literal["merchant", "creator", "other"] | None = Field(
        default=None,
        description="谁在说：merchant=商家/店主/店员介绍自己的店或产品；"
        "creator=博主、达人、顾客分享体验或测评；other=其他",
    )
    genre: (
        Literal[
            "门店介绍",
            "单品特写",
            "探店体验",
            "选购避坑",
            "活动促销",
            "老板故事",
            "顾客案例",
            "问答",
            "同行经验",
            "其他",
        ]
        | None
    ) = Field(default=None, description="体裁，只能选给定的一项")


class WritingComparison(StrictVideoModel):
    """What 2–3 analysed benchmarks share; the user picks the main one."""

    schema_version: Literal["tengli.writing-comparison/1"] = (
        "tengli.writing-comparison/1"
    )
    common_hooks: list[str] = Field(min_length=1, max_length=6)
    common_structure: list[str] = Field(min_length=1, max_length=10)
    common_expressions: list[str] = Field(default_factory=list, max_length=8)
    differences: list[str] = Field(default_factory=list, max_length=8)
    template_reuse: str = Field(default="", max_length=300)
    recommended_reference_document_id: str
    recommendation_reason: str = Field(min_length=1, max_length=400)


WritingDraftMode = Literal["structure", "shadow"]


class SpokenDraftLine(StrictVideoModel):
    text: str = Field(min_length=1, max_length=1500)
    fact_ids: list[str] = Field(default_factory=list, max_length=60)


class DraftSentence(SpokenDraftLine):
    reference_sentence_id: str
    rewritten_for: Literal["fact_replacement", "must_replace", "unchanged_structure"]


class FactReplacement(StrictVideoModel):
    category: Literal["identity", "product", "story"]
    original: str = Field(min_length=1, max_length=300)
    replacement: str = Field(min_length=1, max_length=1000)
    fact_id: str


PublishPlatform = Literal["douyin", "xiaohongshu"]


class DraftContent(StrictVideoModel):
    title: str = Field(min_length=1, max_length=80)
    # 发布用的标题和正文（v3）。旧稿没有这两项，读取时为空字符串；新写的稿由
    # validate_publish 检查平台字数、话题标签和事实约束。
    publish_title: str = Field(
        default="",
        max_length=80,
        description="发布标题：口语、有钩子，按平台字数上限，不含话题标签",
    )
    publish_body: str = Field(
        default="",
        max_length=2000,
        description="发布正文：可直接粘贴发布，末尾带3到6个#话题标签",
    )
    benchmark_brands: list[str] = Field(
        default_factory=list,
        max_length=30,
        description="参考原文和对标标题里出现的品牌、店名、商品名、作者名，逐字照抄",
    )
    replacements: list[FactReplacement] = Field(default_factory=list, max_length=100)
    missing_facts: list[str] = Field(default_factory=list, max_length=60)
    warnings: list[str] = Field(default_factory=list, max_length=30)


class WritingDraft(DraftContent):
    schema_version: Literal["tengli.fact-mapped-draft/1"] = "tengli.fact-mapped-draft/1"
    sentences: list[DraftSentence] = Field(min_length=1, max_length=100)


class StructureDraftLine(SpokenDraftLine):
    analysis_section_id: str


class WritingStructureDraft(DraftContent):
    schema_version: Literal["tengli.structure-draft/1"] = "tengli.structure-draft/1"
    sentences: list[StructureDraftLine] = Field(min_length=1, max_length=100)


class WritingBriefDraft(DraftContent):
    """第三轮 brief 模式：按简报写的口播稿，一行一句，没有对标段落或原句映射。"""

    schema_version: Literal["tengli.brief-draft/1"] = "tengli.brief-draft/1"
    sentences: list[SpokenDraftLine] = Field(min_length=1, max_length=100)
    angle_id: str = Field(default="", max_length=40)


class WritingVersionSources(StrictVideoModel):
    origin: VideoWritingOrigin
    reference: WritingReference
    analysis: WritingAnalysis
    facts: WritingFacts
    draft: WritingDraft | WritingStructureDraft


class WritingDocumentResponse(StrictVideoModel):
    id: UUID
    project_id: UUID
    kind: Literal["reference", "analysis", "facts", "draft"]
    body: dict
    body_sha256: str
    rules_release: str
    reference_document_id: UUID | None
    analysis_document_id: UUID | None
    facts_document_id: UUID | None
    assistance_task_id: UUID | None
    created_at: datetime
    review: Literal["unreviewed"]


class WritingDocumentPage(StrictVideoModel):
    items: list[WritingDocumentResponse]
    linked_documents: list[WritingDocumentResponse]
    next_before_id: UUID | None


class SaveWritingReference(StrictVideoModel):
    request_id: UUID
    project_id: UUID
    expected_revision: int = Field(ge=1)
    reference_id: UUID


class SaveWritingFacts(StrictVideoModel):
    request_id: UUID
    project_id: UUID
    body: WritingFacts


class WritingTaskRequest(StrictVideoModel):
    request_id: UUID
    project_id: UUID
    expected_revision: int = Field(ge=1)
    kind: Literal["ref_analysis", "fact_draft", "ref_compare"]
    reference_document_id: UUID
    analysis_document_id: UUID | None = None
    # ref_compare only: the 2–3 saved analyses to compare.
    analysis_document_ids: list[UUID] = Field(default_factory=list, max_length=3)
    # fact_draft only: 1+ asks for a different opening hook than version 0.
    variant: int = Field(default=0, ge=0, le=6)
    facts_document_id: UUID | None = None
    draft_mode: WritingDraftMode | None = None
    target_duration_seconds: int | None = Field(default=None, ge=5, le=300)
    presentation: Literal["on_camera", "hands_only", "unspecified"] = "unspecified"
    # fact_draft only: where the title and body will be published. Omitted
    # keeps the idempotency key of older requests; the reference's platform
    # (else 抖音) is used then.
    platform: PublishPlatform | None = None

    @model_validator(mode="after")
    def duration_basis(self) -> Self:
        if self.kind == "ref_analysis" and (
            self.analysis_document_id
            or self.facts_document_id
            or self.target_duration_seconds is not None
            or self.draft_mode is not None
        ):
            raise ValueError("Reference analysis takes its source only")
        if (self.kind == "ref_compare") != bool(self.analysis_document_ids):
            raise ValueError("Comparison takes 2–3 analyses and nothing else")
        if self.kind == "ref_compare" and (
            len(set(self.analysis_document_ids)) != len(self.analysis_document_ids)
            or len(self.analysis_document_ids) < 2
        ):
            raise ValueError("Comparison needs 2–3 distinct analyses")
        if (
            self.target_duration_seconds is not None
            and self.presentation == "unspecified"
        ):
            raise ValueError("A duration budget requires an explicit presentation type")
        return self


class SaveWritingResult(StrictVideoModel):
    request_id: UUID
    task_id: UUID


class ReviseWritingDraft(StrictVideoModel):
    request_id: UUID
    title: str = Field(min_length=1, max_length=80)
    # Omitted: keep the previous version's publish title/body.
    publish_title: str | None = Field(default=None, max_length=80)
    publish_body: str | None = Field(default=None, max_length=2000)
    # A brief-mode draft (第三轮) has plain lines: text + fact_ids only.
    sentences: list[DraftSentence | StructureDraftLine | SpokenDraftLine] = Field(
        min_length=1, max_length=100
    )


class ApplyWritingDraft(StrictVideoModel):
    request_id: UUID
    expected_revision: int = Field(ge=1)
