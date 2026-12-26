/**
 * 策衡（PolicyGuard）v0 基座前端契约：登录 / 租户 / 账号 / 审计 / 模型配置 / 健康检查。
 * 业务契约在 C1 起按任务卡新增。
 */

export type UserRole = 'admin' | 'reviewer' | 'reader'

export interface UserInfo {
  id?: number
  username: string
  display_name: string
  role: UserRole
  tenant_id: number
  tenant_name?: string
  must_change_password?: boolean
}

export interface LoginResponse {
  token: string
  user: UserInfo
  must_change_password?: boolean
}

export interface MeResponse {
  id?: number | null
  username: string
  display_name?: string
  role: UserRole
  tenant_id: number | null
  tenant_name?: string
}

export interface ChangePasswordRequest {
  new_password: string
  old_password?: string
}

export interface ChangePasswordResponse {
  status: string
  username: string
  must_change_password: boolean
  token?: string
}

export interface TenantOption {
  id: number
  code: string
  name: string
  label: string
}

export interface TenantOut {
  id: number
  code: string
  name: string
  is_active: boolean
  user_count: number
  created_at?: string | null
  updated_at?: string | null
}

export interface TenantCreatePayload {
  name: string
  code?: string
}

export interface TenantUpdatePayload {
  name?: string
  is_active?: boolean
}

export interface AdminUserOut {
  id: number
  username: string
  display_name: string
  role: UserRole
  tenant_id: number
  tenant_name: string
  department_code?: string | null
  department_label?: string | null
  position_code?: string | null
  position_label?: string | null
  is_active: boolean
  last_login_at?: string | null
  created_at?: string | null
}

export interface AdminUserCreatePayload {
  username: string
  display_name: string
  password: string
  role: UserRole
  tenant_id: number
  department_code?: string | null
  position_code?: string | null
}

export interface AdminUserUpdatePayload {
  display_name?: string
  role?: UserRole
  tenant_id?: number
  department_code?: string | null
  position_code?: string | null
  is_active?: boolean
}

export interface AdminUserResetPasswordPayload {
  new_password: string
}

export type AuditCategory =
  | 'user_operation'
  | 'permission_change'
  | 'approval_action'
  | 'other_feature'

export interface AuditLogOut {
  id: number
  user_name: string
  role: string
  tenant_id?: number | null
  category?: AuditCategory | string | null
  action: string
  target?: string | null
  detail?: string | null
  created_at?: string | null
}

export interface AuditLogListResponse {
  total: number
  items: AuditLogOut[]
}

export interface UserModelConfigOut {
  configured: boolean
  provider_name: string
  base_url: string
  api_key_masked: string
  api_key_last4?: string
  has_api_key: boolean
  model_flash: string
  model_flagship: string
  supports_reasoning_effort: boolean
  enabled: boolean
  flash_prompt_price_per_m?: string | null
  flash_completion_price_per_m?: string | null
  flagship_prompt_price_per_m?: string | null
  flagship_completion_price_per_m?: string | null
  updated_at?: string | null
}

export interface UserModelConfigSavePayload {
  provider_name: string
  base_url: string
  api_key?: string
  model_flash: string
  model_flagship: string
  supports_reasoning_effort: boolean
  enabled: boolean
  flash_prompt_price_per_m?: string | number | null
  flash_completion_price_per_m?: string | number | null
  flagship_prompt_price_per_m?: string | number | null
  flagship_completion_price_per_m?: string | number | null
}

export interface UserModelConfigTestPayload {
  provider_name?: string
  base_url: string
  api_key?: string
  model_flash: string
  model_flagship?: string
  supports_reasoning_effort?: boolean
  flash_prompt_price_per_m?: string | number | null
  flash_completion_price_per_m?: string | number | null
  flagship_prompt_price_per_m?: string | number | null
  flagship_completion_price_per_m?: string | number | null
}

export interface UserModelConfigTestResult {
  ok: boolean
  latency_ms: number
  model: string
  reply_preview: string
  message: string
  model_matched?: boolean
}

export interface HealthReadyResponse {
  status: string
  version: string
  checks: Record<string, string>
}

export interface AgentManifest {
  name: string
  version: string
  description: string
  capabilities: string[]
}

export type AttributeState = 'KNOWN' | 'UNKNOWN' | 'NOT_APPLICABLE'
export type IntakeMode = 'dictionary' | 'llm' | 'dictionary_fallback'

export interface FacetOption {
  code: string
  name: string
  level?: string | null
  parent_code?: string | null
}

export interface EnterpriseFacets {
  regions: FacetOption[]
  industries: FacetOption[]
  scales: string[]
  policy_types: string[]
  qualifications: string[]
  keywords: string[]
}

export type SubjectType = 'enterprise' | 'research_team'

export interface ResearchMeta {
  institution?: string | null
  leader_name?: string | null
  leader_title?: string | null
  research_fields: string[]
  academic_roles: string[]
  prior_projects: string[]
  awards: string[]
  collab_enterprises: string[]
  secondary_regions: string[]
}

export interface EnterpriseItem {
  id: number
  name: string
  subject_type?: SubjectType | string
  region_code: string | null
  region_name: string | null
  industry_code: string | null
  industry_name: string | null
  scale: string | null
  policy_types: string[]
  keywords: string[]
  qualifications: string[]
  research_meta?: ResearchMeta | null
  attributes: Record<string, AttributeState>
  attribute_status: Record<string, AttributeState>
  provenance: Record<string, unknown>
  profile_status: 'draft' | 'confirmed' | string
  is_active: boolean
  archived_at: string | null
  confirmed_at: string | null
  created_at: string | null
  updated_at: string | null
}

export interface EnterpriseListResponse {
  items: EnterpriseItem[]
  used: number
  limit: number | null
  archived_count: number
}

export interface EnterpriseCreatePayload {
  name: string
  subject_type?: SubjectType
  region_code?: string | null
  industry_code?: string | null
  scale?: string | null
  policy_types?: string[]
  keywords?: string[]
  qualifications?: string[]
  research_meta?: ResearchMeta | null
  attributes?: Record<string, AttributeState>
}

export interface EnterpriseUpdatePayload {
  name?: string
  subject_type?: SubjectType
  region_code?: string | null
  industry_code?: string | null
  scale?: string | null
  policy_types?: string[]
  keywords?: string[]
  qualifications?: string[]
  research_meta?: ResearchMeta | null
  attributes?: Record<string, AttributeState>
}

export interface SmartIntakePayload {
  name?: string | null
  intro?: string | null
  source_url?: string | null
  subject_type?: SubjectType
}

export interface SmartIntakeDraft {
  name: string
  subject_type?: SubjectType | string
  region_code: string | null
  region_name: string | null
  industry_code: string | null
  industry_name: string | null
  scale: string | null
  policy_types: string[]
  qualifications: string[]
  keywords: string[]
  research_meta?: ResearchMeta | null
}

export interface SmartIntakeResponse {
  draft: SmartIntakeDraft
  attribute_status: Record<string, AttributeState>
  mode: IntakeMode
  fallback_reason: string | null
  provenance: Record<string, unknown>
  needs_confirmation: boolean
}

export interface ProfileConfirmPayload {
  subject_type?: SubjectType
  region_code: string
  industry_code?: string | null
  scale?: string | null
  policy_types?: string[]
  keywords?: string[]
  qualifications?: string[]
  research_meta?: ResearchMeta | null
  attributes?: Record<string, AttributeState>
}

export type MatchRelevance = 'strong' | 'possible' | 'low'

export type MatchExportFormat = 'docx' | 'csv'

export interface MatchExportPayload {
  format?: MatchExportFormat
  profile_id?: number
  as_of?: string
  applicable_only?: boolean
  tiers?: MatchRelevance[]
  policy_ids?: string[]
  keyword?: string
}

export interface MatchScoreBreakdown {
  region: string
  industry: string
  policy_type: string
  keyword: string
  timeliness: string
  decay: string
}

export interface MatchApplicationWindow {
  window_id: string
  batch_no?: string | null
  open_at?: string | null
  close_at?: string | null
}

export interface MatchItem {
  policy_id: string
  title: string
  issuer: string | null
  document_no: string | null
  region_code: string | null
  region_name: string | null
  policy_type: string | null
  source_url: string | null
  status: string
  published_at: string | null
  effective_from: string | null
  effective_to: string | null
  deadline: string | null
  relevance: MatchRelevance
  score: string
  score_breakdown: MatchScoreBreakdown
  matched_fields: string[]
  match_reasons: string[]
  matched_keywords: string[]
  window_closed: boolean
  window_reason: string | null
  content_status: 'full_text' | 'link_only' | string
  body_status_label: string | null
  auto_interpretation_enabled: boolean
  eligible_subjects?: string[] | null
  application_mode_hint?: string | null
  application_windows: MatchApplicationWindow[]
}

export interface MatchCounts {
  strong: number
  possible: number
  low: number
  closed: number
  closed_excluded: number
  subject_excluded?: number
  total: number
}

export interface MatchProfileSummary {
  enterprise_id: number
  name: string
  subject_type?: SubjectType | string
  region_code: string | null
  region_name: string | null
  industry_code: string | null
  industry_name: string | null
  scale: string | null
  policy_types: string[]
  keywords: string[]
  qualifications: string[]
  research_meta?: ResearchMeta | null
  profile_status: string
  is_active: boolean
}

export interface MatchResponse {
  profile: MatchProfileSummary
  as_of: string
  include_closed: boolean
  counts: MatchCounts
  total_policies_scanned: number
  items: MatchItem[]
  elapsed_ms: number
  computed_at?: string | null
}

export interface MatchSummaryResponse {
  active: boolean
  confirmed: boolean
  profile_name: string | null
  profile_status: string | null
  as_of: string
  counts: MatchCounts
  due_soon_count: number
  source: 'snapshot' | 'live' | 'none'
  elapsed_ms: number
}

// ── C5: 政策详情、五段解读、引用闸门与人工复核 ────────────────────────────────

export interface PolicyClauseItem {
  clause_id: string
  file_id: string
  seq: number
  clause_no: string | null
  char_start: number
  char_end: number
  text: string
  page_no: string | null
  path: string | null
}

export interface PolicyFileSummary {
  file_id: string
  role: string | null
  mime_type: string | null
  parse_status: string | null
  source_url: string | null
  extracted_text: string | null
}

export interface PolicyDetailResponse {
  policy_id: string
  title: string
  issuer: string | null
  document_no: string | null
  policy_type: string | null
  region_code: string | null
  region_name: string | null
  source_url: string | null
  published_at: string | null
  effective_from: string | null
  effective_to: string | null
  deadline: string | null
  status: string
  is_non_active: boolean
  content_status: 'full_text' | 'link_only' | string
  body_status_label: string | null
  auto_interpretation_enabled: boolean
  policy_version: string
  raw_text: string | null
  files: PolicyFileSummary[]
  clauses: PolicyClauseItem[]
  industries: string[]
  disclaimer: string
}

export interface CitationItem {
  section: string
  citation_index: number
  policy_id?: string
  clause_id: string
  clause_seq: number | null
  title: string | null
  clause_no: string | null
  path: string | null
  file_id: string | null
  role: string | null
  member_path: string | null
  page_no: string | null
  source_url: string | null
  policy_status: string
  quote: string
  char_start: number
  char_end: number
  clause_char_start: number | null
  clause_char_end: number | null
  status_marker: string | null
}

export interface FactCheckItem {
  section: string
  kind: string
  token: string
  origins: Array<Record<string, unknown>>
  literal_found: boolean
  semantic_verified: boolean
}

export interface InterpretationErrorItem {
  code: string
  message: string | null
  section: string | number | null
  citation_index: number | null
  kind?: string | null
  token?: string | null
  expected_marker?: string | null
}

export interface InterpretationSection {
  section: string
  content: string
  citations: Array<Record<string, unknown>>
}

export type InterpretationStatus = 'published' | 'pending_review' | 'absent' | 'unavailable'

export interface InterpretationResponse {
  policy_id: string
  policy_title: string
  policy_status: string
  is_non_active: boolean
  content_status: 'full_text' | 'link_only' | string
  body_status_label: string | null
  auto_interpretation_enabled: boolean
  policy_version: string
  status: InterpretationStatus
  stale: boolean
  sections: InterpretationSection[]
  citations: CitationItem[]
  facts: FactCheckItem[]
  errors: InterpretationErrorItem[]
  review_code: string | null
  published_at: string | null
  updated_at: string | null
  elapsed_ms: number
  disclaimer: string
}

export interface ReviewTaskSummary {
  id: number
  review_code: string
  policy_id: string
  policy_title: string | null
  policy_status: string | null
  review_type: string
  risk_level: string
  status: string
  error_count: number
  has_hard_errors: boolean
  assignee: string | null
  note: string | null
  created_at: string | null
  updated_at: string | null
  resolved_at: string | null
  resolved_by: string | null
}

export interface ReviewHistoryEntry {
  at?: string
  actor?: string
  role?: string
  action?: string
  from_status?: string
  to_status?: string
  note?: string | null
  error_count?: number
}

export interface ReviewTaskDetail extends ReviewTaskSummary {
  errors: InterpretationErrorItem[]
  facts: FactCheckItem[]
  summary: Record<string, unknown>
  history: ReviewHistoryEntry[]
  clauses: PolicyClauseItem[]
}

export interface ReviewListResponse {
  items: ReviewTaskSummary[]
  total: number
  pending_count: number
}

export interface ReviewDecisionPayload {
  action: 'approve' | 'reject' | 'request_revision' | 'revise'
  note?: string | null
  revised_payload?: Record<string, unknown> | null
}

export interface ReviewDecisionResponse {
  ok: boolean
  review: ReviewTaskDetail
  publishable: boolean | null
  errors: InterpretationErrorItem[]
  facts: FactCheckItem[]
}

// ── C6: 适用条件自评清单与政策问答 ────────────────────────────────────────────

export type SelfCheckAnswer = 'yes' | 'no' | 'uncertain'

export interface SelfCheckConditionItem {
  gold_id: string
  condition_kind: string | null
  subject: string | null
  article_locator: string | null
  authority_title: string | null
  quote: string
  char_start: number | null
  char_end: number | null
  clause_seq: number | null
  clause_no: string | null
  threshold_raw: string | null
  threshold_unit: string | null
  label_note: string | null
  source_url: string | null
  answer: SelfCheckAnswer | null
}

export interface SelfCheckSummaryItem {
  gold_id: string
  status: 'no' | 'uncertain'
  article_locator: string | null
  quote: string
  char_start: number | null
  char_end: number | null
  clause_seq: number | null
  clause_no: string | null
  threshold_raw: string | null
  threshold_unit: string | null
  source_url: string | null
}

export interface SelfCheckVersionItem {
  id: number
  version_no: number
  no_count: number
  uncertain_count: number
  note: string | null
  created_by: string | null
  created_at: string | null
}

export interface SelfCheckResponse {
  policy_id: string
  policy_title: string
  policy_status: string
  content_status: string
  body_status_label: string | null
  has_conditions: boolean
  empty_message: string | null
  items: SelfCheckConditionItem[]
  answers: Record<string, SelfCheckAnswer>
  no_items: SelfCheckSummaryItem[]
  uncertain_items: SelfCheckSummaryItem[]
  version_no: number | null
  history_count: number
  versions: SelfCheckVersionItem[]
  disclaimer: string
}

export interface SelfCheckSubmitPayload {
  answers: Record<string, SelfCheckAnswer>
  profile_id?: number
  note?: string | null
}

export interface QaPolicyOption {
  policy_id: string
  title: string
  status: string
  region_name: string | null
}

export interface QaSessionItem {
  id: number
  policy_id: string | null
  policy_title: string | null
  policy_status: string | null
  title: string
  is_pinned: boolean
  pinned_at: string | null
  record_count: number
  last_message_at: string | null
  created_at: string | null
  updated_at: string | null
}

export interface QaSessionListResponse {
  items: QaSessionItem[]
  total: number
}

export interface QaSessionCreatePayload {
  policy_id?: string | null
  title?: string | null
  is_pinned?: boolean
}

export interface QaSessionUpdatePayload {
  title?: string
  is_pinned?: boolean
}

export interface QaSessionDeleteResponse {
  ok: boolean
  deleted_id: number
  deleted_records: number
  removed_attachments: number
}

export interface QaAttachmentItem {
  id: number
  policy_id?: string | null
  session_id?: number | null
  record_id?: number | null
  filename: string
  file_ext: string
  file_size: number
  char_count: number
  created_at?: string | null
}

export interface QaAttachmentDeleteResponse {
  ok: boolean
  deleted_id: number
}

export interface QaRecordDeleteResponse {
  ok: boolean
  deleted_id: number
  removed_attachments: number
}

export interface QaSessionClearResponse {
  ok: boolean
  policy_id: string | null
  deleted_records: number
  removed_attachments: number
}

export interface QaReactStep {
  round: number
  action: string
  label: string
  summary: string
  observation_preview: string
  duration_ms: number
  ok: boolean
}

export interface QaAskPayload {
  question: string
  policy_id?: string | null
  session_id?: number | null
  profile_id?: number
  history_turns?: number | null
  attachment_ids?: number[]
  replace_record_id?: number | null
  enable_react?: boolean | null
}

export interface QaStreamMetaEvent {
  question_type: string
  policy_id: string | null
  session_id?: number | null
  policy_title: string | null
  refused: boolean
  refusal_reason?: string | null
  zero_token?: boolean
  replace_record_id?: number | null
}

export interface QaStreamDeltaEvent {
  text: string
}

export interface QaStreamErrorEvent {
  status?: number
  code?: string
  message: string
}

export interface QaRecordItem {
  id: number
  policy_id: string | null
  session_id?: number | null
  policy_title: string | null
  enterprise_id: number | null
  question: string
  question_type: string | null
  answer: string | null
  refused: boolean
  refusal_reason: string | null
  has_uncertain_semantics: boolean
  citations: CitationItem[]
  facts: FactCheckItem[]
  attachments?: QaAttachmentItem[]
  react_steps?: QaReactStep[]
  suggested_questions?: string[]
  policy_version: string | null
  latency_ms: number | null
  created_at: string | null
  disclaimer: string
}

export interface QaRecordListResponse {
  items: QaRecordItem[]
  total: number
}

// ── C7: 关注台账、申报日历与条款变更追踪 ──────────────────────────────────────

export type WatchlistStatus = 'evaluating' | 'preparing' | 'submitted' | 'completed' | 'expired'

export interface WatchlistSignal {
  type: string
  label: string
  status: string | null
  related_policy_id: string | null
}

export interface WatchlistItem {
  id: number
  enterprise_id: number
  policy_id: string
  policy_title: string
  policy_status: string
  policy_type: string | null
  region_name: string | null
  document_no: string | null
  source_url: string | null
  policy_deadline: string | null
  target_deadline: string | null
  status: WatchlistStatus
  status_label: string
  allowed_next_statuses: WatchlistStatus[]
  is_terminal: boolean
  is_expired: boolean
  policy_inactive: boolean
  has_change: boolean
  change_summary: string | null
  compare_policy_id: string | null
  acknowledged: boolean
  owner: string | null
  note: string | null
  history_count: number
  created_at: string | null
  updated_at: string | null
}

export interface WatchlistChangeItem extends WatchlistItem {
  signals: WatchlistSignal[]
  policy_version: string | null
}

export interface WatchlistCounts {
  total: number
  evaluating: number
  preparing: number
  submitted: number
  completed: number
  expired: number
  expired_warning: number
  with_changes: number
}

export interface WatchlistListResponse {
  enterprise_id: number
  enterprise_name: string
  counts: WatchlistCounts
  items: WatchlistItem[]
  total: number
}

export interface WatchlistChangesListResponse {
  enterprise_id: number
  enterprise_name: string
  items: WatchlistChangeItem[]
  total: number
}

export interface WatchlistHistoryEntry {
  seq: number
  timestamp: string
  actor: string
  role?: string
  action: string
  from_status: string | null
  to_status: string | null
  changes: Record<string, unknown>
  note: string | null
}

export interface WatchlistHistoryResponse {
  item: WatchlistItem
  history: WatchlistHistoryEntry[]
  signals: WatchlistSignal[]
}

export interface WatchlistClaimPayload {
  policy_id: string
  owner?: string | null
  target_deadline?: string | null
  note?: string | null
  profile_id?: number
}

export interface WatchlistUpdatePayload {
  owner?: string | null
  target_deadline?: string | null
  note?: string | null
  status?: WatchlistStatus
  acknowledge_change?: boolean
}

export interface WatchlistDeleteResponse {
  ok: boolean
  deleted_id: number
  removed_calendar_obligations: number
}

export interface DiffPolicyMeta {
  policy_id: string
  title: string
  document_no: string | null
  issuer: string | null
  status: string
  status_marker: string | null
  published_at: string | null
  effective_from: string | null
  source_url: string | null
}

export interface DiffClauseSide {
  clause_id: string
  clause_seq: number
  clause_no: string
  char_start: number
  char_end: number
  text: string
  source_url: string | null
  status: string
  status_marker: string | null
}

export interface DiffInlineSpan {
  op: 'equal' | 'delete' | 'insert' | 'replace'
  old: string
  new: string
}

export interface DiffItem {
  index: number
  change_type: 'unchanged' | 'modified' | 'added' | 'removed'
  old_clause: DiffClauseSide | null
  new_clause: DiffClauseSide | null
  inline_spans: DiffInlineSpan[]
}

export interface DiffSummary {
  unchanged: number
  modified: number
  added: number
  removed: number
  total: number
}

export interface PolicyDiffResponse {
  policy_id: string
  has_diff: boolean
  message: string | null
  old_policy: DiffPolicyMeta | null
  new_policy: DiffPolicyMeta | null
  summary: DiffSummary
  diff_items: DiffItem[]
  disclaimer: string
}

export type CalendarObligationType = 'opportunity_window' | 'mandatory_compliance'
export type CalendarStatus = 'pending' | 'done' | 'snoozed'
export type CalendarRemindLevel = 'overdue' | 'T-1' | 'T-3' | 'T-7' | 'T-30' | 'upcoming' | 'no_due_date'

export interface CalendarObligationItem {
  id: number
  policy_id: string
  policy_title: string
  policy_status: string
  policy_type: string | null
  region_name: string | null
  document_no: string | null
  source_url: string | null
  effective_from: string | null
  window_id: string | null
  batch_no: string | null
  title: string
  obligation_type: CalendarObligationType
  obligation_type_label: string
  sub_type: string | null
  sub_type_label: string | null
  open_at: string | null
  due_at: string | null
  remind_at: string | null
  days_left: number | null
  remind_level: CalendarRemindLevel
  remind_label: string
  window_phase: 'not_open' | 'open' | 'closed' | null
  status: CalendarStatus
  note: string | null
  updated_at: string | null
}

export interface CalendarCounts {
  total: number
  opportunity_window: number
  mandatory_compliance: number
  overdue: number
  'T-1': number
  'T-3': number
  'T-7': number
  'T-30': number
  upcoming: number
  no_due_date: number
  pending: number
  done: number
  snoozed: number
}

export interface CalendarListResponse {
  enterprise_id: number
  enterprise_name: string
  as_of: string
  month: string | null
  counts: CalendarCounts
  items: CalendarObligationItem[]
  total: number
}

export interface CalendarSyncResponse {
  as_of: string
  created: number
  updated: number
  unchanged: number
  total: number
}

export interface CalendarObligationUpdatePayload {
  status?: CalendarStatus
  due_at?: string | null
  note?: string | null
  as_of?: string
}

// ── C3: 政策库检索筛选、来源治理与手动保底导入 ────────────────────────────────

export interface PolicyIndustryTag {
  industry_code: string
  industry_name: string
}

export interface PolicyListItem {
  policy_id: string
  title: string
  issuer: string | null
  document_no: string | null
  policy_type: string | null
  source_id: string | null
  source_name: string | null
  source_url: string | null
  region_code: string | null
  region_name: string | null
  published_at: string | null
  effective_from: string | null
  effective_to: string | null
  deadline: string | null
  status: string
  content_status: 'full_text' | 'link_only' | string
  body_status_label: string | null
  auto_interpretation_enabled: boolean
  revision_of: string | null
  supersedes: string | null
  industries: PolicyIndustryTag[]
  origin: string | null
  updated_at: string | null
}

export interface PolicyListCounts {
  total_all: number
  full_text_count: number
  link_only_count: number
  active_count: number
  non_active_count: number
}

export interface PolicyListResponse {
  items: PolicyListItem[]
  total: number
  page: number
  page_size: number
  counts: PolicyListCounts
}

export interface PolicyFacetsResponse {
  regions: Array<{ code: string; name: string; level: string | null }>
  industries: Array<{ code: string; name: string }>
  policy_types: Array<{ value: string; count: number }>
  allowed_policy_types: string[]
  statuses: Array<{ value: string; count: number }>
  content_statuses: Array<{ value: string; label: string; count: number }>
  sources: Array<{
    source_id: string
    source_name: string
    level: string | null
    status: string
    origin: string | null
    policy_count: number
  }>
}

export interface PolicyVersionsResponse {
  policy: PolicyListItem
  source: {
    source_id: string
    source_name: string
    source_url: string | null
    level: string | null
    status: string
    last_checked: string | null
    last_check_status: string | null
  } | null
  files: Array<{
    file_id: string
    role: string | null
    sha256: string | null
    byte_size: number | null
    mime_type: string | null
    parse_status: string | null
    origin: string | null
    source_url: string | null
    fetched_at: string | null
  }>
  related_versions: Array<{
    relation: string
    policy_id: string
    title: string
    document_no: string | null
    status: string
    published_at: string | null
    source_url: string | null
  }>
}

export interface PolicyImportResult {
  policy: PolicyListItem
  file_sha256: string
  clause_count: number
  storage_key: string
}

export interface PolicyBackfillUrlResponse {
  ok: boolean
  policy_id: string
  status: string
  message: string
  policy: PolicyListItem | null
  file_sha256: string | null
  clause_count: number
  storage_key: string | null
}

export interface PolicyBackfillBatchItem {
  policy_id: string
  title: string
  ok: boolean
  status: string
  message: string
  clause_count: number
}

export interface PolicyBackfillBatchResponse {
  total: number
  succeeded: number
  failed: number
  items: PolicyBackfillBatchItem[]
}

export interface PolicyUpdateCheckResponse {
  policy_id: string
  title: string
  status: 'unchanged' | 'updated' | 'already_recorded' | 'fetch_failed' | 'skipped'
  changed: boolean
  message: string
  last_verified_at: string | null
  new_policy_id: string | null
  existing_policy_id: string | null
  diff_summary: DiffSummary | null
  notified_count: number
}

export interface PolicyUpdateBatchResponse {
  checked: number
  updated: number
  unchanged: number
  already_recorded: number
  skipped: number
  failed: number
  items: PolicyUpdateCheckResponse[]
}

export interface PolicySourceItem {
  source_id: string
  source_name: string
  source_type: string | null
  publisher: string | null
  source_url: string | null
  access_mode: string | null
  level: string | null
  region_scope: string | null
  owner: string | null
  status: string
  update_frequency: string | null
  last_checked: string | null
  last_check_status: string | null
  last_check_error: string | null
  last_checked_at: string | null
  last_success_at: string | null
  notes: string | null
  origin: string | null
  policy_count: number
  created_at: string | null
  updated_at: string | null
}

export interface PolicySourceListResponse {
  items: PolicySourceItem[]
  total: number
  counts: {
    total: number
    active: number
    disabled: number
    check_ok: number
    check_alert: number
  }
}

export interface PolicySourceCreatePayload {
  source_name: string
  source_id?: string | null
  source_type?: string | null
  publisher?: string | null
  source_url?: string | null
  access_mode?: string | null
  level?: string | null
  region_scope?: string | null
  owner?: string | null
  status?: 'active' | 'disabled'
  update_frequency?: string | null
  notes?: string | null
}

export interface PolicySourceCheckResponse {
  ok: boolean
  check_status: string
  http_status: number | null
  error: string | null
  source: PolicySourceItem
}

// ── C8: 一页纸 A4 政策速递 ──────────────────────────────────────────────────

export interface HandoutAvailableItem {
  policy_id: string
  title: string
  issuer: string | null
  document_no: string | null
  status: string
  region_name: string | null
  published_at: string | null
}

export interface HandoutAvailableListResponse {
  enterprise_name: string
  items: HandoutAvailableItem[]
  total: number
}

export interface HandoutResponse {
  status: 'published' | 'absent'
  absent_reason: string | null
  message: string | null
  policy: {
    policy_id: string
    title: string
    issuer: string | null
    document_no: string | null
    region_name: string | null
    policy_type: string | null
    published_at: string | null
    effective_from: string | null
    effective_to: string | null
    deadline: string | null
    status: string
    is_non_active: boolean
    status_marker: string | null
    content_status: string
    body_status_label: string | null
    source_url: string | null
  }
  enterprise: {
    name: string
    subject_type?: SubjectType
    region_name: string | null
    industry_name: string | null
    scale: string | null
    qualifications: string[]
    research_meta?: (ResearchMeta & { secondary_region_names?: string[] }) | null
  }
  sections: Array<{ section: string; content: string }>
  citations: Array<{
    section: string
    clause_seq: number | null
    clause_no: string
    page_no: string | null
    quote: string
    source_url: string | null
    policy_status: string
    status_marker: string | null
  }>
  self_check: {
    version_no: number
    no_items: Array<{
      article_locator: string
      clause_no: string | null
      quote: string
      threshold_raw: string | null
      threshold_unit: string | null
    }>
    uncertain_items: Array<{
      article_locator: string
      clause_no: string | null
      quote: string
      threshold_raw: string | null
      threshold_unit: string | null
    }>
    note: string | null
    updated_at: string | null
  } | null
  qr_data_uri: string | null
  published_at: string | null
  generated_at: string
  disclaimer: string
}

export interface HandoutBatchPayload {
  policy_ids?: string[] | null
  profile_id?: number | null
  as_of?: string | null
  applicable_only?: boolean
  tiers?: MatchRelevance[] | null
  keyword?: string | null
}

export interface HandoutBatchSkippedItem {
  policy_id: string
  title: string
  absent_reason: string
  reason_label: string
}

export interface HandoutBatchResponse {
  enterprise: HandoutResponse['enterprise']
  items: HandoutResponse[]
  skipped: HandoutBatchSkippedItem[]
  total_requested: number
  published_count: number
  skipped_count: number
  disclaimer: string
}

// ── C8.5a: 验证码 / 协议 / 流量日志 / 品牌主题与安全策略 ─────────────────────

export interface LoginExtraPayload {
  captcha_id?: string
  captcha_code?: string
  agreement_accepted?: boolean
}

export interface CaptchaResponse {
  captcha_id: string
  image_data_url: string
  expires_in_sec: number
}

export interface AgreementSection {
  heading: string
  body: string
}

export interface AgreementResponse {
  version: string
  title: string
  sections: AgreementSection[]
}

export interface TrafficLogItem {
  id: number
  method: string
  path: string
  query_redacted: string | null
  status_code: number
  latency_ms: number
  request_bytes: number
  response_bytes: number
  client_ip_masked: string | null
  user_agent: string | null
  user_name: string | null
  role: string | null
  tenant_id: number | null
  created_at: string | null
}

export interface TrafficLogSummary {
  total_requests: number
  error_requests: number
  avg_latency_ms: number
  total_response_bytes: number
}

export interface TrafficLogListResponse {
  total: number
  summary: TrafficLogSummary
  items: TrafficLogItem[]
}

export type BrandLogoPreset = 'shield' | 'compass' | 'seal' | 'custom'
export type BrandTheme = 'light' | 'slate' | 'navy'

export interface PasswordPolicySummary {
  min_length: number
  require_upper: boolean
  require_lower: boolean
  require_digit: boolean
  require_special: boolean
  hint: string
}

export interface PlatformBranding {
  brand_title: string
  brand_subtitle: string
  brand_logo_preset: BrandLogoPreset
  brand_logo_data_url: string | null
  brand_theme: BrandTheme
  captcha_required: boolean
  agreement_required: boolean
  agreement_version: string
  password_policy: PasswordPolicySummary
}

export interface PlatformBrandingUpdatePayload {
  brand_title: string
  brand_subtitle?: string
  brand_logo_preset?: BrandLogoPreset
  brand_theme?: BrandTheme
  clear_logo?: boolean
}

export interface SecurityPolicy {
  password_min_length: number
  password_require_upper: boolean
  password_require_lower: boolean
  password_require_digit: boolean
  password_require_special: boolean
  login_captcha_required: boolean | null
  login_agreement_required: boolean | null
  effective_captcha_required: boolean
  effective_agreement_required: boolean
  password_policy_hint: string
  updated_by: string | null
  updated_at: string | null
}

export interface SecurityPolicyUpdatePayload {
  password_min_length: number
  password_require_upper: boolean
  password_require_lower: boolean
  password_require_digit: boolean
  password_require_special: boolean
  login_captcha_required: boolean | null
  login_agreement_required: boolean | null
}

// ── C8.5b: 多类型通知中心、字典管理与全站联合检索 ────────────────────────────

export type NotificationCategory = 'task_progress' | 'permission' | 'review' | 'policy_change' | 'other'

export interface NotificationItem {
  notification_id: string
  category: NotificationCategory
  title: string
  content: string
  related_type: string | null
  link_path: string | null
  is_read: boolean
  read_at: string | null
  created_at: string | null
}

export interface NotificationListResponse {
  unread_count: number
  category_counts: Record<string, number>
  total: number
  items: NotificationItem[]
}

export type DictionaryType = 'feature_category' | 'department' | 'position'

export interface DictionarySummary {
  regions: number
  industries: number
  policy_types: number
  application_windows: number
}

export interface DictionaryItem {
  dict_id: string
  dict_type: DictionaryType
  dict_type_label: string
  code: string
  label: string
  description: string | null
  sort_order: number
  enabled: boolean
  created_by: string | null
  created_at: string | null
  updated_at: string | null
}

export interface DictionaryCreatePayload {
  dict_type: DictionaryType
  code: string
  label: string
  description?: string | null
  sort_order?: number
}

export interface DictionaryUpdatePayload {
  label?: string
  description?: string | null
  sort_order?: number
  enabled?: boolean
}

export type CoreDictionaryKind = 'regions' | 'industries' | 'policy_types' | 'application_windows'

export interface CoreDictionaryDetailOut {
  kind: CoreDictionaryKind
  label: string
  total: number
  items: Array<Record<string, unknown>>
}

export type SearchCategory = 'all' | 'policy' | 'watchlist' | 'qa' | 'enterprise'
export type SearchSortBy = 'relevance' | 'time_desc' | 'time_asc'

export interface SearchItem {
  category: 'policy' | 'watchlist' | 'qa' | 'enterprise'
  category_label: string
  title: string
  snippet: string
  matched_field: string
  status: string
  status_label: string
  body_status_label: string | null
  region_name: string | null
  date_label: string | null
  link_path: string
  relevance_score: number
  tags: string[]
}

export interface SearchResponse {
  query: string
  category: SearchCategory
  sort_by: SearchSortBy
  counts: Record<SearchCategory, number>
  total: number
  items: SearchItem[]
  empty_hint: string | null
}

// ── C9.5: 全链路 LLM Token 用量与参考成本统计 ────────────────────────────────

export interface LlmUsageTenantItemOut {
  tenant_id: number
  tenant_name: string
  calls: number
  prompt_tokens: number
  completion_tokens: number
  total_tokens: number
  estimated_cost?: string | null
  estimated_cost_exact?: string | null
  unpriced_calls: number
}

export interface LlmUsageModuleItemOut {
  module: string
  module_label: string
  calls: number
  prompt_tokens: number
  completion_tokens: number
  total_tokens: number
  estimated_cost?: string | null
  estimated_cost_exact?: string | null
  unpriced_calls: number
}

export interface LlmUsageModelItemOut {
  model_name: string
  calls: number
  prompt_tokens: number
  completion_tokens: number
  total_tokens: number
  estimated_cost?: string | null
  estimated_cost_exact?: string | null
  priced_calls: number
  unpriced_calls: number
  pricing_matched: boolean
  unit_prompt_price?: string | null
  unit_completion_price?: string | null
  unit_prompt_price_per_m?: string | null
  unit_completion_price_per_m?: string | null
  price_source?: 'custom' | 'yaml_default' | 'personal_or_mixed' | 'unconfigured'
  has_global_override?: boolean
  currency: string
}

export interface ModelPricingItemOut {
  model_name: string
  prompt_price_per_m: string
  completion_price_per_m: string
  currency: string
  source: 'custom' | 'yaml_default'
  has_custom_override: boolean
  yaml_prompt_price_per_m?: string | null
  yaml_completion_price_per_m?: string | null
  updated_by?: string | null
  updated_at?: string | null
}

export interface ModelPricingListOut {
  currency: string
  unit: string
  items: ModelPricingItemOut[]
}

export interface ModelPricingUpsertPayload {
  model_name: string
  prompt_price_per_m: string | number
  completion_price_per_m: string | number
  currency?: string
  backfill_unpriced?: boolean
}

export interface ModelPricingUpsertOut {
  item: ModelPricingItemOut
  backfilled_count: number
}

export interface ModelPricingDeleteOut {
  ok: boolean
  model_name: string
  reverted_to_yaml_default: boolean
  fallback_prompt_price_per_m?: string | null
  fallback_completion_price_per_m?: string | null
}

export interface LlmUsageDailyItemOut {
  date: string
  calls: number
  prompt_tokens: number
  completion_tokens: number
  total_tokens: number
  estimated_cost?: string | null
  estimated_cost_exact?: string | null
  unpriced_calls: number
}

export interface LlmUsageSummaryOut {
  scope: 'all' | 'tenant'
  days: number
  tenant_id?: number | null
  module_filter?: string | null
  total_calls: number
  prompt_tokens: number
  completion_tokens: number
  total_tokens: number
  estimated_cost?: string | null
  estimated_cost_exact?: string | null
  currency: string
  priced_calls: number
  unpriced_calls: number
  estimated_token_calls: number
  by_tenant: LlmUsageTenantItemOut[]
  by_module: LlmUsageModuleItemOut[]
  by_model: LlmUsageModelItemOut[]
  daily_trend: LlmUsageDailyItemOut[]
  pricing_catalog: {
    currency?: string
    models?: Record<string, { prompt: string; completion: string }>
  }
  pricing_disclaimer: string
}

export interface LlmUsageLogItemOut {
  id: number
  tenant_id: number
  tenant_name: string
  user_id?: number | null
  module: string
  module_label: string
  target_id?: string | null
  call_type: string
  model_name: string
  prompt_tokens: number
  completion_tokens: number
  total_tokens: number
  estimated_cost?: string | null
  currency: string
  pricing_matched: boolean
  usage_estimated: boolean
  created_at?: string | null
}

export interface LlmUsageLogListOut {
  total: number
  page: number
  page_size: number
  items: LlmUsageLogItemOut[]
}

export interface LlmUsageQueryParams {
  days?: number
  scope?: 'all' | 'tenant'
  tenant_id?: number
  module?: string
  page?: number
  page_size?: number
}

export function formatCompactTokens(val?: number | null): string {
  const n = Math.max(0, Math.round(Number(val ?? 0)))
  if (!Number.isFinite(n)) return '0'
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`
  if (n >= 10_000) return `${(n / 1_000).toFixed(1)}k`
  if (n >= 1_000) return `${(n / 1_000).toFixed(2)}k`
  return String(n)
}

// ── C9.6a: 重点地区官方栏目巡检、URL 直抓与候选池入库 ──────────────────────

export interface DiscoveryChannelItem {
  channel_id: string
  source_id: string
  source_name: string
  publisher: string | null
  level: string
  region_code: string
  region_name: string
  list_url: string
  default_policy_type: string
  link_pattern: string | null
  site_search_url: string | null
  enabled: boolean
  source_synced: boolean
  target_subjects?: string[]
  last_check_status: string | null
  last_checked_at: string | null
}

export interface DiscoveryChannelListResponse {
  items: DiscoveryChannelItem[]
  total: number
}

export interface DiscoveryRunItem {
  run_id: string
  run_type: string
  channel_id: string | null
  query_text: string | null
  status: string
  fetched_count: number
  new_candidates_count: number
  duplicate_count: number
  error_count: number
  alerts: Array<{
    channel_id?: string
    url?: string
    status?: string
    error?: string
  }>
  triggered_by: string | null
  started_at: string | null
  finished_at: string | null
}

export interface DiscoveryRunListResponse {
  items: DiscoveryRunItem[]
  total: number
}

export interface DiscoveryCandidateItem {
  candidate_id: string
  run_id: string | null
  discovery_mode: string
  channel_id: string | null
  source_id: string | null
  source_url: string | null
  final_url: string | null
  verification_status: string
  verification_error: string | null
  dup_status: string
  duplicate_policy_id: string | null
  raw_ext: string | null
  file_sha256: string | null
  text_sha256: string | null
  has_cache: boolean
  extracted_preview: string | null
  title: string | null
  issuer: string | null
  document_no: string | null
  region_code: string | null
  region_name: string | null
  policy_type: string | null
  industry_codes: string[]
  published_at: string | null
  effective_from: string | null
  effective_to: string | null
  deadline: string | null
  status: string
  imported_policy_id: string | null
  reviewed_by: string | null
  reviewed_at: string | null
  created_at: string | null
}

export interface DiscoveryCandidateListResponse {
  items: DiscoveryCandidateItem[]
  total: number
  page: number
  page_size: number
  ignored_count?: number
  ai_pending_count?: number
}

export interface DiscoveryClearAiResponse {
  ok: boolean
  cleared_count: number
}

export interface DiscoveryBatchIgnoreResponse {
  ignored_count: number
  skipped_count: number
  items: DiscoveryCandidateItem[]
}

export interface DiscoveryRestoreResponse {
  ok: boolean
  candidate_id: string
  source_url: string | null
  title: string | null
}

export interface DiscoveryBatchRestoreResponse {
  restored_count: number
  skipped_count: number
  restored_ids: string[]
}

export interface DiscoveryPatrolResponse {
  run: DiscoveryRunItem
  candidates: DiscoveryCandidateItem[]
}

export interface DiscoveryBatchImportItemPayload {
  candidate_id: string
  title?: string | null
  source_id?: string | null
  region_code?: string | null
  policy_type?: string | null
  industry_codes?: string[] | null
  issuer?: string | null
  document_no?: string | null
  published_at?: string | null
  deadline?: string | null
  status?: string | null
}

export interface DiscoveryBatchImportResponse {
  imported_count: number
  duplicate_count: number
  error_count: number
  imported: Array<{
    candidate_id: string
    policy_id: string
    title: string
    clause_count: number
  }>
  duplicates: Array<{ candidate_id: string; code: string; message: string }>
  errors: Array<{ candidate_id: string; code: string; message: string }>
}

export interface PolicyFetchUrlResponse {
  ok: boolean
  candidate_id: string
  run_id: string
  verification_status: string
  verification_error: string | null
  dup_status: string
  duplicate_policy_id: string | null
  candidate: DiscoveryCandidateItem
}

export interface PolicyImportUrlPayload {
  candidate_id: string
  title: string
  source_id?: string | null
  region_code: string
  policy_type: string
  industry_codes?: string[]
  issuer?: string | null
  document_no?: string | null
  published_at?: string | null
  effective_from?: string | null
  effective_to?: string | null
  deadline?: string | null
  status?: string
}

export interface DiscoveryAiSearchPayload {
  query: string
  region_codes?: string[]
  max_candidates?: number
}

export interface DiscoveryAiSearchPlan {
  region_codes: string[]
  keywords: string[]
  policy_types: string[]
  search_queries: string[]
  used_tools: string[]
}

export interface DiscoveryAiSearchResponse {
  run: DiscoveryRunItem
  plan: DiscoveryAiSearchPlan
  candidates: DiscoveryCandidateItem[]
  truncated: boolean
  skipped_llm_extract: boolean
}
