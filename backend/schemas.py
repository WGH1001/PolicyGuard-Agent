# -*- coding: utf-8 -*-
"""策衡（PolicyGuard）v0 基座 Pydantic 契约：租户 / 用户 / 审计。

C0 只保留登录、用户/部门管理、审计查询所需模型；业务契约在 C1 起新增。
"""
from datetime import date
from decimal import Decimal
from typing import Any, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator


class AuditLogOut(BaseModel):
    """审计日志行（GET /api/audit/logs）。"""
    id: int
    user_name: str
    role: str
    tenant_id: Optional[int] = None
    category: Optional[str] = None
    action: str
    target: Optional[str] = None
    detail: Optional[str] = None
    created_at: Optional[str] = None


class TenantOptionOut(BaseModel):
    """登录后全站下拉选项使用的精简租户视图。"""
    id: int
    code: str
    name: str
    label: str


class TenantOut(BaseModel):
    """管理员租户管理台账项。"""
    id: int
    code: str
    name: str
    is_active: bool = True
    user_count: int = 0
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class TenantCreateRequest(BaseModel):
    """POST /api/auth/tenants 新建租户请求体。"""
    name: str = Field(min_length=1, max_length=128)
    code: Optional[str] = Field(default=None, max_length=64)


class TenantUpdateRequest(BaseModel):
    """PATCH /api/auth/tenants/{tenant_id} 编辑/启停租户请求体。"""
    name: Optional[str] = Field(default=None, max_length=128)
    is_active: Optional[bool] = None


class AdminUserOut(BaseModel):
    """管理员账号台账项（绝不返回 password_hash）。"""
    id: int
    username: str
    display_name: str
    role: str
    tenant_id: int
    tenant_name: str = ''
    department_code: Optional[str] = None
    department_label: Optional[str] = None
    position_code: Optional[str] = None
    position_label: Optional[str] = None
    is_active: bool = True
    last_login_at: Optional[str] = None
    created_at: Optional[str] = None


class AdminUserCreateRequest(BaseModel):
    """POST /api/auth/users 新建账号请求体。"""
    username: str = Field(min_length=1, max_length=64)
    display_name: str = Field(default='', max_length=128)
    password: str = Field(min_length=1, max_length=128)
    role: str = 'reader'
    tenant_id: int
    department_code: Optional[str] = Field(default=None, max_length=64)
    position_code: Optional[str] = Field(default=None, max_length=64)


class AdminUserUpdateRequest(BaseModel):
    """PATCH /api/auth/users/{user_id} 编辑账号请求体。"""
    display_name: Optional[str] = Field(default=None, max_length=128)
    role: Optional[str] = None
    tenant_id: Optional[int] = None
    department_code: Optional[str] = Field(default=None, max_length=64)
    position_code: Optional[str] = Field(default=None, max_length=64)
    is_active: Optional[bool] = None


class AdminUserResetPasswordRequest(BaseModel):
    """POST /api/auth/users/{user_id}/reset-password 管理员重置密码请求体。"""
    new_password: str = Field(min_length=1, max_length=128)


# =============================================================================
# C2 · 企业档案 / 轻量画像 / 双轨智能建档契约
# =============================================================================

AttributeState = Literal['KNOWN', 'UNKNOWN', 'NOT_APPLICABLE']
SubjectType = Literal['enterprise', 'research_team']


class ResearchMetaSchema(BaseModel):
    """高校/科研团队公开学术与团队元数据（严格 9 键白名单，严禁个人隐私与财务字段）。"""
    model_config = ConfigDict(extra='forbid')

    institution: Optional[str] = Field(default=None, max_length=256)
    leader_name: Optional[str] = Field(default=None, max_length=64)
    leader_title: Optional[str] = Field(default=None, max_length=128)
    research_fields: list[str] = Field(default_factory=list)
    academic_roles: list[str] = Field(default_factory=list)
    prior_projects: list[str] = Field(default_factory=list)
    awards: list[str] = Field(default_factory=list)
    collab_enterprises: list[str] = Field(default_factory=list)
    secondary_regions: list[str] = Field(default_factory=list)


class EnterpriseCreateRequest(BaseModel):
    """POST /api/enterprises 新建企业/科研团队轻量档案请求体（严禁额外/敏感字段）。"""
    model_config = ConfigDict(extra='forbid')

    name: str = Field(min_length=1, max_length=256)
    subject_type: SubjectType = 'enterprise'
    region_code: Optional[str] = Field(default=None, max_length=16)
    industry_code: Optional[str] = Field(default=None, max_length=16)
    scale: Optional[str] = Field(default=None, max_length=64)
    policy_types: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    qualifications: list[str] = Field(default_factory=list)
    research_meta: Optional[ResearchMetaSchema] = None
    attributes: dict[str, AttributeState] = Field(default_factory=dict)


class EnterpriseUpdateRequest(BaseModel):
    """PATCH /api/enterprises/{id} 更新轻量字段请求体。"""
    model_config = ConfigDict(extra='forbid')

    name: Optional[str] = Field(default=None, min_length=1, max_length=256)
    subject_type: Optional[SubjectType] = None
    region_code: Optional[str] = Field(default=None, max_length=16)
    industry_code: Optional[str] = Field(default=None, max_length=16)
    scale: Optional[str] = Field(default=None, max_length=64)
    policy_types: Optional[list[str]] = Field(default=None)
    keywords: Optional[list[str]] = Field(default=None)
    qualifications: Optional[list[str]] = Field(default=None)
    research_meta: Optional[ResearchMetaSchema] = None
    attributes: Optional[dict[str, AttributeState]] = None


class SmartIntakeRequest(BaseModel):
    """POST /api/enterprises/smart-intake 双轨智能建档请求体（仅返回草稿）。"""
    model_config = ConfigDict(extra='forbid')

    name: Optional[str] = Field(default=None, max_length=256)
    intro: Optional[str] = Field(default=None)
    source_url: Optional[str] = Field(default=None, max_length=1024)
    subject_type: SubjectType = 'enterprise'


class ProfileConfirmRequest(BaseModel):
    """POST /api/enterprises/{id}/profile/confirm 人工确认画像请求体。"""
    model_config = ConfigDict(extra='forbid')

    subject_type: Optional[SubjectType] = None
    region_code: str = Field(min_length=1, max_length=16)
    industry_code: Optional[str] = Field(default=None, max_length=16)
    scale: Optional[str] = Field(default=None, max_length=64)
    policy_types: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    qualifications: list[str] = Field(default_factory=list)
    research_meta: Optional[ResearchMetaSchema] = None
    attributes: dict[str, AttributeState] = Field(default_factory=dict)


class EnterpriseOut(BaseModel):
    """企业/科研团队档案 + 1:1 画像输出（不返回敏感或内部租户以外字段）。"""
    id: int
    name: str
    subject_type: str = 'enterprise'
    region_code: Optional[str] = None
    region_name: Optional[str] = None
    industry_code: Optional[str] = None
    industry_name: Optional[str] = None
    scale: Optional[str] = None
    policy_types: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    qualifications: list[str] = Field(default_factory=list)
    research_meta: Optional[dict[str, Any]] = None
    attributes: dict[str, str] = Field(default_factory=dict)
    attribute_status: dict[str, str] = Field(default_factory=dict)
    provenance: dict[str, Any] = Field(default_factory=dict)
    profile_status: str = 'draft'
    is_active: bool = False
    archived_at: Optional[str] = None
    confirmed_at: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class EnterpriseListOut(BaseModel):
    """GET /api/enterprises 列表响应（limit 为 None 表示不设硬上限）。"""
    items: list[EnterpriseOut]
    used: int
    limit: Optional[int] = None
    archived_count: int = 0


class SmartIntakeDraftOut(BaseModel):
    """POST /api/enterprises/smart-intake 草稿响应。"""
    draft: dict[str, Any]
    attribute_status: dict[str, str]
    mode: Literal['dictionary', 'llm', 'dictionary_fallback']
    fallback_reason: Optional[str] = None
    provenance: dict[str, Any]
    needs_confirmation: bool = True


# =============================================================================
# C4 · 确定性政策匹配与雷达契约（全程定点 Decimal 字符串序列化，严禁浮点误差）
# =============================================================================

_SCORE_QUANT = Decimal('0.0001')


def _fmt_decimal(value: Decimal) -> str:
    return format(value.quantize(_SCORE_QUANT), 'f')


class MatchScoreBreakdownOut(BaseModel):
    region: Decimal
    industry: Decimal
    policy_type: Decimal
    keyword: Decimal
    timeliness: Decimal
    decay: Decimal

    @field_serializer('region', 'industry', 'policy_type', 'keyword', 'timeliness', 'decay')
    def _serialize_dec(self, value: Decimal) -> str:
        return _fmt_decimal(value)


class MatchItemOut(BaseModel):
    policy_id: str
    title: str
    issuer: Optional[str] = None
    document_no: Optional[str] = None
    region_code: Optional[str] = None
    region_name: Optional[str] = None
    policy_type: Optional[str] = None
    source_url: Optional[str] = None
    status: str = ''
    published_at: Optional[date] = None
    effective_from: Optional[date] = None
    effective_to: Optional[date] = None
    deadline: Optional[date] = None
    relevance: Literal['strong', 'possible', 'low']
    score: Decimal
    score_breakdown: MatchScoreBreakdownOut
    matched_fields: list[str] = Field(default_factory=list)
    match_reasons: list[str] = Field(default_factory=list)
    matched_keywords: list[str] = Field(default_factory=list)
    window_closed: bool = False
    window_reason: Optional[str] = None
    content_status: str = 'link_only'
    body_status_label: Optional[str] = None
    auto_interpretation_enabled: bool = False
    eligible_subjects: Optional[list[str]] = None
    application_mode_hint: Optional[str] = None
    application_windows: list[dict[str, Any]] = Field(default_factory=list)

    @field_serializer('score')
    def _serialize_score(self, value: Decimal) -> str:
        return _fmt_decimal(value)


class MatchCountsOut(BaseModel):
    strong: int = 0
    possible: int = 0
    low: int = 0
    closed: int = 0
    closed_excluded: int = 0
    subject_excluded: int = 0
    total: int = 0


class MatchProfileSummaryOut(BaseModel):
    enterprise_id: int
    name: str
    subject_type: str = 'enterprise'
    region_code: Optional[str] = None
    region_name: Optional[str] = None
    industry_code: Optional[str] = None
    industry_name: Optional[str] = None
    scale: Optional[str] = None
    policy_types: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    qualifications: list[str] = Field(default_factory=list)
    research_meta: Optional[dict[str, Any]] = None
    profile_status: str = 'draft'
    is_active: bool = False


class MatchResponseOut(BaseModel):
    profile: MatchProfileSummaryOut
    as_of: str
    include_closed: bool = False
    counts: MatchCountsOut
    total_policies_scanned: int = 0
    items: list[MatchItemOut] = Field(default_factory=list)
    elapsed_ms: int = 0
    computed_at: Optional[str] = None


class MatchSummaryOut(BaseModel):
    active: bool = False
    confirmed: bool = False
    profile_name: Optional[str] = None
    profile_status: Optional[str] = None
    as_of: str
    counts: MatchCountsOut
    due_soon_count: int = 0
    source: Literal['snapshot', 'live', 'none'] = 'none'
    elapsed_ms: int = 0


class MatchExportIn(BaseModel):
    format: Literal['docx', 'csv'] = 'docx'
    profile_id: Optional[int] = None
    as_of: Optional[str] = None
    applicable_only: bool = True
    tiers: Optional[list[Literal['strong', 'possible', 'low']]] = None
    policy_ids: Optional[list[str]] = None
    keyword: Optional[str] = None


# ── C5: 政策详情、五段解读、引用闸门与人工复核 ────────────────────────────────────

class PolicyClauseOut(BaseModel):
    clause_id: str
    file_id: str
    seq: int
    clause_no: Optional[str] = None
    char_start: int
    char_end: int
    text: str
    page_no: Optional[str] = None
    path: Optional[str] = None


class PolicyFileSummaryOut(BaseModel):
    file_id: str
    role: Optional[str] = None
    mime_type: Optional[str] = None
    parse_status: Optional[str] = None
    source_url: Optional[str] = None
    extracted_text: Optional[str] = None


class PolicyDetailOut(BaseModel):
    policy_id: str
    title: str
    issuer: Optional[str] = None
    document_no: Optional[str] = None
    policy_type: Optional[str] = None
    region_code: Optional[str] = None
    region_name: Optional[str] = None
    source_url: Optional[str] = None
    published_at: Optional[date] = None
    effective_from: Optional[date] = None
    effective_to: Optional[date] = None
    deadline: Optional[date] = None
    status: str = 'active'
    is_non_active: bool = False
    content_status: str = 'link_only'
    body_status_label: Optional[str] = None
    auto_interpretation_enabled: bool = False
    policy_version: str = ''
    raw_text: Optional[str] = None
    files: list[PolicyFileSummaryOut] = Field(default_factory=list)
    clauses: list[PolicyClauseOut] = Field(default_factory=list)
    industries: list[str] = Field(default_factory=list)
    disclaimer: str = '仅展示基于政策原文的预检解读，不构成申报资格认定，不承诺申报通过，不替代官方审核。'


class CitationItemOut(BaseModel):
    section: str
    citation_index: int = 0
    clause_id: str
    clause_seq: Optional[int] = None
    title: Optional[str] = None
    clause_no: Optional[str] = None
    path: Optional[str] = None
    file_id: Optional[str] = None
    role: Optional[str] = None
    member_path: Optional[str] = None
    page_no: Optional[str] = None
    source_url: Optional[str] = None
    policy_status: str = 'active'
    quote: str
    char_start: int
    char_end: int
    clause_char_start: Optional[int] = None
    clause_char_end: Optional[int] = None
    status_marker: Optional[str] = None


class FactCheckItemOut(BaseModel):
    section: str
    kind: str
    token: str
    origins: list[dict[str, Any]] = Field(default_factory=list)
    literal_found: bool = False
    semantic_verified: bool = False


class InterpretationErrorOut(BaseModel):
    code: str
    message: Optional[str] = None
    section: Optional[Any] = None
    citation_index: Optional[int] = None
    kind: Optional[str] = None
    token: Optional[str] = None
    expected_marker: Optional[str] = None


class InterpretationSectionOut(BaseModel):
    section: str
    content: str
    citations: list[dict[str, Any]] = Field(default_factory=list)


class InterpretationResponseOut(BaseModel):
    policy_id: str
    policy_title: str = ''
    policy_status: str = 'active'
    is_non_active: bool = False
    content_status: str = 'full_text'
    body_status_label: Optional[str] = None
    auto_interpretation_enabled: bool = True
    policy_version: str = ''
    status: Literal['published', 'pending_review', 'absent', 'unavailable'] = 'absent'
    stale: bool = False
    sections: list[InterpretationSectionOut] = Field(default_factory=list)
    citations: list[CitationItemOut] = Field(default_factory=list)
    facts: list[FactCheckItemOut] = Field(default_factory=list)
    errors: list[InterpretationErrorOut] = Field(default_factory=list)
    review_code: Optional[str] = None
    published_at: Optional[str] = None
    updated_at: Optional[str] = None
    elapsed_ms: int = 0
    disclaimer: str = '仅展示基于政策原文的预检解读，不构成申报资格认定，不承诺申报通过，不替代官方审核。'


class ReviewTaskSummaryOut(BaseModel):
    id: int
    review_code: str
    policy_id: str
    policy_title: Optional[str] = None
    policy_status: Optional[str] = None
    review_type: str
    risk_level: str
    status: str
    error_count: int = 0
    has_hard_errors: bool = False
    assignee: Optional[str] = None
    note: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    resolved_at: Optional[str] = None
    resolved_by: Optional[str] = None


class ReviewTaskDetailOut(ReviewTaskSummaryOut):
    errors: list[InterpretationErrorOut] = Field(default_factory=list)
    facts: list[FactCheckItemOut] = Field(default_factory=list)
    summary: dict[str, Any] = Field(default_factory=dict)
    history: list[dict[str, Any]] = Field(default_factory=list)
    clauses: list[PolicyClauseOut] = Field(default_factory=list)


class ReviewListResponseOut(BaseModel):
    items: list[ReviewTaskSummaryOut] = Field(default_factory=list)
    total: int = 0
    pending_count: int = 0


class ReviewDecisionIn(BaseModel):
    action: Literal['approve', 'reject', 'request_revision', 'revise']
    note: Optional[str] = None
    revised_payload: Optional[dict[str, Any]] = None


class ReviewDecisionOut(BaseModel):
    ok: bool = True
    review: ReviewTaskDetailOut
    publishable: Optional[bool] = None
    errors: list[InterpretationErrorOut] = Field(default_factory=list)
    facts: list[FactCheckItemOut] = Field(default_factory=list)


# ── C6: 适用条件自评清单与政策问答 ────────────────────────────────────────────

class SelfCheckConditionItemOut(BaseModel):
    gold_id: str
    condition_kind: Optional[str] = None
    subject: Optional[str] = None
    article_locator: Optional[str] = None
    authority_title: Optional[str] = None
    quote: str
    char_start: Optional[int] = None
    char_end: Optional[int] = None
    clause_seq: Optional[int] = None
    clause_no: Optional[str] = None
    threshold_raw: Optional[str] = None
    threshold_unit: Optional[str] = None
    label_note: Optional[str] = None
    source_url: Optional[str] = None
    answer: Optional[Literal['yes', 'no', 'uncertain']] = None


class SelfCheckSummaryItemOut(BaseModel):
    gold_id: str
    status: Literal['no', 'uncertain']
    article_locator: Optional[str] = None
    quote: str
    char_start: Optional[int] = None
    char_end: Optional[int] = None
    clause_seq: Optional[int] = None
    clause_no: Optional[str] = None
    threshold_raw: Optional[str] = None
    threshold_unit: Optional[str] = None
    source_url: Optional[str] = None


class SelfCheckVersionOut(BaseModel):
    id: int
    version_no: int
    no_count: int = 0
    uncertain_count: int = 0
    note: Optional[str] = None
    created_by: Optional[str] = None
    created_at: Optional[str] = None


class SelfCheckResponseOut(BaseModel):
    policy_id: str
    policy_title: str
    policy_status: str = 'active'
    content_status: str = 'full_text'
    body_status_label: Optional[str] = None
    has_conditions: bool = False
    empty_message: Optional[str] = None
    items: list[SelfCheckConditionItemOut] = Field(default_factory=list)
    answers: dict[str, str] = Field(default_factory=dict)
    no_items: list[SelfCheckSummaryItemOut] = Field(default_factory=list)
    uncertain_items: list[SelfCheckSummaryItemOut] = Field(default_factory=list)
    version_no: Optional[int] = None
    history_count: int = 0
    versions: list[SelfCheckVersionOut] = Field(default_factory=list)
    disclaimer: str = '本自评清单仅用于对照政策原文逐条核对自身条件，不构成申报资格认定，不承诺申报通过，不替代官方审核。'


class SelfCheckSubmitIn(BaseModel):
    answers: dict[str, Literal['yes', 'no', 'uncertain']] = Field(default_factory=dict)
    profile_id: Optional[int] = None
    note: Optional[str] = None


class QaPolicyOptionOut(BaseModel):
    policy_id: str
    title: str
    status: str = 'active'
    region_name: Optional[str] = None


class QaSessionCreateIn(BaseModel):
    policy_id: Optional[str] = None
    title: Optional[str] = Field(default=None, max_length=160)
    is_pinned: bool = False


class QaSessionUpdateIn(BaseModel):
    title: Optional[str] = Field(default=None, max_length=160)
    is_pinned: Optional[bool] = None


class QaSessionOut(BaseModel):
    id: int
    policy_id: Optional[str] = None
    policy_title: Optional[str] = None
    policy_status: Optional[str] = None
    title: str
    is_pinned: bool = False
    pinned_at: Optional[str] = None
    record_count: int = 0
    last_message_at: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class QaSessionListOut(BaseModel):
    items: list[QaSessionOut] = Field(default_factory=list)
    total: int = 0


class QaSessionDeleteOut(BaseModel):
    ok: bool = True
    deleted_id: int
    deleted_records: int = 0
    removed_attachments: int = 0


class QaAttachmentSummaryOut(BaseModel):
    id: int
    filename: str
    file_ext: str
    file_size: int
    char_count: int = 0


class QaAttachmentOut(BaseModel):
    id: int
    policy_id: Optional[str] = None
    session_id: Optional[int] = None
    record_id: Optional[int] = None
    filename: str
    file_ext: str
    file_size: int
    char_count: int = 0
    created_at: Optional[str] = None


class QaAttachmentDeleteOut(BaseModel):
    ok: bool = True
    deleted_id: int


class QaRecordDeleteOut(BaseModel):
    ok: bool = True
    deleted_id: int
    removed_attachments: int = 0


class QaSessionClearOut(BaseModel):
    ok: bool = True
    policy_id: Optional[str] = None
    deleted_records: int = 0
    removed_attachments: int = 0


class QaReactStepOut(BaseModel):
    round: int
    action: str
    label: str
    summary: str
    observation_preview: str = ''
    duration_ms: int = 0
    ok: bool = True


class QaAskIn(BaseModel):
    question: str
    policy_id: Optional[str] = None
    session_id: Optional[int] = None
    profile_id: Optional[int] = None
    history_turns: Optional[int] = Field(default=None, ge=0)
    attachment_ids: list[int] = Field(default_factory=list)
    replace_record_id: Optional[int] = None
    enable_react: Optional[bool] = None


class QaAskStreamIn(QaAskIn):
    history_turns: Optional[int] = Field(default=None, ge=0)


class QaRecordOut(BaseModel):
    id: int
    policy_id: Optional[str] = None
    session_id: Optional[int] = None
    policy_title: Optional[str] = None
    enterprise_id: Optional[int] = None
    question: str
    question_type: Optional[str] = None
    answer: Optional[str] = None
    refused: bool = False
    refusal_reason: Optional[str] = None
    has_uncertain_semantics: bool = False
    citations: list[dict[str, Any]] = Field(default_factory=list)
    facts: list[FactCheckItemOut] = Field(default_factory=list)
    attachments: list[QaAttachmentSummaryOut] = Field(default_factory=list)
    react_steps: list[QaReactStepOut] = Field(default_factory=list)
    suggested_questions: list[str] = Field(default_factory=list)
    policy_version: Optional[str] = None
    latency_ms: Optional[int] = None
    created_at: Optional[str] = None
    disclaimer: str = '本回答仅基于政策库原文片段与已上传参考材料生成，不构成申报资格认定，不承诺申报通过，不替代官方审核。'


class QaRecordListOut(BaseModel):
    items: list[QaRecordOut] = Field(default_factory=list)
    total: int = 0


# ── C7: 关注台账、申报日历与条款变更追踪 ──────────────────────────────────────

class WatchlistClaimIn(BaseModel):
    policy_id: str
    owner: Optional[str] = None
    target_deadline: Optional[str] = None
    note: Optional[str] = None
    profile_id: Optional[int] = None


class WatchlistUpdateIn(BaseModel):
    owner: Optional[str] = None
    target_deadline: Optional[str] = None
    note: Optional[str] = None
    status: Optional[Literal['evaluating', 'preparing', 'submitted', 'completed', 'expired']] = None
    acknowledge_change: bool = False


class WatchlistSignalOut(BaseModel):
    type: str
    label: str
    status: Optional[str] = None
    related_policy_id: Optional[str] = None


class WatchlistItemOut(BaseModel):
    id: int
    enterprise_id: int
    policy_id: str
    policy_title: str
    policy_status: str = 'active'
    policy_type: Optional[str] = None
    region_name: Optional[str] = None
    document_no: Optional[str] = None
    source_url: Optional[str] = None
    policy_deadline: Optional[str] = None
    target_deadline: Optional[str] = None
    status: Literal['evaluating', 'preparing', 'submitted', 'completed', 'expired']
    status_label: str
    allowed_next_statuses: list[str] = Field(default_factory=list)
    is_terminal: bool = False
    is_expired: bool = False
    policy_inactive: bool = False
    has_change: bool = False
    change_summary: Optional[str] = None
    compare_policy_id: Optional[str] = None
    acknowledged: bool = False
    owner: Optional[str] = None
    note: Optional[str] = None
    history_count: int = 0
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class WatchlistChangeItemOut(WatchlistItemOut):
    signals: list[WatchlistSignalOut] = Field(default_factory=list)
    policy_version: Optional[str] = None


class WatchlistCountsOut(BaseModel):
    total: int = 0
    evaluating: int = 0
    preparing: int = 0
    submitted: int = 0
    completed: int = 0
    expired: int = 0
    expired_warning: int = 0
    with_changes: int = 0


class WatchlistListOut(BaseModel):
    enterprise_id: int
    enterprise_name: str
    counts: WatchlistCountsOut
    items: list[WatchlistItemOut] = Field(default_factory=list)
    total: int = 0


class WatchlistChangesListOut(BaseModel):
    enterprise_id: int
    enterprise_name: str
    items: list[WatchlistChangeItemOut] = Field(default_factory=list)
    total: int = 0


class WatchlistHistoryOut(BaseModel):
    item: WatchlistItemOut
    history: list[dict[str, Any]] = Field(default_factory=list)
    signals: list[WatchlistSignalOut] = Field(default_factory=list)


class WatchlistDeleteOut(BaseModel):
    ok: bool = True
    deleted_id: int
    removed_calendar_obligations: int = 0


class DiffPolicyMetaOut(BaseModel):
    policy_id: str
    title: str
    document_no: Optional[str] = None
    issuer: Optional[str] = None
    status: str = 'active'
    status_marker: Optional[str] = None
    published_at: Optional[str] = None
    effective_from: Optional[str] = None
    source_url: Optional[str] = None


class DiffClauseSideOut(BaseModel):
    clause_id: str
    clause_seq: int
    clause_no: str
    char_start: int
    char_end: int
    text: str
    source_url: Optional[str] = None
    status: str = 'active'
    status_marker: Optional[str] = None


class DiffInlineSpanOut(BaseModel):
    op: Literal['equal', 'delete', 'insert', 'replace']
    old: str = ''
    new: str = ''


class DiffItemOut(BaseModel):
    index: int
    change_type: Literal['unchanged', 'modified', 'added', 'removed']
    old_clause: Optional[DiffClauseSideOut] = None
    new_clause: Optional[DiffClauseSideOut] = None
    inline_spans: list[DiffInlineSpanOut] = Field(default_factory=list)


class DiffSummaryOut(BaseModel):
    unchanged: int = 0
    modified: int = 0
    added: int = 0
    removed: int = 0
    total: int = 0


class PolicyDiffOut(BaseModel):
    policy_id: str
    has_diff: bool = False
    message: Optional[str] = None
    old_policy: Optional[DiffPolicyMetaOut] = None
    new_policy: Optional[DiffPolicyMetaOut] = None
    summary: DiffSummaryOut
    diff_items: list[DiffItemOut] = Field(default_factory=list)
    disclaimer: str = '本对照仅展示两版政策原文条款的确定性字面差异，不构成法律优先级裁决或适用资格结论。'


class CalendarObligationOut(BaseModel):
    id: int
    policy_id: str
    policy_title: str
    policy_status: str = 'active'
    policy_type: Optional[str] = None
    region_name: Optional[str] = None
    document_no: Optional[str] = None
    source_url: Optional[str] = None
    effective_from: Optional[str] = None
    window_id: Optional[str] = None
    batch_no: Optional[str] = None
    title: str
    obligation_type: Literal['opportunity_window', 'mandatory_compliance']
    obligation_type_label: str
    sub_type: Optional[str] = None
    sub_type_label: Optional[str] = None
    open_at: Optional[str] = None
    due_at: Optional[str] = None
    remind_at: Optional[str] = None
    days_left: Optional[int] = None
    remind_level: Literal['overdue', 'T-1', 'T-3', 'T-7', 'T-30', 'upcoming', 'no_due_date']
    remind_label: str
    window_phase: Optional[Literal['not_open', 'open', 'closed']] = None
    status: Literal['pending', 'done', 'snoozed']
    note: Optional[str] = None
    updated_at: Optional[str] = None


class CalendarCountsOut(BaseModel):
    total: int = 0
    opportunity_window: int = 0
    mandatory_compliance: int = 0
    overdue: int = 0
    T_1: int = Field(default=0, alias='T-1')
    T_3: int = Field(default=0, alias='T-3')
    T_7: int = Field(default=0, alias='T-7')
    T_30: int = Field(default=0, alias='T-30')
    upcoming: int = 0
    no_due_date: int = 0
    pending: int = 0
    done: int = 0
    snoozed: int = 0

    model_config = {'populate_by_name': True}


class CalendarListOut(BaseModel):
    enterprise_id: int
    enterprise_name: str
    as_of: str
    month: Optional[str] = None
    counts: CalendarCountsOut
    items: list[CalendarObligationOut] = Field(default_factory=list)
    total: int = 0


class CalendarSyncIn(BaseModel):
    profile_id: Optional[int] = None
    as_of: Optional[str] = None


class CalendarSyncOut(BaseModel):
    as_of: str
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    total: int = 0


class CalendarObligationUpdateIn(BaseModel):
    status: Optional[Literal['pending', 'done', 'snoozed']] = None
    due_at: Optional[str] = None
    note: Optional[str] = None
    as_of: Optional[str] = None


# ── C3: 政策库检索筛选、来源治理与手动保底导入 ────────────────────────────────

class PolicyIndustryTagOut(BaseModel):
    industry_code: str
    industry_name: str


class PolicyListItemOut(BaseModel):
    policy_id: str
    title: str
    issuer: Optional[str] = None
    document_no: Optional[str] = None
    policy_type: Optional[str] = None
    source_id: Optional[str] = None
    source_name: Optional[str] = None
    source_url: Optional[str] = None
    region_code: Optional[str] = None
    region_name: Optional[str] = None
    published_at: Optional[str] = None
    effective_from: Optional[str] = None
    effective_to: Optional[str] = None
    deadline: Optional[str] = None
    status: str = 'active'
    content_status: str = 'full_text'
    body_status_label: Optional[str] = None
    auto_interpretation_enabled: bool = False
    revision_of: Optional[str] = None
    supersedes: Optional[str] = None
    industries: list[PolicyIndustryTagOut] = Field(default_factory=list)
    origin: Optional[str] = None
    updated_at: Optional[str] = None


class PolicyListCountsOut(BaseModel):
    total_all: int = 0
    full_text_count: int = 0
    link_only_count: int = 0
    active_count: int = 0
    non_active_count: int = 0


class PolicyListResponseOut(BaseModel):
    items: list[PolicyListItemOut] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = 20
    counts: PolicyListCountsOut


class PolicyFacetsOut(BaseModel):
    regions: list[dict[str, Any]] = Field(default_factory=list)
    industries: list[dict[str, Any]] = Field(default_factory=list)
    policy_types: list[dict[str, Any]] = Field(default_factory=list)
    allowed_policy_types: list[str] = Field(default_factory=list)
    statuses: list[dict[str, Any]] = Field(default_factory=list)
    content_statuses: list[dict[str, Any]] = Field(default_factory=list)
    sources: list[dict[str, Any]] = Field(default_factory=list)


class PolicyVersionFileOut(BaseModel):
    file_id: str
    role: Optional[str] = None
    sha256: Optional[str] = None
    byte_size: Optional[int] = None
    mime_type: Optional[str] = None
    parse_status: Optional[str] = None
    origin: Optional[str] = None
    source_url: Optional[str] = None
    fetched_at: Optional[str] = None


class PolicyVersionRelationOut(BaseModel):
    relation: str
    policy_id: str
    title: str
    document_no: Optional[str] = None
    status: str = 'active'
    published_at: Optional[str] = None
    source_url: Optional[str] = None


class PolicyVersionsOut(BaseModel):
    policy: PolicyListItemOut
    source: Optional[dict[str, Any]] = None
    files: list[PolicyVersionFileOut] = Field(default_factory=list)
    related_versions: list[PolicyVersionRelationOut] = Field(default_factory=list)


class PolicyImportResultOut(BaseModel):
    policy: PolicyListItemOut
    file_sha256: str
    clause_count: int
    storage_key: str


class PolicySourceItemOut(BaseModel):
    source_id: str
    source_name: str
    source_type: Optional[str] = None
    publisher: Optional[str] = None
    source_url: Optional[str] = None
    access_mode: Optional[str] = None
    level: Optional[str] = None
    region_scope: Optional[str] = None
    owner: Optional[str] = None
    status: str = 'active'
    update_frequency: Optional[str] = None
    last_checked: Optional[str] = None
    last_check_status: Optional[str] = None
    last_check_error: Optional[str] = None
    last_checked_at: Optional[str] = None
    last_success_at: Optional[str] = None
    notes: Optional[str] = None
    origin: Optional[str] = None
    policy_count: int = 0
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class PolicySourceCountsOut(BaseModel):
    total: int = 0
    active: int = 0
    disabled: int = 0
    check_ok: int = 0
    check_alert: int = 0


class PolicySourceListOut(BaseModel):
    items: list[PolicySourceItemOut] = Field(default_factory=list)
    total: int = 0
    counts: PolicySourceCountsOut


class PolicySourceCreateIn(BaseModel):
    source_name: str
    source_id: Optional[str] = None
    source_type: Optional[str] = None
    publisher: Optional[str] = None
    source_url: Optional[str] = None
    access_mode: Optional[str] = None
    level: Optional[str] = None
    region_scope: Optional[str] = None
    owner: Optional[str] = None
    status: str = 'active'
    update_frequency: Optional[str] = None
    notes: Optional[str] = None


class PolicySourceCheckOut(BaseModel):
    ok: bool
    check_status: str
    http_status: Optional[int] = None
    error: Optional[str] = None
    source: PolicySourceItemOut


# ── C8: 一页纸 A4 政策速递 ──────────────────────────────────────────────────

class HandoutAvailableItemOut(BaseModel):
    policy_id: str
    title: str
    issuer: Optional[str] = None
    document_no: Optional[str] = None
    status: str = 'active'
    region_name: Optional[str] = None
    published_at: Optional[str] = None


class HandoutAvailableListOut(BaseModel):
    enterprise_name: str
    items: list[HandoutAvailableItemOut] = Field(default_factory=list)
    total: int = 0


class HandoutPolicyHeaderOut(BaseModel):
    policy_id: str
    title: str
    issuer: Optional[str] = None
    document_no: Optional[str] = None
    region_name: Optional[str] = None
    policy_type: Optional[str] = None
    published_at: Optional[str] = None
    effective_from: Optional[str] = None
    effective_to: Optional[str] = None
    deadline: Optional[str] = None
    status: str = 'active'
    is_non_active: bool = False
    status_marker: Optional[str] = None
    content_status: str = 'full_text'
    body_status_label: Optional[str] = None
    source_url: Optional[str] = None


class HandoutEnterpriseSummaryOut(BaseModel):
    name: str
    subject_type: str = 'enterprise'
    region_name: Optional[str] = None
    industry_name: Optional[str] = None
    scale: Optional[str] = None
    qualifications: list[str] = Field(default_factory=list)
    research_meta: Optional[dict[str, Any]] = None


class HandoutSectionOut(BaseModel):
    section: str
    content: str


class HandoutCitationOut(BaseModel):
    section: str
    clause_seq: Optional[int] = None
    clause_no: str
    page_no: Optional[str] = None
    quote: str
    source_url: Optional[str] = None
    policy_status: str = 'active'
    status_marker: Optional[str] = None


class HandoutSelfCheckGapItemOut(BaseModel):
    article_locator: str
    clause_no: Optional[str] = None
    quote: str
    threshold_raw: Optional[str] = None
    threshold_unit: Optional[str] = None


class HandoutSelfCheckOut(BaseModel):
    version_no: int = 1
    no_items: list[HandoutSelfCheckGapItemOut] = Field(default_factory=list)
    uncertain_items: list[HandoutSelfCheckGapItemOut] = Field(default_factory=list)
    note: Optional[str] = None
    updated_at: Optional[str] = None


class HandoutResponseOut(BaseModel):
    status: Literal['published', 'absent']
    absent_reason: Optional[str] = None
    message: Optional[str] = None
    policy: HandoutPolicyHeaderOut
    enterprise: HandoutEnterpriseSummaryOut
    sections: list[HandoutSectionOut] = Field(default_factory=list)
    citations: list[HandoutCitationOut] = Field(default_factory=list)
    self_check: Optional[HandoutSelfCheckOut] = None
    qr_data_uri: Optional[str] = None
    published_at: Optional[str] = None
    generated_at: str
    disclaimer: str = '本速递仅压缩展示已审核发布的政策解读要点，不构成申报资格认定，不承诺申报通过，不替代官方审核。'


class HandoutBatchIn(BaseModel):
    """C9.18 · 批量生成一页纸（合并打印 / 另存 PDF）请求体（严禁传 tenant_id）。"""
    model_config = ConfigDict(extra='forbid')

    policy_ids: Optional[list[str]] = None
    profile_id: Optional[int] = None
    as_of: Optional[str] = None
    applicable_only: bool = True
    tiers: Optional[list[str]] = None
    keyword: Optional[str] = None


class HandoutBatchSkippedItemOut(BaseModel):
    policy_id: str
    title: str
    absent_reason: str
    reason_label: str


class HandoutBatchResponseOut(BaseModel):
    enterprise: HandoutEnterpriseSummaryOut
    items: list[HandoutResponseOut] = Field(default_factory=list)
    skipped: list[HandoutBatchSkippedItemOut] = Field(default_factory=list)
    total_requested: int = 0
    published_count: int = 0
    skipped_count: int = 0
    disclaimer: str = '本速递仅压缩展示已审核发布的政策解读要点，不构成申报资格认定，不承诺申报通过，不替代官方审核。'


# ── C8.5a: 账户安全策略、纯 ASGI 流量日志与品牌主题样式 ──────────────────────

class TrafficLogOut(BaseModel):
    id: int
    method: str
    path: str
    query_redacted: Optional[str] = None
    status_code: int
    latency_ms: int = 0
    request_bytes: int = 0
    response_bytes: int = 0
    client_ip_masked: Optional[str] = None
    user_agent: Optional[str] = None
    user_name: Optional[str] = None
    role: Optional[str] = None
    tenant_id: Optional[int] = None
    created_at: Optional[str] = None


class TrafficLogSummaryOut(BaseModel):
    total_requests: int = 0
    error_requests: int = 0
    avg_latency_ms: float = 0.0
    total_response_bytes: int = 0


class TrafficLogListOut(BaseModel):
    total: int = 0
    summary: TrafficLogSummaryOut
    items: list[TrafficLogOut] = Field(default_factory=list)


class PlatformBrandingOut(BaseModel):
    brand_title: str = '策衡'
    brand_subtitle: str = '企业政策资质预审'
    brand_logo_preset: Literal['shield', 'compass', 'seal', 'custom'] = 'shield'
    brand_logo_data_url: Optional[str] = None
    brand_theme: Literal['light', 'slate', 'navy'] = 'light'
    captcha_required: bool = False
    agreement_required: bool = False
    agreement_version: str = '2026.12.v1'
    password_policy: dict[str, Any] = Field(default_factory=dict)


class PlatformBrandingUpdateIn(BaseModel):
    brand_title: str = Field(min_length=1, max_length=64)
    brand_subtitle: Optional[str] = Field(default=None, max_length=128)
    brand_logo_preset: Optional[Literal['shield', 'compass', 'seal', 'custom']] = None
    brand_theme: Optional[Literal['light', 'slate', 'navy']] = None
    clear_logo: bool = False


class SecurityPolicyOut(BaseModel):
    password_min_length: int = 8
    password_require_upper: bool = False
    password_require_lower: bool = False
    password_require_digit: bool = False
    password_require_special: bool = False
    login_captcha_required: Optional[bool] = None
    login_agreement_required: Optional[bool] = None


# ── C8.5b: 多类型通知中心、字典管理与全站联合检索 ────────────────────────────

class NotificationOut(BaseModel):
    notification_id: str
    category: Literal['task_progress', 'permission', 'review', 'policy_change', 'other']
    title: str
    content: str
    related_type: Optional[str] = None
    link_path: Optional[str] = None
    is_read: bool = False
    read_at: Optional[str] = None
    created_at: Optional[str] = None


class NotificationListOut(BaseModel):
    unread_count: int = 0
    category_counts: dict[str, int] = Field(default_factory=dict)
    total: int = 0
    items: list[NotificationOut] = Field(default_factory=list)


class NotificationReadAllIn(BaseModel):
    category: Optional[Literal['task_progress', 'permission', 'review', 'policy_change', 'other']] = None


class NotificationReadAllOut(BaseModel):
    updated: int = 0
    unread_count: int = 0


class DictionarySummaryOut(BaseModel):
    regions: int = 0
    industries: int = 0
    policy_types: int = 0
    application_windows: int = 0


class DictionaryItemOut(BaseModel):
    dict_id: str
    dict_type: Literal['feature_category', 'department', 'position']
    dict_type_label: str
    code: str
    label: str
    description: Optional[str] = None
    sort_order: int = 0
    enabled: bool = True
    created_by: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class DictionaryCreateIn(BaseModel):
    dict_type: Literal['feature_category', 'department', 'position']
    code: str = Field(min_length=1, max_length=32)
    label: str = Field(min_length=1, max_length=64)
    description: Optional[str] = Field(default=None, max_length=256)
    sort_order: int = 0


class DictionaryUpdateIn(BaseModel):
    label: Optional[str] = Field(default=None, min_length=1, max_length=64)
    description: Optional[str] = Field(default=None, max_length=256)
    sort_order: Optional[int] = None
    enabled: Optional[bool] = None


class SearchItemOut(BaseModel):
    category: Literal['policy', 'watchlist', 'qa', 'enterprise']
    category_label: str
    title: str
    snippet: str = ''
    matched_field: str = ''
    status: str = ''
    status_label: str = ''
    body_status_label: Optional[str] = None
    region_name: Optional[str] = None
    date_label: Optional[str] = None
    link_path: str
    relevance_score: int = 0
    tags: list[str] = Field(default_factory=list)


class SearchResponseOut(BaseModel):
    query: str = ''
    category: Literal['all', 'policy', 'watchlist', 'qa', 'enterprise'] = 'all'
    sort_by: Literal['relevance', 'time_desc', 'time_asc'] = 'relevance'
    counts: dict[str, int] = Field(default_factory=dict)
    total: int = 0
    items: list[SearchItemOut] = Field(default_factory=list)
    empty_hint: Optional[str] = None
    effective_captcha_required: bool = False
    effective_agreement_required: bool = False
    password_policy_hint: str = ''
    updated_by: Optional[str] = None
    updated_at: Optional[str] = None


class SecurityPolicyUpdateIn(BaseModel):
    password_min_length: int = Field(default=8, ge=8, le=32)
    password_require_upper: bool = False
    password_require_lower: bool = False
    password_require_digit: bool = False
    password_require_special: bool = False
    login_captcha_required: Optional[bool] = None
    login_agreement_required: Optional[bool] = None


# ── C8.5b: 多类型通知中心、字典管理与全站联合检索 ────────────────────────────

class NotificationOut(BaseModel):
    notification_id: str
    category: Literal['task_progress', 'permission', 'review', 'policy_change', 'other']
    title: str
    content: str
    related_type: Optional[str] = None
    link_path: Optional[str] = None
    is_read: bool = False
    read_at: Optional[str] = None
    created_at: Optional[str] = None


class NotificationListOut(BaseModel):
    unread_count: int = 0
    category_counts: dict[str, int] = Field(default_factory=dict)
    total: int = 0
    items: list[NotificationOut] = Field(default_factory=list)


class NotificationReadAllIn(BaseModel):
    category: Optional[Literal['task_progress', 'permission', 'review', 'policy_change', 'other']] = None


class NotificationReadAllOut(BaseModel):
    updated: int = 0
    unread_count: int = 0


class DictionarySummaryOut(BaseModel):
    regions: int = 0
    industries: int = 0
    policy_types: int = 0
    application_windows: int = 0


class DictionaryItemOut(BaseModel):
    dict_id: str
    dict_type: Literal['feature_category', 'department', 'position']
    dict_type_label: str
    code: str
    label: str
    description: Optional[str] = None
    sort_order: int = 0
    enabled: bool = True
    created_by: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class DictionaryCreateIn(BaseModel):
    dict_type: Literal['feature_category', 'department', 'position']
    code: str = Field(min_length=1, max_length=32)
    label: str = Field(min_length=1, max_length=64)
    description: Optional[str] = Field(default=None, max_length=256)
    sort_order: int = 0


class DictionaryUpdateIn(BaseModel):
    label: Optional[str] = Field(default=None, min_length=1, max_length=64)
    description: Optional[str] = Field(default=None, max_length=256)
    sort_order: Optional[int] = None
    enabled: Optional[bool] = None


class SearchItemOut(BaseModel):
    category: Literal['policy', 'watchlist', 'qa', 'enterprise']
    category_label: str
    title: str
    snippet: str = ''
    matched_field: str = ''
    status: str = ''
    status_label: str = ''
    body_status_label: Optional[str] = None
    region_name: Optional[str] = None
    date_label: Optional[str] = None
    link_path: str
    relevance_score: int = 0
    tags: list[str] = Field(default_factory=list)


class SearchResponseOut(BaseModel):
    query: str = ''
    category: Literal['all', 'policy', 'watchlist', 'qa', 'enterprise'] = 'all'
    sort_by: Literal['relevance', 'time_desc', 'time_asc'] = 'relevance'
    counts: dict[str, int] = Field(default_factory=dict)
    total: int = 0
    items: list[SearchItemOut] = Field(default_factory=list)
    empty_hint: Optional[str] = None


# ── C9.5: 全链路 LLM Token 用量与参考成本统计 ────────────────────────────────

class LlmUsageTenantItemOut(BaseModel):
    tenant_id: int
    tenant_name: str
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    estimated_cost: Optional[str] = None
    estimated_cost_exact: Optional[str] = None
    unpriced_calls: int = 0


class LlmUsageModuleItemOut(BaseModel):
    module: str
    module_label: str
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    estimated_cost: Optional[str] = None
    estimated_cost_exact: Optional[str] = None
    unpriced_calls: int = 0


class LlmUsageModelItemOut(BaseModel):
    model_name: str
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    estimated_cost: Optional[str] = None
    estimated_cost_exact: Optional[str] = None
    priced_calls: int = 0
    unpriced_calls: int = 0
    pricing_matched: bool = False
    unit_prompt_price: Optional[str] = None
    unit_completion_price: Optional[str] = None
    unit_prompt_price_per_m: Optional[str] = None
    unit_completion_price_per_m: Optional[str] = None
    price_source: Literal['custom', 'yaml_default', 'personal_or_mixed', 'unconfigured'] = 'unconfigured'
    has_global_override: bool = False
    currency: str = 'CNY'


class LlmUsageDailyItemOut(BaseModel):
    date: str
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    estimated_cost: Optional[str] = None
    estimated_cost_exact: Optional[str] = None
    unpriced_calls: int = 0


class LlmUsageSummaryOut(BaseModel):
    scope: Literal['all', 'tenant'] = 'all'
    days: int = 30
    tenant_id: Optional[int] = None
    module_filter: Optional[str] = None
    total_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    estimated_cost: Optional[str] = None
    estimated_cost_exact: Optional[str] = None
    currency: str = 'CNY'
    priced_calls: int = 0
    unpriced_calls: int = 0
    estimated_token_calls: int = 0
    by_tenant: list[LlmUsageTenantItemOut] = Field(default_factory=list)
    by_module: list[LlmUsageModuleItemOut] = Field(default_factory=list)
    by_model: list[LlmUsageModelItemOut] = Field(default_factory=list)
    daily_trend: list[LlmUsageDailyItemOut] = Field(default_factory=list)
    pricing_catalog: dict[str, Any] = Field(default_factory=dict)
    pricing_disclaimer: str


class LlmUsageLogItemOut(BaseModel):
    id: int
    tenant_id: int
    tenant_name: str
    user_id: Optional[int] = None
    module: str
    module_label: str
    target_id: Optional[str] = None
    call_type: str = 'chat'
    model_name: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    estimated_cost: Optional[str] = None
    currency: str = 'CNY'
    pricing_matched: bool = False
    usage_estimated: bool = False
    created_at: Optional[str] = None


class LlmUsageLogListOut(BaseModel):
    total: int = 0
    page: int = 1
    page_size: int = 20
    items: list[LlmUsageLogItemOut] = Field(default_factory=list)


# ── C9.6a: 重点地区官方栏目巡检、URL 直抓与候选池入库 ──────────────────────

class DiscoveryChannelOut(BaseModel):
    channel_id: str
    source_id: str
    source_name: str
    publisher: Optional[str] = None
    level: str
    region_code: str
    region_name: str
    list_url: str
    default_policy_type: str
    link_pattern: Optional[str] = None
    site_search_url: Optional[str] = None
    enabled: bool = True
    source_synced: bool = False
    last_check_status: Optional[str] = None
    last_checked_at: Optional[str] = None


class DiscoveryChannelListOut(BaseModel):
    items: list[DiscoveryChannelOut] = Field(default_factory=list)
    total: int = 0


class DiscoveryPatrolIn(BaseModel):
    channel_ids: Optional[list[str]] = None
    limit_per_channel: int = Field(default=8, ge=1, le=30)


class DiscoveryRunOut(BaseModel):
    run_id: str
    run_type: str
    channel_id: Optional[str] = None
    query_text: Optional[str] = None
    status: str
    fetched_count: int = 0
    new_candidates_count: int = 0
    duplicate_count: int = 0
    error_count: int = 0
    alerts: list[dict[str, Any]] = Field(default_factory=list)
    triggered_by: Optional[str] = None
    started_at: Optional[str] = None
    finished_at: Optional[str] = None


class DiscoveryRunListOut(BaseModel):
    items: list[DiscoveryRunOut] = Field(default_factory=list)
    total: int = 0


class DiscoveryCandidateOut(BaseModel):
    candidate_id: str
    run_id: Optional[str] = None
    discovery_mode: str
    channel_id: Optional[str] = None
    source_id: Optional[str] = None
    source_url: Optional[str] = None
    final_url: Optional[str] = None
    verification_status: str
    verification_error: Optional[str] = None
    dup_status: str = 'new'
    duplicate_policy_id: Optional[str] = None
    raw_ext: Optional[str] = None
    file_sha256: Optional[str] = None
    text_sha256: Optional[str] = None
    has_cache: bool = False
    extracted_preview: Optional[str] = None
    title: Optional[str] = None
    issuer: Optional[str] = None
    document_no: Optional[str] = None
    region_code: Optional[str] = None
    region_name: Optional[str] = None
    policy_type: Optional[str] = None
    industry_codes: list[str] = Field(default_factory=list)
    published_at: Optional[str] = None
    effective_from: Optional[str] = None
    effective_to: Optional[str] = None
    deadline: Optional[str] = None
    status: str = 'pending'
    imported_policy_id: Optional[str] = None
    reviewed_by: Optional[str] = None
    reviewed_at: Optional[str] = None
    created_at: Optional[str] = None


class DiscoveryCandidateListOut(BaseModel):
    items: list[DiscoveryCandidateOut] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = 20
    ignored_count: int = 0
    ai_pending_count: int = 0


class DiscoveryClearAiOut(BaseModel):
    ok: bool = True
    cleared_count: int = 0


class DiscoveryBatchIgnoreIn(BaseModel):
    candidate_ids: list[str] = Field(min_length=1, max_length=100)
    status: Literal['ignored', 'rejected'] = 'ignored'


class DiscoveryBatchIgnoreOut(BaseModel):
    ignored_count: int = 0
    skipped_count: int = 0
    items: list[DiscoveryCandidateOut] = Field(default_factory=list)


class DiscoveryRestoreOut(BaseModel):
    ok: bool = True
    candidate_id: str
    source_url: Optional[str] = None
    title: Optional[str] = None


class DiscoveryBatchRestoreIn(BaseModel):
    candidate_ids: list[str] = Field(min_length=1, max_length=100)


class DiscoveryBatchRestoreOut(BaseModel):
    restored_count: int = 0
    skipped_count: int = 0
    restored_ids: list[str] = Field(default_factory=list)


class DiscoveryPatrolOut(BaseModel):
    run: DiscoveryRunOut
    candidates: list[DiscoveryCandidateOut] = Field(default_factory=list)


class DiscoveryBatchImportItemIn(BaseModel):
    candidate_id: str = Field(min_length=1, max_length=64)
    title: Optional[str] = None
    source_id: Optional[str] = None
    region_code: Optional[str] = None
    policy_type: Optional[str] = None
    industry_codes: Optional[list[str]] = None
    issuer: Optional[str] = None
    document_no: Optional[str] = None
    published_at: Optional[str] = None
    effective_from: Optional[str] = None
    effective_to: Optional[str] = None
    deadline: Optional[str] = None
    status: Optional[str] = None


class DiscoveryBatchImportIn(BaseModel):
    items: list[DiscoveryBatchImportItemIn] = Field(min_length=1, max_length=50)


class DiscoveryBatchImportOut(BaseModel):
    imported_count: int = 0
    duplicate_count: int = 0
    error_count: int = 0
    imported: list[dict[str, Any]] = Field(default_factory=list)
    duplicates: list[dict[str, Any]] = Field(default_factory=list)
    errors: list[dict[str, Any]] = Field(default_factory=list)


class DiscoveryIgnoreIn(BaseModel):
    status: Literal['ignored', 'rejected'] = 'ignored'


class PolicyFetchUrlIn(BaseModel):
    url: str = Field(min_length=1, max_length=1024)
    source_id: Optional[str] = None
    region_code: Optional[str] = None
    policy_type: Optional[str] = None


class PolicyFetchUrlOut(BaseModel):
    ok: bool
    candidate_id: str
    run_id: str
    verification_status: str
    verification_error: Optional[str] = None
    dup_status: str = 'new'
    duplicate_policy_id: Optional[str] = None
    candidate: DiscoveryCandidateOut


class PolicyImportUrlIn(BaseModel):
    candidate_id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=512)
    source_id: Optional[str] = None
    region_code: str = Field(min_length=1, max_length=16)
    policy_type: str = Field(min_length=1, max_length=64)
    industry_codes: list[str] = Field(default_factory=list)
    issuer: Optional[str] = None
    document_no: Optional[str] = None
    published_at: Optional[str] = None
    effective_from: Optional[str] = None
    effective_to: Optional[str] = None
    deadline: Optional[str] = None
    status: str = 'active'


class DiscoveryAiSearchIn(BaseModel):
    query: str = Field(min_length=2, max_length=300)
    region_codes: Optional[list[str]] = None
    max_candidates: int = Field(default=10, ge=1)


class DiscoveryAiSearchPlanOut(BaseModel):
    region_codes: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    policy_types: list[str] = Field(default_factory=list)
    search_queries: list[str] = Field(default_factory=list)
    used_tools: list[str] = Field(default_factory=list)


class DiscoveryAiSearchOut(BaseModel):
    run: DiscoveryRunOut
    plan: DiscoveryAiSearchPlanOut
    candidates: list[DiscoveryCandidateOut] = Field(default_factory=list)
    truncated: bool = False
    skipped_llm_extract: bool = False


class CoreDictionaryDetailOut(BaseModel):
    kind: Literal['regions', 'industries', 'policy_types', 'application_windows']
    label: str
    total: int = 0
    items: list[dict[str, Any]] = Field(default_factory=list)


# ── C9.10: 自定义模型参考单价（元 / 百万 Tokens）与历史未定价回补 ──────────

class ModelPricingItemOut(BaseModel):
    model_name: str
    prompt_price_per_m: str
    completion_price_per_m: str
    currency: str = 'CNY'
    source: Literal['custom', 'yaml_default']
    has_custom_override: bool = False
    yaml_prompt_price_per_m: Optional[str] = None
    yaml_completion_price_per_m: Optional[str] = None
    updated_by: Optional[str] = None
    updated_at: Optional[str] = None


class ModelPricingListOut(BaseModel):
    currency: str = 'CNY'
    unit: str = '元 / 百万 Tokens'
    items: list[ModelPricingItemOut] = Field(default_factory=list)


class ModelPricingUpsertIn(BaseModel):
    model_name: str = Field(min_length=1, max_length=128)
    prompt_price_per_m: Union[str, int, float, Decimal]
    completion_price_per_m: Union[str, int, float, Decimal]
    currency: str = Field(default='CNY', max_length=12)
    backfill_unpriced: bool = False

    @field_validator('prompt_price_per_m', 'completion_price_per_m', mode='before')
    @classmethod
    def _reject_bool_or_blank(cls, v: Any) -> Any:
        if isinstance(v, bool) or v is None:
            raise ValueError('单价必须为大于等于 0 的有限数值')
        if isinstance(v, str) and not v.strip():
            raise ValueError('单价不能为空')
        return v


class ModelPricingUpsertOut(BaseModel):
    item: ModelPricingItemOut
    backfilled_count: int = 0


class ModelPricingDeleteOut(BaseModel):
    ok: bool = True
    model_name: str
    reverted_to_yaml_default: bool = False
    fallback_prompt_price_per_m: Optional[str] = None
    fallback_completion_price_per_m: Optional[str] = None


# ── C9.19: 政策库仅外链原地补齐 & 官网政策版本变更巡检 ────────────────────────

class PolicyBackfillUrlIn(BaseModel):
    """POST /api/policies/{policy_id}/backfill-url 请求体（可选覆盖新官方 URL）。"""
    model_config = ConfigDict(extra='forbid')

    source_url: Optional[str] = Field(default=None, max_length=1024)


class PolicyBackfillUrlOut(BaseModel):
    ok: bool
    policy_id: str
    status: str
    message: str
    policy: Optional[PolicyListItemOut] = None
    file_sha256: Optional[str] = None
    clause_count: int = 0
    storage_key: Optional[str] = None


class PolicyBackfillBatchIn(BaseModel):
    """POST /api/policies/backfill-link-only-batch 请求体。"""
    model_config = ConfigDict(extra='forbid')

    policy_ids: Optional[list[str]] = None
    limit: int = Field(default=50, ge=1, le=50)


class PolicyBackfillBatchItemOut(BaseModel):
    policy_id: str
    title: str
    ok: bool
    status: str
    message: str
    clause_count: int = 0


class PolicyBackfillBatchOut(BaseModel):
    total: int = 0
    succeeded: int = 0
    failed: int = 0
    items: list[PolicyBackfillBatchItemOut] = Field(default_factory=list)


class PolicyUpdateCheckOut(BaseModel):
    policy_id: str
    title: str
    status: Literal['unchanged', 'updated', 'already_recorded', 'fetch_failed', 'skipped']
    changed: bool = False
    message: str
    last_verified_at: Optional[str] = None
    new_policy_id: Optional[str] = None
    existing_policy_id: Optional[str] = None
    diff_summary: Optional[DiffSummaryOut] = None
    notified_count: int = 0


class PolicyUpdateBatchIn(BaseModel):
    """POST /api/policies/check-updates-batch 请求体。"""
    model_config = ConfigDict(extra='forbid')

    policy_ids: Optional[list[str]] = None
    limit: int = Field(default=30, ge=1, le=100)


class PolicyUpdateBatchOut(BaseModel):
    checked: int = 0
    updated: int = 0
    unchanged: int = 0
    already_recorded: int = 0
    skipped: int = 0
    failed: int = 0
    items: list[PolicyUpdateCheckOut] = Field(default_factory=list)
