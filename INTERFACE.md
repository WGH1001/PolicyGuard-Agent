# INTERFACE · 策衡（PolicyGuard-Agent）

> 版本：v1.0.0（2026-12-27）
> 状态：**C0–C9.19（至 `ac85ba6`）已冻结提交；C9.20（全站收官抛光、深色主题适配、双主体雷达/检索闭环与定时官网更新巡检）已全量验收并随本轮提交。**
> 规则：已冻结签名严禁修改；如必须改，先经用户确认并回写本文件。

---

## 0. C1 已落地接口（内部）

```python
# backend/database.py
def create_schema(engine=None) -> Engine: ...
def init_db(engine=None) -> None: ...

# backend/services/policy_guard.py
class PolicyNotInterpretableError(ValueError): ...
def can_auto_interpret(policy: Policy) -> bool: ...
def assert_auto_interpretable(policy: Policy) -> Policy: ...

# scripts/import_pi_export.py
def verify_package(package_dir: Path = DEFAULT_PACKAGE) -> dict: ...
def load_package(package_dir: Path = DEFAULT_PACKAGE) -> PiPackage: ...
def import_package(session: Session, package: PiPackage) -> dict: ...
```

约束：

- `create_schema()` 只建表、不写种子；`init_db()` 建表 + 演示租户/账号种子。
- `assert_auto_interpretable()` 只允许 `content_status=full_text`、`auto_interpretation_enabled=true`、正文非空；36 篇 `link_only` 必须抛出 `PolicyNotInterpretableError`。
- `import_package()` 不写租户业务表；按 package 内 `policy_id` 做政策 upsert + 子表替换。

---

## 1. 核心算法接口（C3–C8 已冻结）

```python
# core/matching.py
def region_prefix(region_code: str | None) -> str: ...
def window_reason(policy, as_of: date) -> str | None: ...
def infer_eligible_subjects(title: str | None, issuer: str | None = None,
                            raw_text: str | None = None, policy_type: str | None = None) -> list[str]: ...
def is_subject_excluded(subject_type: str | None, eligible_subjects: list[str] | None) -> bool: ...
def load_matching_weights(config_path: Path | None = None) -> MatchingWeights: ...
def score_pair(profile, policy, industries, as_of=None, include_closed=False,
               weights=None) -> dict | None: ...
def rank_matches(items) -> list[dict]: ...

# backend/services/matching.py
def query_matches(session, tenant_id: int, profile_id: int | None = None,
                  as_of: date | None = None, include_closed: bool = False,
                  *, tier: str | None = None, keyword: str | None = None) -> dict: ...
def refresh_matches(session, tenant_id: int, profile_id: int | None = None,
                    as_of: date | None = None, include_closed: bool = False,
                    *, actor: dict | None = None) -> dict: ...
def get_match_summary(session, tenant_id: int, as_of: date | None = None) -> dict: ...

# core/text_normalize.py（C5 已实现）
def extract_text_legacy(raw_bytes: bytes, ext: str) -> str: ...
def extract_text_bj27(raw_bytes: bytes, ext: str) -> str: ...
def compute_policy_version(policy, file_shas, clause_count: int, clause_digest: str = '') -> str: ...
def extract_fact_tokens(text: str) -> list[tuple[str, str]]: ...

# core/citation_gate.py（C5 已实现）
def resolve_verified_source_path(storage_key: str, *, roots=None) -> tuple[Path, str]: ...
def read_verified(storage_key: str, expected_sha256: str, *, roots=None) -> tuple[bytes, str, str]: ...
def has_hard_errors(errors: list[dict] | None) -> bool: ...
def validate_citations(session, tenant_id: int, payload, *, enqueue_review: bool = True,
                       interpretation_id: int | None = None, enterprise_id: int | None = None) -> dict: ...
def validate_qa_citations(session, tenant_id: int, payload) -> dict: ...  # C6 共用检查 7–18

# core/policy_retriever.py（C6 已实现）
def retrieve_policy_clauses(question: str, candidates, *, top_k: int = 8,
                            min_score: float = 1.6, embedding_client=None) -> list: ...

# backend/services/self_check.py（C6 已实现）
def get_self_check(session, tenant_id: int, policy_id: str, *, profile_id: int | None = None) -> dict: ...
def submit_self_check(session, tenant_id: int, policy_id: str, answers: dict[str, str], *,
                      profile_id: int | None = None, note: str | None = None, actor: dict | None = None) -> dict: ...

# core/policy_react_agent.py（C9.13 已实现）
def has_external_web_intent(question: str) -> bool: ...
def is_history_rewrite_question(question: str, *, has_history: bool = False) -> bool: ...
def should_run_react(*, question: str, question_type: str, has_history: bool,
                     enable_react: bool | None, llm_client, is_real_gateway: bool) -> bool: ...
def tool_search_policy_clauses(tenant_id: int, ctx, args: dict) -> tuple[bool, str, str]: ...
def tool_get_match_breakdown(tenant_id: int, ctx, args: dict) -> tuple[bool, str, str]: ...
def tool_get_self_check_status(tenant_id: int, ctx, args: dict) -> tuple[bool, str, str]: ...
def tool_search_qa_attachments(tenant_id: int, ctx, args: dict) -> tuple[bool, str, str]: ...
def tool_web_search_gov(tenant_id: int, ctx, args: dict) -> tuple[bool, str, str]: ...
def iter_policy_react_loop(client, ctx, *, prof_ctx: str, history, model_name: str | None,
                           cancel_event=None): ...
def generate_suggested_questions(*, question: str, question_type: str, **kwargs) -> list[str]: ...

# backend/services/qa.py（C6/C9.7b/C9.11/C9.12/C9.13）
def classify_question(question: str) -> str: ...
def list_qa_policies(session) -> list[dict]: ...
def list_qa_sessions(session, tenant_id: int, *, q: str | None = None) -> dict: ...
def create_qa_session(session, tenant_id: int, *, policy_id: str | None = None,
                      title: str | None = None, is_pinned: bool = False, actor=None) -> dict: ...
def update_qa_session(session, tenant_id: int, session_id: int, *, title: str | None = None,
                      has_title: bool = False, is_pinned: bool | None = None, actor=None) -> dict: ...
def delete_qa_session(session, tenant_id: int, session_id: int, *, actor=None) -> dict: ...
def ask_policy_qa(session, tenant_id: int, question: str, *, policy_id: str | None = None,
                  session_id: int | None = None, profile_id: int | None = None,
                  history_turns: int | None = None, attachment_ids: list[int] | None = None,
                  replace_record_id: int | None = None, enable_react: bool | None = None,
                  actor: dict | None = None, llm_client=None, embedding_client=None) -> dict: ...
def validate_qa_stream_request(session, tenant_id: int, question: str, *, policy_id: str | None = None,
                               session_id: int | None = None, profile_id: int | None = None,
                               attachment_ids: list[int] | None = None,
                               replace_record_id: int | None = None, actor: dict | None = None,
                               llm_client=None) -> None: ...
def ask_policy_qa_stream(session, tenant_id: int, question: str, *, policy_id: str | None = None,
                         session_id: int | None = None, profile_id: int | None = None,
                         history_turns: int | None = None, attachment_ids: list[int] | None = None,
                         replace_record_id: int | None = None, enable_react: bool | None = None,
                         actor: dict | None = None, llm_client=None, embedding_client=None,
                         cancel_event=None): ...
def list_qa_records(session, tenant_id: int, *, policy_id=None, session_id: int | None = None,
                    profile_id=None, question_type=None, refused=None) -> dict: ...
def get_qa_record(session, tenant_id: int, record_id: int) -> dict: ...
def delete_qa_record(session, tenant_id: int, record_id: int, *, actor=None) -> dict: ...
def clear_qa_session(session, tenant_id: int, *, policy_id: str | None = None,
                     session_id: int | None = None, actor=None) -> dict: ...
def list_qa_attachments(session, tenant_id: int, *, policy_id: str | None = None,
                        session_id: int | None = None) -> list[dict]: ...
def delete_qa_attachment(session, tenant_id: int, attachment_id: int, *, actor=None) -> dict: ...
def validate_attachment_magic(ext: str, head_bytes: bytes, *, has_nul: bool = False) -> None: ...
def register_qa_attachment_from_disk(session, tenant_id: int, *, display_name: str, file_ext: str,
                                     disk_path, file_size: int, sha256: str, head_bytes: bytes,
                                     has_nul: bool = False, policy_id: str | None = None,
                                     session_id: int | None = None, actor=None) -> dict: ...
def flush_pending_attachment_deletes(session) -> int: ...

# scripts/migrate_c9_11_qa_attachments.py（C9.11）
def migrate(engine=None) -> dict: ...

# scripts/migrate_c9_12_qa_sessions.py（C9.12）
def migrate(engine=None) -> dict: ...

# scripts/migrate_c9_13_react_qa.py（C9.13）
def migrate(engine=None) -> dict: ...

# scripts/migrate_c6_qa.py（C6 已冻结）
def migrate(database_url: str | None = None) -> dict[str, list[str]]: ...

# core/clause_diff.py（C7 已实现）
def find_related_version_policies(session, policy) -> list: ...
def compute_clause_diff(session, policy_id: str, *, compare_to: str | None = None) -> dict: ...

# backend/services/watchlist.py（C7 已实现）
def allowed_next_statuses(current_status: str, policy_status: str) -> list[str]: ...
def claim_watchlist_item(session, tenant_id: int, *, policy_id: str, owner=None,
                         target_deadline=None, note=None, profile_id=None, actor=None) -> dict: ...
def list_watchlist_items(session, tenant_id: int, *, status=None, keyword=None, profile_id=None) -> dict: ...
def update_watchlist_item(session, tenant_id: int, item_id: int, *, owner=None, has_owner=False,
                          target_deadline=None, has_target_deadline=False, note=None, has_note=False,
                          status=None, acknowledge_change=False, actor=None) -> dict: ...
def get_watchlist_history(session, tenant_id: int, item_id: int) -> dict: ...
def delete_watchlist_item(session, tenant_id: int, item_id: int, *, actor=None) -> dict: ...
def list_watchlist_changes(session, tenant_id: int, *, profile_id=None) -> dict: ...

# backend/services/calendar.py（C7 已实现）
def classify_obligation(policy, window=None) -> tuple[str, str]: ...
def compute_remind_level(due_at, as_of) -> tuple[int | None, str, str]: ...
def sync_watchlist_item_obligations(session, item, policy, *, as_of=None, force_due_refresh=False) -> dict[str, int]: ...
def list_calendar_obligations(session, tenant_id: int, *, as_of=None, month=None, obligation_type=None,
                              remind_level=None, status=None, profile_id=None) -> dict: ...
def sync_calendar_obligations(session, tenant_id: int, *, profile_id=None, as_of=None, actor=None) -> dict: ...
def update_calendar_obligation(session, tenant_id: int, obligation_id: int, *, status=None,
                               due_at=None, has_due_at=False, note=None, has_note=False,
                               as_of=None, actor=None) -> dict: ...

# scripts/migrate_c7_watchlist.py（C7 已冻结）
def migrate(database_url: str | None = None) -> dict[str, object]: ...

# core/source_guard.py（C3 / C9.6a / C9.19）
def validate_source_url(url: str) -> str: ...
def check_host_dns(hostname: str, *, resolver=None) -> tuple[str, str | None]: ...
def probe_source_url(url: str, *, timeout: float = 8.0, max_redirects: int = 3,
                     resolver=None, http_client_factory=None) -> dict: ...
def validate_public_http_url(url: str) -> str: ...
def safe_fetch_public_url(url: str, *, max_bytes: int = 5 * 1024 * 1024, timeout: float = 15.0,
                          max_redirects: int = 3, resolver=None, http_client_factory=None) -> dict: ...
def split_text_into_clauses(extracted_text: str) -> list[dict]: ...

# backend/services/policy.py（C3 / C9.18 / C9.19）
def clean_policy_title(title: str | None) -> str: ...
def list_policies(session, *, page=1, page_size=20, keyword=None, region_code=None,
                  industry_code=None, policy_type=None, status=None, content_status=None,
                  source_id=None, sort='published_desc') -> dict: ...
def get_policy_facets(session) -> dict: ...
def get_policy_versions(session, policy_id: str) -> dict: ...
def import_manual_policy(session, *, raw_bytes: bytes, ext: str, title: str, source_id: str,
                         region_code: str, policy_type: str, industry_codes=None, **kwargs) -> dict: ...
def update_policy_status(session, policy_id: str, *, raw_fields: dict, actor=None) -> dict: ...
def backfill_link_only_policy_bytes(session, policy_id: str, *, raw_bytes: bytes, ext: str,
                                    source_url=None, actor=None) -> dict: ...
def backfill_link_only_policy_from_url(session, policy_id: str, *, override_url=None,
                                       actor=None, fetcher=None, resolver=None, http_client_factory=None) -> dict: ...
def backfill_link_only_batch(session, *, policy_ids=None, limit: int = 50,
                             actor=None, fetcher=None, resolver=None, http_client_factory=None) -> dict: ...

# backend/services/policy_update.py（C9.19）
def check_policy_official_update(session, policy_id: str, *, actor=None, fetcher=None,
                                 resolver=None, http_client_factory=None) -> dict: ...
def check_policies_official_updates_batch(session, *, policy_ids=None, limit: int = 30,
                                          actor=None, fetcher=None, resolver=None, http_client_factory=None) -> dict: ...

# backend/services/source.py（C3 已实现）
def list_sources(session, *, level=None, status=None, origin=None, keyword=None) -> dict: ...
def create_source(session, *, source_name: str, **kwargs) -> dict: ...
def update_source(session, source_id: str, *, fields: dict, actor=None) -> dict: ...
def check_source_connectivity(session, source_id: str, *, actor=None,
                              resolver=None, http_client_factory=None) -> dict: ...

# scripts/migrate_c3_sources.py（C3 已实现）
def migrate(database_url: str | None = None) -> dict[str, object]: ...

# core/handout.py（C8 已实现）
def encode_qr_matrix(text: str) -> tuple[int, list[list[int]]]: ...
def render_qr_svg(mat: list[list[int]], *, quiet_zone: int = 4) -> str: ...
def generate_qr_svg_data_uri(url: str | None) -> str | None: ...
def list_available_handouts(session, tenant_id: int, *, profile_id: int | None = None) -> dict: ...
def build_handout(session, tenant_id: int, policy_id: str, *, profile_id: int | None = None) -> dict: ...

# core/platform_security.py（C8.5a 已实现）
def reset_captcha_state() -> None: ...
def check_and_record_captcha_rate(client_ip: str) -> bool: ...
def issue_captcha() -> dict: ...
def verify_captcha(captcha_id: str | None, captcha_code: str | None) -> bool: ...
def get_agreement_payload() -> dict: ...
def extract_client_ip(headers, fallback_host: str | None = None) -> str: ...
def mask_ip(raw_ip: str | None) -> str: ...
def redact_query_string(raw_query: str | None, max_length: int = 512) -> str: ...
def normalize_password_policy(settings_row=None) -> dict: ...
def resolve_effective_security_flags(settings_row=None) -> tuple[bool, bool]: ...
def build_password_policy_hint(policy: dict | None = None) -> str: ...
def validate_password_against_policy(raw_password: str | None, policy: dict | None = None) -> tuple[bool, str, str]: ...

# backend/middleware/traffic_log.py（C8.5a 已实现，纯 ASGI）
class TrafficLogMiddleware: ...

# backend/auth.py（C5/C8.5a 新增）
def require_reviewer(user_payload: dict | None) -> dict: ...
def classify_audit_category(action: str | None, target: str | None = None) -> str: ...

# scripts/migrate_c8_5a_security_logs_branding.py（C8.5a 已实现）
def migrate(engine=None) -> dict: ...

# backend/services/notifications.py（C8.5b 已实现）
def sanitize_notification_text(raw: str | None, *, max_len: int = 500) -> str: ...
def create_notification_safe(session, *, tenant_id: int, recipient_user_id: int, category: str, title: str, content: str, **kwargs) -> bool: ...
def create_notification_bg(session_factory, **kwargs) -> bool: ...
def notify_review_enqueued_safe(session, *, source_tenant_id: int, policy_title: str, review_code: str | None = None) -> int: ...
def notify_review_resolved_safe(session, *, target_tenant_id: int, creator_username: str | None, policy_title: str, action: str, **kwargs) -> int: ...
def list_notifications(session, tenant_id: int, recipient_user_id: int, **kwargs) -> dict: ...
def mark_notification_read(session, tenant_id: int, recipient_user_id: int, notification_id: str) -> dict: ...
def mark_all_notifications_read(session, tenant_id: int, recipient_user_id: int, *, category: str | None = None) -> dict: ...

# backend/services/dictionaries.py（C8.5b 已实现）
def get_dictionary_summary(session) -> dict: ...
def list_dictionaries(session, tenant_id: int, *, dict_type: str | None = None, include_disabled: bool = False) -> list[dict]: ...
def create_dictionary(session, tenant_id: int, **kwargs) -> dict: ...
def update_dictionary(session, tenant_id: int, dict_id: str, **kwargs) -> dict: ...
def toggle_dictionary(session, tenant_id: int, dict_id: str, *, actor=None) -> dict: ...
def validate_user_group_codes(session, tenant_id: int, *, department_code=None, position_code=None) -> tuple[str | None, str | None]: ...

# backend/services/search.py（C8.5b 已实现）
def search_all(session, tenant_id: int, *, q: str | None, category: str = 'all', policy_status=None, sort_by: str = 'relevance', page: int = 1, page_size: int = 20) -> dict: ...

# scripts/migrate_c8_5b_notify_dict_search.py（C8.5b 已实现）
def migrate(engine=None) -> dict: ...

# backend/services/interpretation.py（C5 已实现）
def get_policy_detail(session, policy_id: str) -> dict: ...
def get_interpretation(session, tenant_id: int, policy_id: str, *, profile_id: int | None = None) -> dict: ...
def generate_interpretation(session, tenant_id: int, policy_id: str, *,
                            profile_id: int | None = None, actor: dict | None = None, llm_client=None) -> dict: ...

# backend/services/review.py（C5 已实现）
def list_reviews(session, *, status=None, review_type=None, policy_id=None) -> dict: ...
def get_review_detail(session, review_id_or_code: str) -> dict: ...
def decide_review(session, review_id_or_code: str, action: str, *,
                  actor: dict, note: str | None = None, revised_payload: dict | None = None) -> dict: ...

# scripts/migrate_c5_interpretation.py（C5 已实现）
def migrate(database_url: str | None = None) -> dict[str, list[str]]: ...
```

## 2. C2 企业画像接口（已实现，待确认冻结）

```python
# backend/services/dictionary.py
def get_facets(session) -> dict: ...
def lookup_from_dictionary(session, name: str, intro: str | None = None) -> dict: ...
def build_attribute_status(*, region_code, industry_code, scale, policy_types,
                           qualifications, keywords, existing=None) -> dict[str, str]: ...

# backend/services/enterprise.py
def list_enterprises(session, tenant_id: int, *, include_archived: bool = False) -> list[dict]: ...
def count_enterprise_quota(session, tenant_id: int) -> tuple[int, int]: ...  # 返回 (未归档数, 已归档数)，不设硬上限
def get_enterprise(session, tenant_id: int, enterprise_id: int) -> dict | None: ...
def create_enterprise(session, tenant_id: int, payload: dict, actor: dict) -> dict: ...
def update_enterprise(session, tenant_id: int, enterprise_id: int,
                      payload: dict, actor: dict) -> dict: ...
def activate_enterprise(session, tenant_id: int, enterprise_id: int, actor: dict) -> dict: ...
def archive_enterprise(session, tenant_id: int, enterprise_id: int, actor: dict) -> dict: ...
def lookup_enterprise(session, tenant_id: int, name: str, intro: str | None = None) -> dict: ...
def smart_intake(session, tenant_id: int, name: str | None = '', intro: str | None = None,
                 gateway=None, *, actor: dict | None = None, subject_type: str = 'enterprise',
                 source_url: str | None = None, input_source: str | None = None,
                 file_discarded: bool = False, **kwargs) -> dict: ...
def smart_intake_from_file(session, tenant_id: int, *, raw_bytes: bytes, filename: str,
                           subject_type: str = 'enterprise', name: str | None = None,
                           gateway=None, actor: dict | None = None) -> dict: ...
def ensure_demo_enterprise(session, tenant_id: int | None = None) -> dict: ...

# backend/services/profile.py
def get_active_profile(session, tenant_id: int) -> dict | None: ...
def confirm_profile(session, tenant_id: int, enterprise_id: int,
                    payload: dict, actor: dict) -> dict: ...

# scripts/migrate_c2_enterprise.py
def migrate_c2_enterprise(engine=None) -> dict: ...
```

约定：

- `lookup_enterprise()` 只做确定性字典兜底，零 LLM 调用；`smart_intake()` 双轨入口：无 `PRIVATE_API_KEY` → `mode="dictionary"`（`fallback_reason=None`），内网白名单拦截/超时/非法 JSON/敏感输出 → `mode="dictionary_fallback"`（带明确 `fallback_reason`），成功 → `mode="llm"` 且过字典与白名单校验。
- 所有函数首参 `tenant_id` 必须来自 token；body/query 传入 `tenant_id` 一律 422 `tenant_id_not_allowed`。
- 跨租户查询返回 `None` 或抛 404 `enterprise_not_found`；不得返回空列表冒充成功。
- **单租户未归档企业数量不设硬上限**（2026-12-14 用户拍板解除原 20 户限制；`GET /api/enterprises` 保留 `used`、`archived_count` 统计字段，`limit` 固定返回 `None` 兼容旧调用方）；同一 tenant 同时最多 1 个 `is_active=true AND archived_at IS NULL`（数据库部分唯一索引 `uq_enterprise_tenant_single_active`）；`activate_enterprise()` 同事务先置其他企业 `false` 再置目标 `true`，自激活幂等返回 200；已归档企业激活/编辑/确认返回 409 `enterprise_archived`。
- 画像字段仅允许 `region_code`、`industry_code`（单值，C4 匹配按单元素列表适配）、`scale`、`policy_types`、`keywords`、`qualifications`、`attributes`；明细/财务/社保/审计/证件原件/附件等敏感键返回 422 `sensitive_field_rejected`；`employee_count`/`unified_social_credit_code`/`established_at`/`user_id`/`is_active` 等非白名单字段返回 422 `field_not_allowed`；非 JSON / multipart 请求返回 415 `unsupported_media_type`。
- `ensure_demo_enterprise()` 受 `SEED_DEMO_DATA=0/false/no/off` 约束；关闭时返回 `{"skipped": true, ...}`，不连库、不写行。

## 3. C2 数据类（规划）

```python
@dataclass(frozen=True)
class EnterpriseDraft:
    name: str
    region_code: str | None
    industry_code: str | None
    scale: str | None
    qualifications: list[str]
    keywords: list[str]
    attribute_status: dict[str, str]   # KNOWN | UNKNOWN | NOT_APPLICABLE
    mode: str                          # dictionary | llm | dictionary_fallback
    provenance: dict
    needs_confirmation: bool = True

@dataclass(frozen=True)
class ProfileResult:
    enterprise_id: int
    is_active: bool
    profile_status: str
    attributes: dict
    confirmed_at: str | None
```

## 4. 核心数据类（C4/C5 规划）

```python
@dataclass(frozen=True)
class MatchItem:
    policy_id: str
    title: str
    relevance: Literal['strong', 'possible', 'low']
    score: Decimal
    score_breakdown: dict
    matched_fields: list[str]
    match_reasons: list[str]
    deadline: date | None
    window_closed: bool

@dataclass(frozen=True)
class Citation:
    clause_id: str
    char_start: int
    char_end: int
    quote: str

@dataclass(frozen=True)
class GateResult:
    publishable: bool
    review_status: Literal['auto_checked', 'needs_human_review']
    errors: list[dict]
    citations: list[dict]
    facts: list[dict]
    review_id: str | None
```

## 5. API 契约

- 所有租户接口从 token 取 `tenant_id`，不接受前端传租户。
- 跨租户一律 404，不泄露存在性。
- 错误结构：`{"detail": {"code": "...", "message": "..."}}`。
- C2 错误码：`enterprise_name_exists`（409）、`enterprise_archived`（409）、`enterprise_not_found`（404）、`no_active_enterprise`（404）、`tenant_id_not_allowed`（422）、`sensitive_field_rejected`（422）、`field_not_allowed`（422）、`required_field_missing`（422）、`invalid_region_code`（422）、`invalid_industry_code`（422）、`invalid_scale`（422）、`unsupported_media_type`（415）、`profile_not_confirmed`（409，C4 消费）。（原 `enterprise_limit_reached` 已随 2026-12-14 解除 20 户上限决策移除。）
- C4 错误码：`invalid_date`（422）、`invalid_tier`（422）、`invalid_profile_id`（422）、`tenant_id_not_allowed`（422）、`no_active_enterprise`（404）、`enterprise_not_found`（404）、`profile_not_confirmed`（409）、`enterprise_archived`（409）；`score` 与 `score_breakdown.*` 统一以 4 位定点 `Decimal` 字符串输出（例 `"0.7500"`）。
- C8.5a 新增端点与错误码：
  - `GET /api/auth/captcha`（公开，IP 限流 `429 captcha_rate_limited`）、`GET /api/auth/agreement`（公开）；
  - `POST /api/auth/login` 启用策略时返回 `422 agreement_required` / `422 captcha_invalid`；
  - `POST /api/auth/users`（重名 `409` 分离）、`POST /api/auth/users/{id}/reset-password`、`POST /api/auth/password` 统一校验返回 `422 password_policy_violation`；
  - `GET /api/audit/logs` / `/export.csv` 支持 `?category=`（4 类业务分类 + 历史 NULL 实时归类）；`GET /api/audit/traffic-logs` / `/traffic-export.csv` 仅 `admin`；
  - `GET /api/platform/branding`（公开；**不改 `/api/config/ui`**）、`PUT /api/platform/branding`（`admin`）、`POST /api/platform/branding/logo`（`admin`；`.svg`/非图像 `422 unsupported_logo_format`、超 512 KB `413 logo_too_large`、超 `4096×4096` `422 logo_dimensions_exceeded`）、`GET/PUT /api/platform/security-policy`（`admin`）。
- C8.5b 新增端点与错误码：
  - `GET /api/notifications`、`POST /api/notifications/{notification_id}/read`（跨用户/跨租户 `404 notification_not_found`）、`POST /api/notifications/read-all`；
  - `GET /api/dictionaries/summary`（核心只读字典实时统计）、`GET /api/dictionaries`、`POST /api/dictionaries`（`admin`，重码 `409 dictionary_code_exists`）、`PUT /api/dictionaries/{dict_id}` / `POST /api/dictionaries/{dict_id}/toggle`（跨租户 `404 dictionary_not_found`）；用户绑定跨租户/停用编码返回 `422 invalid_dictionary_code`；
  - `GET /api/search`（拦截 `?tenant_id=` 返回 `422 tenant_id_not_allowed`，空白 `q` 返回空态，支持 `category`/`policy_status`/`sort_by=relevance|time_desc|time_asc`）。
- C9 生产编排与运维契约：
  - `backend/main.py::parse_cors_origins(env_value=None)`：动态合并 `CORS_ORIGINS` 逗号分隔白名单，严格丢弃 `*` 及含通配项；
  - `scripts/check_prod_env.py::validate_prod_env(env)`：离线预检门禁，阻断非生产开关、弱/默认 `AUTH_SECRET`、开发口令、`CORS_ORIGINS=*`/占位符（零明文输出）；
  - `scripts/init_prod.py::run_init_prod(...)`：一键幂等串联 `init_db()` → 8 份迁移 → 两批政策数据包导入 → 可选 `SEED_DEMO_DATA=1` 种子；
  - `scripts/package_offline_bundle.py::build_offline_bundle(...)`：白名单导出 `policyguard-offline-deploy-<ver>.tar.gz`（含 4 镜像与 `SHA256SUMS`，禁含 `.env`/`.git`/`data/pgdata`/`tests/`）。
- C9.5 侧栏主题重构与全链路 Token 成本统计契约：
  - `core/llm_gateway.py`：`get_effective_pricing_catalog()`、`LLMClient.set_usage_hook(cb)`、`_calc_and_record_usage(..., call_type='chat', usage_estimated=False)`（6 位 `Decimal` `ROUND_HALF_UP`，大小写不敏感匹配 `pricing`，未配单价返回 `None` 绝不虚报 `0`）；
  - `backend/services/llm_usage.py`：`attach_llm_usage_hook(client, session_or_bind, *, tenant_id, user_id=None, module='other', target_id=None)` 与 `record_usage_fallback(...)`（独立短会话 + SQLite 写锁重试 + best-effort 不阻断；`enterprise_intake` 强制 `target_id=None` 零敏感明文）；
  - `scripts/migrate_c9_5_llm_usage.py::migrate(engine=None)`：SQLite / PG16 幂等创建 `llm_usage_logs` 表及索引；
  - `GET /api/platform/llm-usage/summary`（默认 `scope='all'`、`days=30`、支持 `tenant_id`/`module`）、`GET /api/platform/llm-usage/logs`（分页）、`GET /api/platform/llm-usage/export`（UTF-8 BOM CSV + 公式注入防护 + 审计记录），全部强制 `require_admin`（未登录 `401`、非管理员 `403`）；
  - `frontend/src/stores/branding.ts::BRAND_THEME_OPTIONS`：集中维护 `light`（工业浅岩灰）/ `slate`（暖砂燕麦灰）/ `navy`（深蓝指挥台）元数据，供顶栏主题切换器与 `BrandingThemePanel.vue` 复用。
- C9.6a 重点地区栏目巡检、单篇 URL 直抓与统一候选池入库契约：
  - `core/source_guard.py::safe_fetch_url(url, *, timeout=15.0, max_bytes=10*1024*1024, max_redirects=3, resolver=None, http_client_factory=None)`：`trust_env=False`、`follow_redirects=False`，初始与每一跳 `301/302/303/307/308` 均重跑 `validate_source_url()` + `check_host_dns()`（拦商业域/私网 IP/`198.18.0.0/15` Fake-IP），体积上限 10 MB，`403/429` 返回 `status='anti_bot'`；
  - `core/policy_fetcher.py`：`extract_channel_links`、`detect_anti_bot_or_empty`（文本型 `.pdf` 少于 20 字报错 `scanned_pdf_unsupported`，HTML 命中验证码/JS 跳转/正文不足报 `anti_bot` 或 `parse_failed`）、`extract_policy_metadata`（复用 `FACT_TOKENS['document_no']`）、`fetch_and_extract_policy`（复用 `core/text_normalize.py::extract_text_bj27`）；
  - `backend/services/policy.py::import_manual_policy(..., allow_verified_pdf: bool = False)`：默认 `False` 保持 `POST /api/policies/import` 拒绝 `.pdf` 契约，仅 URL 直抓/候选批量入库传入 `allow_verified_pdf=True` 放行文本型 `.pdf`；
  - `backend/services/policy_discovery.py`：`load_discovery_channels`（18 条全国 `000000` / 北京 `110000` / 辽宁 `210000` / 沈阳 `210100` `*.gov.cn` 栏目）、`sync_discovery_channel_sources`（按 `source_id` 存在即跳过，绝不覆写既有台账）、`ensure_official_domain_source`（按域名自动登记 `SRC-GOV-<8位HASH>`）、`run_channel_patrol`、`fetch_single_url_preview`、`import_url_candidate`（仅接受后端签发 `candidate_id`，入库/忽略后即时清理 `PI_STORAGE_ROOT/discovery_cache/` 临时文件）、`batch_import_candidates`（逐条 SAVEPOINT，并发 SHA 冲突转标 `duplicate_sha256`）、`ignore_candidate`、`cleanup_stale_discovery_cache(days=7)`；
  - 路由（全部强制 `require_admin`，非管理员 `403`，注册在动态参数路由之前）：`GET /api/sources/discovery/channels`、`POST /api/sources/discovery/patrol`、`GET /api/sources/discovery/runs`、`GET /api/sources/discovery/candidates`、`POST /api/sources/discovery/candidates/batch-import`、`POST /api/sources/discovery/candidates/{candidate_id}/ignore`、`POST /api/policies/fetch-url`、`POST /api/policies/import-url`；
  - `scripts/migrate_c9_6_discovery.py::migrate(engine=None)`（支持 `Engine | str | None`）：SQLite / PG16 幂等创建 `policy_discovery_runs` 与 `policy_discovery_candidates` 表并同步缺失的官方栏目来源至 `policy_sources`（已接入 `scripts/init_prod.py`）；`scripts/package_offline_bundle.py::_FORBIDDEN_PARTS` 包含 `'discovery_cache'`；
  - 前端：`DiscoveryPanel.vue`（预列 `frontend/components.d.ts`）挂入 `SourcesPanel.vue`（来源台账 / 政策巡检与候选池切换），`PoliciesView.vue` 导入弹窗新增 `url`（「官方 URL 抓取」）模式。
- C9.6b AI 政策发现 Agent、扩展口、轻量定时巡检与 C9.6a 底座热修契约：
  - `core/source_guard.py::safe_fetch_url`：改用 `client.stream('GET', ...)` 分块累计并在超 `max_bytes` 时立即中断（兼容无 `stream()` 方法的 Mock 客户端）；显式拒绝 `image/*`/`video/*`/`audio/*`/`application/zip`/`application/x-rar-compressed` 与无文档后缀的 `application/octet-stream`，返回 `status='unsupported_mime'`；
  - `core/policy_fetcher.py`：长正文（`len >= 300`）且非 `403/429` 时不再套用 `_ANTI_BOT_RE`，`extracted_preview` 统一截断至前 `1500` 字；
  - `backend/services/policy_discovery.py` + `sources.py` / `policies.py`：待删缓存登记 `session.info` 并由 SQLAlchemy `after_commit` 钩子及路由 `flush_pending_cache_deletes(session)` 在提交后物理删除（回滚保留）；`region_code` 微调同步回写 `region_name`；`cleanup_stale_discovery_cache` 修复 UTC 时区偏移；巡检跳过已忽略/拦截 URL 与 `PolicyFile.source_url`；同 URL `pending` 预览原地刷新复用；新增 `run_scheduled_patrol(session_factory)`（DB 周期防重入 + 可选 Redis `SET NX EX` 锁）；
  - `backend/services/policy_discovery_agent.py`：`run_ai_policy_discovery`、`run_site_search_tool`（`{query}` `quote_plus` 编码）、`fetch_search_proxy_results`（读取环境变量 `DISCOVERY_SEARCH_ENDPOINT`，`trust_env=False`、`follow_redirects=False`、不对其自身调用 `check_host_dns()`，结果强验 `*.gov.cn`）；Step 1 / Step 4 统一走 `get_llm_client()` 透传 `reasoning_effort='low'`，传入 `actor.tenant_id` 与 `actor.uid` 记入 `module='policy_discovery'`；`max_candidates` 上限 `10`（默认 `5`）、最多扫 `6` 栏目、总预算 `50s`；Step 3 硬验真后立即查重，无 `new` 条目彻底跳过 Step 4；
  - `POST /api/sources/discovery/ai-search`（强制 `require_admin`）；`backend/services/llm_usage.py` 与 `UsageCostPanel.vue` 增补 `policy_discovery`（`AI 政策发现`）；`frontend/src/api/index.ts` 为 `aiSearch`/`runPatrol` 配置 `timeout: 150000`；`backend/main.py` `lifespan` 仅在 `DISCOVERY_SCHEDULE_ENABLED=1` 时延迟等待周期后以 `asyncio.to_thread` 非阻塞调度并在关闭时取消退出；`.env.example` / `deploy/.env.prod.example` / `docker-compose*.yml` 透传 `DISCOVERY_SEARCH_ENDPOINT`、`DISCOVERY_SCHEDULE_ENABLED`（默认 `0`）、`DISCOVERY_SCHEDULE_INTERVAL_HOURS`（默认 `24`）。
- C9.7a 侧栏瘦身、可插拔搜索、核心字典明细与一页纸优化契约：
  - `core/policy_fetcher.py::_validate_file_magic(raw_bytes, ext)`：在正文解析前校验 `.pdf`（`%PDF-`）与 `.docx`（`PK\x03\x04`）字节魔数，不匹配直接返回 `verification_status='parse_failed'`（`invalid_file_magic`），阻止伪装错误 HTML 流入解析器；
  - `backend/services/policy_discovery_agent.py`：工具 C 支持 `DISCOVERY_SEARCH_PROVIDER`（`auto` | `searxng` | `bocha` | `zhipu` | `qianfan`）与 `DISCOVERY_SEARCH_API_KEY`（仅读服务端环境变量，严禁前端传入或日志打印），查询自动附加 `site:gov.cn`，`zhipu` 显式携带 `search_engine='search_std'` 且 `search_query <= 70` 字符，所有返回 URL 仍逐条强制过 `validate_strict_gov_url` 与 `safe_fetch_url`；
  - `backend/services/policy_discovery.py`：巡检新候选通知 `link_path='/admin/discovery'`；
  - `GET /api/dictionaries/core/{kind}`（`backend/routers/dictionaries.py` + `backend/services/dictionaries.py::list_core_dictionary_items`，登录后可读，支持 `regions` / `industries` / `policy_types` / `application_windows`，非法 `kind` 返回 `422 invalid_core_dictionary_kind`）；
  - 前端：`App.vue` 移除 `.sidebar-footer` 并在「管理与复核」升格 `/admin/discovery`（`AdminDiscoveryView.vue`）、`/admin/usage`（`AdminUsageView.vue`）、`/admin/audit`（`AuditLogView.vue`）、`/admin/settings`（`AdminSettingsView.vue` 精简为 4 Tab `users`/`branding`/`model`/`dictionaries` 并自动 `router.replace` 重定向旧 `?tab=sources|usage|audit`）；`DictionaryPanel.vue` 支持核心卡片点击展开只读明细表；`HandoutView.vue` 优化 A4 紧凑排版、调淡水印避让页眉并按 `clause_no + quote` 去重核验出处；
  - 编排与环境：`deploy/searxng/settings.yml`（配非默认 `secret_key` 与 `json` 输出）通过 `docker-compose.yml` `profiles: ["search"]` 按需启用（不进 `docker-compose.prod.yml`），`.env.example` / `deploy/.env.prod.example` / `docker-compose*.yml` 补齐 `DISCOVERY_SEARCH_PROVIDER` 与 `DISCOVERY_SEARCH_API_KEY` 透传。
- C9.7b 按政策分会话流式多轮问答、停止生成与重新生成契约：
  - `core/llm_gateway.py::LLMClient.chat_stream`：在 `for chunk in stream_iter:` 外增加 `try ... finally` 安全关闭底层 `stream_iter`（存在可调用 `close()` 时），函数签名与返回结构保持不变；
  - `backend/schemas.py`：`QaAskIn` 新增 `history_turns: int = Field(default=0, ge=0, le=5)`（保持既有同步接口无状态兼容），新增 `QaAskStreamIn(QaAskIn)` 覆写默认 `history_turns: int = Field(default=3, ge=0, le=5)`；
  - `backend/services/qa.py`：抽取共享 `_prepare_qa_context`、`validate_qa_stream_request`、`ask_policy_qa_stream`、`_load_qa_history`（严格同 `tenant_id` + 同 `policy_id` 或全库综合 `IS NULL` + `refused.is_(False)`，最近 `0..5` 轮）、`_StreamDelimiterFilter`（尾缓冲过滤 `---CITATIONS_JSON---` 分隔符及整体 JSON 兜底）；完整保留三道 0-Token 拦截（不调模型、不写 `llm_usage_logs`）；流结束强制过 `validate_qa_citations`，失败写 `qa_citation_rejected` 审计并落库 `_CITATION_FAILED_REFUSAL_TEXT`（严禁落脏正文）；复用 `chat_stream` 内置 `usage_hook` 记入 `module='qa'`（仅无 hook 时兜底记账，避免双重计费）；
  - `backend/routers/qa.py`：新增 `POST /api/qa/ask/stream`（强制鉴权、禁止 query/body 传 `tenant_id`），通过后台线程 + `queue.Queue` 桥接同步流并检测 `await request.is_disconnected()` 中止消费且不写半截 `qa_records`；返回 `StreamingResponse(..., media_type='text/event-stream')` 并设置 `Cache-Control: no-cache`、`Connection: keep-alive`、`X-Accel-Buffering: no`；保留 `POST /api/qa/ask` 原契约；
  - 前端：`frontend/src/api/sse.ts::postSseStream`（`fetch` + `ReadableStream` + `AbortController`，读取 `policyguard_auth` Bearer Token，兼容 `\r\n\r\n`/`\n\n` 与 401 跳转）；`frontend/src/api/types.ts` 与 `index.ts` 新增 `qaApi.askStream` 与流事件类型；`frontend/src/views/QaView.vue` 重构为左侧「按政策分组会话列表（置顶全库综合 + 新建/切换政策会话）」+ 右侧「时间正序多轮对话流」（打字机增量、停止生成局部标「已手动停止生成（未保存）」、重新生成、引用定位跳转）。
- C9.8 五容器默认编排与离线 5 镜像打包升级契约：
  - `docker-compose.yml` 移除 `searxng` 的 `profiles: ["search"]`，默认拉起五容器（`nginx`/`app`/`postgres`/`redis`/`searxng`）；镜像引用统一为 `docker.io/searxng/searxng:latest`，仅 `expose: ["8080"]`（不映射宿主机端口），保留 `./deploy/searxng:/etc/searxng:rw`，新增内网自探活 `healthcheck`（`wget` / `python3 urllib` 双兜底）；`app.depends_on` 严禁依赖 `searxng`；
  - 环境变量默认口径：`docker-compose.yml`、`docker-compose.prod.yml`、`.env.example`（清理末尾重复键）与 `deploy/.env.prod.example` 统一 `DISCOVERY_SEARCH_PROVIDER=auto`、`DISCOVERY_SEARCH_ENDPOINT=http://searxng:8080/search`（改用商业 API 可配 `DISCOVERY_SEARCH_API_KEY`，置空且无 Key 关闭工具 C）；
  - `scripts/package_offline_bundle.py` 的 `images_spec` 补入第 5 项 `('docker.io/searxng/searxng:latest', 'searxng-latest.tar.gz')`，随包携带 `deploy/searxng/settings.yml`；`deploy/install.sh` 与 `deploy/uninstall.sh` 更新五容器文案并在启动前安全放权 `deploy/searxng`。
- C9.9 政策发现全国地区与搜索体验优化契约：
  - 会话级 AI 临时结果与多管理员归属隔离：`clear_ai_pending_candidates(session, *, owner_sub)`（不自行 `commit`，走 `after_commit` 延后删盘）严格限定 `discovery_mode='ai_discovery' AND status='pending'` 且所属 `PolicyDiscoveryRun.triggered_by == owner_sub`；`run_ai_policy_discovery(..., clear_previous_pending=True)` 在 Step 1 规划成功后清理本人旧 AI `pending` 并立即 `session.commit()` 释放写锁与删盘；`_build_skip_urls` / `_build_pending_shas` 不再跨管理员跳过他人 `ai_discovery + pending`；`list_discovery_candidates(..., current_user_sub=...)` 仅返回共享记录 + 本人 AI `pending`，并返回 `ignored_count`（严格 `status='ignored' AND dup_status='new'`）与 `ai_pending_count`；
  - 登出清理与可逆「不再推荐清单」：新增 `POST /api/auth/logout`（`get_optional_user`，仅对有效 `admin` 清理本人 AI `pending`，对非管理员/匿名恒 `200`）；`POST /api/sources/discovery/candidates/{clear-ai,batch-ignore,batch-restore}`（静态路由在 `{candidate_id}` 之前）与 `POST /api/sources/discovery/candidates/{candidate_id}/restore`（全部强制 `require_admin`、禁传 `tenant_id`，撤回写 `policy_discovery_unblock` 审计并物理删除屏蔽行解除跳过）；
  - 超时/条数/精准度：`_PROXY_TIMEOUT_SECONDS=30.0`、`_DEFAULT_BUDGET_SECONDS=240.0`（告警动态展示 `int(eff_budget)`）、`_DEFAULT_MAX_CANDIDATES=10`、`_HARD_MAX_CANDIDATES=50`（`DiscoveryAiSearchIn.max_candidates` 上限 `50`，前端 `aiSearch`/`runPatrol` 超时 `300000ms`）；工具 A 仅保留 `sc > 0` 命中链接；`core/policy_fetcher.py::_is_index_page` 拦截纯政务导航/索引页（`parse_failed / index_page_rejected`）并扩展全国站点标题后缀正则；`deploy/searxng/settings.yml` 默认仅启用 `bing`（禁用 `baidu`/`sogou`/`360search`）；
  - 全国标准地区库：`config/china_regions.json`（365 条：`000000` + 31 省/直辖市/自治区 + 333 地级市/州/盟）+ `scripts/migrate_c9_9_regions.py`（仅补缺不覆写，接入 `scripts/init_prod.py`，不改 `init_db()`）；`policy_discovery_agent.py` 解除 4 地区硬锁，支持标准编码/别名/自定义区县园区词注入 `search_queries`（跨省无本地栏目仅搭国家级 `000000` 栏目）；
  - 前端：`DiscoveryPanel.vue` 升级「不再推荐」+ `ElPopconfirm`、批量不再推荐、「不再推荐清单 (N)」与单条/批量撤回、「清空本次结果」、动态 `facets.regions` + `filterable` + `allow-create` + `:persistent="false"`、拆分为 `isImportable` / `isRowCheckable`；`App.vue` 主动点击退出且 `isAdmin` 时先 `await authApi.logout().catch(() => {})`；`frontend/components.d.ts` 预列 `ElPopconfirm`。
- C9.10 自定义模型参考单价（元 / 百万 Tokens）、三级回落与安全回补契约：
  - 统一口径与精确换算：`config/models.yaml` 与 `_calc_and_record_usage`（`/ Decimal('1000')`）保持原「元 / 千 Tokens」口径；新增个人配置列、全局表与管理接口统一采用「元 / 百万 Tokens」（`*_per_m`），全程走 `Decimal` `×1000 / ÷1000`；`backend/services/llm_usage.py::format_decimal_plain` 用 `format(dec, 'f')` 去尾零与小数点（严禁 `Decimal.normalize()` 产生科学计数法）；严格区分 `NULL`（未配置 → `pricing_matched=False, estimated_cost=None`）与 `0`（免费算力 → `pricing_matched=True, estimated_cost=0.000000`）；
  - 逐模型三级回落（修复 C9.5 多模型掩蔽缺陷）：`core/llm_gateway.py::_resolve_model_pricing(pricing_map, model_name, global_pricing=None)` 逐模型按 `Tier 1 个人/实例单价 > Tier 2 model_pricing_configs 全局表 > Tier 3 config/models.yaml` 大小写不敏感查找；`LLMClient.set_global_pricing(pricing_map)` 加 `self._lock` 保护；`build_client_from_user_config` 支持可选 4 项 `*_price_per_m` 与 `global_pricing`（`model_flash` 与 `model_flagship` 同名时优先旗舰，否则复用快速）；`attach_llm_usage_hook` 与 `record_usage_fallback` 自动注入 `load_global_pricing_map(db_bind)`（表不存在静默返 `{}`），零入侵解读/问答/建档/发现业务代码；
  - 数据模型与迁移：`UserModelConfig` 新增 4 个可空 `Numeric(14, 6)` 单价列（`flash_{prompt,completion}_price_per_m`、`flagship_{prompt,completion}_price_per_m`）；新增 `ModelPricingConfig`（`model_pricing_configs` 表，`model_name_cf` 唯一索引）；`scripts/migrate_c9_10_model_pricing.py::migrate(engine=None)` 双兼容 SQLite + PG16 幂等执行并接入 `scripts/init_prod.py`（`c9_10_model_pricing`，不改 `backend/database.py::init_db()`）；
  - 个人配置路由（`backend/routers/model_config.py`）：`UserModelConfigSaveRequest`、`UserModelConfigTestRequest`、`UserModelConfigOut` 扩充 4 个可选单价字段，配 `mode='before'` 布尔拦截及成对非负校验（同留空或同填 `>= 0` 有限值，否则 `422`）；`backend/utils/user_llm.py::_load_client_for_user` 透传个人 4 项单价与全局表；
  - 管理员全局单价路由（`backend/routers/platform.py`，全部强制 `require_admin`、写 `AuditLog`）：`GET /api/platform/llm-usage/pricing`（融合 DB 与 YAML）、`PUT /api/platform/llm-usage/pricing`（`ModelPricingUpsertIn`，支持 `backfill_unpriced=True` **仅**回补 `func.lower(model_name) == model_name_cf AND pricing_matched IS FALSE AND estimated_cost IS NULL`，绝不篡改已定价历史；写 `llm_pricing_upsert` 审计）、`DELETE /api/platform/llm-usage/pricing/{model_name:path}`（支持含 `/` 模型名，写 `llm_pricing_delete` 审计）；`GET /api/platform/llm-usage/summary` 的 `by_model` 新增 `unit_prompt_price_per_m`、`unit_completion_price_per_m`、`price_source`（`custom` | `yaml_default` | `personal_or_mixed` | `unconfigured`）、`has_global_override` 并保留原 `unit_prompt_price` / `unit_completion_price` 向后兼容；
  - 前端：`frontend/src/api/index.ts` `platformApi.{getLlmPricing, upsertLlmPricing, deleteLlmPricing}`（删除 URL 按 `/` 分段 `encodeURIComponent`）；`ModelConfigForm.vue` 增补可选参考单价输入组（`元 / 百万 Tokens`，`0=免费`）；`UsageCostPanel.vue` 统一改为 `元 / 百万 Tokens` 展示与来源标签，新增「新增模型单价」、行内「配置单价 / 同步回补历史未定价记录 / 恢复默认」弹窗及全局参考价目录表。
- C9.11 政策问答体验重构、多附件沙盒与撤回重生成契约：
  - 分流重构与多级兜底：`classify_question` 新增 `greeting_guide` 与 `qualification_analysis`（替代原 `qualification_blocked` 0-Token 秒拒），检索空命中/纯附件动态落入 `general_policy_qa`；全局会话 `policy_id IS NULL` 以 `require_confirmed=False` 平滑解析画像不再阻断无确认画像提问；显式 `link_only` 政策维持 `409 policy_not_interpretable` 拦截；多级兜底含全库扩检（`< 3` 条扩检全库 `full_text`）、单政策跨库高分兜底并同步纳入 `allowed_policy_ids`、单政策无命中前 8 条总览兜底、无旧版对比优雅降级与「有附件必作答」；
  - 非破坏性逐条引文过滤（不改 `core/citation_gate.py`）：`_StreamDelimiterFilter.flush()` 确保无分隔符时刷出尾缓冲；`_parse_stream_output` 容忍未输出 `---CITATIONS_JSON---` 或尾部 JSON 残缺，保留自然语言正文；`_filter_qa_citations` 在整批 `validate_qa_citations` 失败且 `len(raw_citations) > 1` 时回退逐条校验 7–16 项，仅保留真实逐字引文、剔除编造/错位引文并写 `AuditLog(action='qa_citation_filtered')`，绝不将正文覆盖替换为拒答红框；
  - 滑动上下文窗口：`QaAskIn` / `QaAskStreamIn` 的 `history_turns` 改为 `Optional[int] = Field(default=None, ge=0)`（移除 `le=5` 硬上限，负数仍 `422`），新增 `attachment_ids: list[int]` 与 `replace_record_id: Optional[int]`；`_load_qa_history` 按 6000 字总预算从最新向早期自动截断（`replace_record_id` 排除当前及之后记录）；
  - 多附件沙盒、撤回删除与原地重生成：新增 `QaAttachment`（`qa_attachments` 表）与 `QaRecord.attachments_json` 列，由 `scripts/migrate_c9_11_qa_attachments.py` 完成 SQLite/PG16 双幂等迁移并接入 `scripts/init_prod.py`，`scripts/package_offline_bundle.py::_FORBIDDEN_PARTS` 补入 `'qa_attachments'`；新增端点 `POST /api/qa/attachments`（兼容 `files`/`file`，无件数与 5MB 人为门槛，流式落盘至 `PI_STORAGE_ROOT/qa_attachments/{tenant_id}/{uuid}_{safe_filename}`，强制校验 `.pdf`/`%PDF-`、`.docx`/`PK`、`.png`/`\x89PNG\r\n\x1a\n`、`.jpg`/`.jpeg`/`\xff\xd8\xff`、`.txt`/`.md` 非 NUL，解析经 `privacy_sanitizer` 脱敏与 18000 字总预算节选后包裹 `<qa_attachment_sandbox filename="...">` 注入）、`GET /api/qa/attachments`、`DELETE /api/qa/attachments/{attachment_id}`、`DELETE /api/qa/records/{record_id}`（写 `qa_record_delete` 审计）、`DELETE /api/qa/sessions`（按可选 `policy_id` 清空并写 `qa_session_clear` 审计）；所有删除在 `session.commit()` 成功后通过 `after_commit` 钩子连带物理清理主文件及伴生 `<storage_path>.ocr.txt`/`.ocr.json`；跨租户一律 `404`，禁传 `tenant_id` 返回 `422`；`replace_record_id` 原地更新记录并保留原 ID，流式断连停止不覆盖原记录；
  - 前端：`QaView.vue` 移除轮次下拉框、新增 `.att-tray` 多文件托盘与气泡附件芯片、顶栏「清空对话」、每条底部「原地重新生成」与「撤回/删除」（`ElPopconfirm`）、移除 `.assistant-bubble.is-refused` 刺眼红框改为柔和中性提示。
- C9.12 全站体验打磨、独立问答会话治理与 `v1.0.0` 收口契约：
  - 数据模型与无损迁移：新增 `QaSession`（`qa_sessions` 表及联合索引 `ix_qa_sessions_tenant_pin_upd`），`QaRecord` 与 `QaAttachment` 各增可空 `session_id` 外键列；`scripts/migrate_c9_12_qa_sessions.py`（SQLite/PG16 双兼容，接入 `scripts/init_prod.py` 第 13 项 `c9_12_qa_sessions`）幂等建表加列并按 `(tenant_id, policy_id)` 无损回填存量记录与附件；
  - 独立会话 CRUD 与双模兼容：新增 `GET /api/qa/sessions`（支持 `?q=` 模糊搜索，按置顶优先 + 最近活跃降序）、`POST /api/qa/sessions`（同政策可建多会话，`link_only` 返回 `409`）、`PATCH /api/qa/sessions/{session_id}`（空标题 `422 invalid_session_title`，置顶切换维护 `pinned_at`）、`DELETE /api/qa/sessions/{session_id}`（删会话+记录+附件，经 `after_commit` 钩子删主文件及 `.ocr.txt`/`.ocr.json` 并写 `AuditLog(action='qa_session_delete')`）；全量接口强验 `tenant_id`（跨租户 `404`、禁传 `tenant_id` `422`），`session_id` 与 `policy_id` 冲突返回 `422 session_policy_mismatch`；未传 `session_id` 时保留 `policy_id` 维度双模兼容（`_load_qa_history` 兼容 `session_id=None` 记录，`DELETE /api/qa/sessions?policy_id=...` 契约不变）；
  - C9.11 安全加固与中文画像翻译：`</qa_attachment_sandbox>` 闭合标签改用 `re.sub(r'</\s*qa_attachment_sandbox\s*>', ..., flags=re.IGNORECASE)`；`_resolve_qa_attachments` 拒绝新消息重复绑定 `record_id IS NOT NULL` 附件（`409 qa_attachment_already_bound`，`replace_record_id` 仅允许复用自身绑定附件）；`_format_profile_context` 从 `Region`/`Industry` 字典表翻译中文名称，严禁吐出 `210100`/`I65` 裸编码；
  - 前端体验与 `v1.0.0` 收口：新增零依赖 HTML 转义优先安全 Markdown 渲染器 `frontend/src/utils/markdown.ts` 与通用 `CopyActionBtn.vue`（预列 `components.d.ts`），清理 `clipboard.ts` 旧合同注释；`QaView.vue` 支持多会话置顶/重命名/搜索/删除、`route.query.policy_id` 自动进入、中文政策状态标签与安全 Markdown；打通 `PolicyDetailView.vue`（`pending_review` 直跳复核台、弱化 `review_code`、智能返回、「针对本政策提问」、复制本段/条款/文号）↔ `AdminReviewView.vue`（按 query 展开详情 + 「查看政策详情 →」）↔ `PoliciesView.vue`/`MatchTier.vue`（「提问」）↔ `EnterprisesView.vue`（确认画像后「前往政策匹配雷达 →」与旧文案清理）；`backend/version.py` 与 `frontend/package.json` 升至 `1.0.0`，`App.vue` 侧栏底部通过 `.sidebar-version` 低调展示 `appStore.appVersion`。
- C9.13 政策问答轻量 ReAct 工具代理与百万 Token 口径统一契约：
  - 轻量 ReAct 代理（`core/policy_react_agent.py`）：快速通道（`greeting_guide` / 纯历史整理改写 / `enable_react=False`）0 工具直答；可控规划循环最多 4 轮（`MAX_REACT_ROUNDS=4`）、每轮最多 3 工具（`MAX_TOOLS_PER_ROUND=3`）；DB 类工具在主线程复用 `Session` 顺序执行（严禁多线程共享 SQLAlchemy `Session`），仅 `web_search_gov` 设超时独立执行；`cancel_event` 在每轮规划与工具执行前后实时检查中断；默认 `enable_react=None` 仅对真实网关或 `supports_react_planning=True` 启用，普通 Mock LLM 平滑回落保持既有 163 项单测零回归；规划非法 JSON 或异常优雅降级回落基础检索绝不 500；规划 `flash` 与最终 `flagship` 均走 `usage_hook` 真实记账不双记；
  - 五个租户隔离确定性工具：`search_policy_clauses`（仅 `full_text` 排 `link_only`，同步汇入引用白名单）、`get_match_breakdown`（`Region`/`Industry` 中文名，零裸编码）、`get_self_check_status`（单一 `full_text` 政策三态统计与缺口）、`search_qa_attachments`（仅查本人绑定附件，`privacy_sanitizer` 脱敏 + 大小写不敏感 `</qa_attachment_sandbox>` 转义）、`web_search_gov`（外部/最新意图 + 单次上限 1 次 + `_resolve_search_provider()` 可用三重门禁，不满足/离线优雅返回 `ok=False` 与 `'当前环境未开启公网政策检索'`，禁伪造 `clause_id` 引文）；所有工具输出限 `<= 1200` 字、预览 `<= 240` 字，零内部 ID 与裸编码；完成后生成 2–3 条确定性上下文推荐追问（`<= 40` 字，零额外 LLM 调用）；
  - 数据持久化、SSE `step` 与前端轨迹：`QaRecord` 新增可空 JSON 列 `react_steps_json`、`suggested_questions_json`（`scripts/migrate_c9_13_react_qa.py` 双库幂等并接入 `scripts/init_prod.py` 第 14 项 `c9_13_react_qa`）；`QaAskIn`/`QaAskStreamIn` 新增可选 `enable_react`；`QaRecordOut` 新增 `react_steps: list[QaReactStepOut]` 与 `suggested_questions: list[str]`（兼容历史 `NULL` 返 `[]`）；`POST /api/qa/ask/stream` 实时推送 `event: step`（`frontend/src/api/sse.ts` 未改，`qaApi.askStream` 分派至 `handlers.onStep`）；新增 `ReActSteps.vue`（预列 `components.d.ts`，流式展开/完成自动折叠，仅展示中文标签与脱敏摘要）与 `QaView.vue` 最新回答底部「推荐追问」胶囊；
  - `config/models.yaml` 百万 Token 口径统一与默认模型切换：`core/llm_gateway.py` 新增 `_PRICING_META_KEYS = frozenset({'currency', 'unit'})`，`_parse_pricing_entry` 优先读取 `prompt_per_1m` / `completion_per_1m` 纯 `Decimal / Decimal('1000')` 精确换算并回退兼容 `prompt` / `completion`；`config/models.yaml` 的 `demo`/`prod` 统一为 `unit: per_1m_tokens` + `*_per_1m`，`prod.models` 切换为 `DeepSeek-V4.1-Flash-1214` 并保留 `DeepSeek-V4.1-Flash-1017` 定价项；`ModelConfigForm.vue` 预设与 placeholder 同步 `DeepSeek-V4.1-Flash-1214`。
- C9.14 政策解读分级发布与人工复核台可视化重构契约（无数据库迁移）：
  - 分级发布口径：`core/citation_gate.py::validate_citations` 保持 18 项核验规则、`fact_semantics_uncertain` 错误记录、`semantic_verified=False` 与 `validate_qa_citations` 完全不变，仅在 `has_hard_errors(errors)` 为 `True` 时创建/更新 `PolicyReviewTask`，返回 `publishable: not has_hard` 与 `review_status: 'needs_human_review' if has_hard else 'auto_checked'`；
  - 复核改写保留软提示与自动收口：`backend/services/review.py::decide_review` 保持 `approve` 硬错误 `409` 防绕过护栏不变，`revise` 在 `gate_result['publishable']` 为 `True` 时通过发布并保留软提示 `new_errors`（写入 `interp.errors` 与响应体，不再硬清 `[]`）；`backend/services/interpretation.py::generate_interpretation` 在新版本无硬错误自动发布（`is_pub=True`）时，同步将同租户（`tenant_id`）、同政策（`policy_id`）、`review_type='citation_validation_failed'` 的既有 `pending`/`needs_revision` 复核单收口为 `approved` 并向 `history` 只追加 `action='auto_resolved_by_regenerate'`（绝不删单）；
  - 前端温和提醒与复核台可视化重构：`PolicyDetailView.vue` 在 `status === 'published'` 且存在 `fact_semantics_uncertain`（或 `literal_found && !semantic_verified`）时展示非阻断温和提醒条；`AdminReviewView.vue` 彻底移除 `reviseJsonText` 原始 JSON 与英文错误码 tag，队列优先展示「关联政策」与 `YYYY-MM-DD HH:mm` 中文时间，弹窗宽 `980px`（`max-width: 94vw`），严格按 `INTERPRETATION_SECTIONS`（`一句话结论` / `谁可能受影响` / `关键条件与时间` / `下一步建议` / `原文出处`）提供五段可视化编辑、引文与原文并排对照、「一键对齐原文」、中文可搜索条款下拉、「保存修改并重检」、「AI 重新生成解读」与全中文审核历史，并保留 `查看政策详情 →` 与 `route.query.review_id` 源码锚点。
- C9.15 企业有效政策批量导出、建档修复与部署规范对齐契约（无数据库迁移，版本号保持 `1.0.0` 不递增）：
  - 后端服务（`backend/services/match_export.py`）：提供 `export_enterprise_matches(session, tenant_id, *, fmt='docx', profile_id=None, as_of=None, applicable_only=True, tiers=None, policy_ids=None, keyword=None, actor=None)` 与 `build_content_disposition(ent_name, as_of, fmt, *, applicable_only=True)`；复用 `matching.py`（未改冻结签名）与 `core/matching.py::window_reason`；`applicable_only=True` 执行二次硬校验（`status == 'active' and window_reason(policy, ref_date) is None`）；批量查 `Policy` / `PolicyCondition`（每篇最多 5 条 `quote`）/ `PolicyInterpretation`（严格限定 `status == 'published' and is_current == True`，严禁泄出待复核或驳回草稿）；零新增依赖生成 `.docx`（`python-docx`）与防公式注入 UTF-8-SIG CRLF `.csv`（19 列）；严禁透出 `policy_id` / `clause_id` / `review_code` / `model_env` / `model_name` / 裸区划与行业编码；仅输出 `^https?://` 安全链接；筛选为空抛 `409 no_exportable_policies`；同事务写 `AuditLog(action='matches_batch_export')`；
  - 后端路由与 Schema（`backend/schemas.py::MatchExportIn` + `backend/routers/matches.py`）：新增 `POST /api/matches/export`（强制登录 `401`、query/body 禁传 `tenant_id` 报 `422 tenant_id_not_allowed`、跨租户 `profile_id` 报 `404`、非 JSON 请求体报 `415 unsupported_media_type`、非法 `format`/`tiers`/`as_of` 报 `422`）；先 `session.commit()` 再 `StreamingResponse`（64 KB 分块）返回，设置 RFC 5987 `Content-Disposition`、`X-Export-Count` 与 `Cache-Control: no-store`；
  - 前端导出与建档修复：`frontend/src/api/download.ts::extractBlobErrorDetail` 补强对象型 `{ code, message }` `detail` 解析；`types.ts`/`index.ts` 新增 `MatchExportPayload` 与 `matchApi.exportBatch`；`EnterprisesView.vue` 修复两处 `@click="openSmartIntake()"`、`openSmartIntake(prefillName?: unknown)` 类型守卫与 `intakeUsedIntro` 三态来源透明度提示；`MatchesView.vue` 新增「批量导出有效政策」下拉与轻量自定义导出弹窗（独立 `el-checkbox`，不动 `components.d.ts`）；`HandoutView.vue` 新增 `no-print` 引导跳转 `/matches` 并完整保留 `test_c9_7a` 4 个锚点；
  - 部署与版本纪律对齐：`docker-compose.yml` 为 `redis` 启用 `appendonly` 与 `./data/redis-data:/data`（`.gitignore` 同步忽略 `data/redis-data/`）；`docker-compose*.yml` 与 `.env*.example` 历史残留 `0.1.0` 校准为 `1.0.0`；`deploy/install.sh` 增补 `mkdir -p data/pgdata data/redis-data data/storage`、沿用已有 `.env` `APP_PORT` 提示与 `/api/health` 版本核验；`AGENTS.md` §三固化平时开发不递增版本号纪律。
- C9.16 全站去人为限制与 Agent 自主搜索松绑契约（无数据库迁移，版本号保持 `1.0.0` 不递增）：
  - ReAct 代理松绑（`core/policy_react_agent.py`）：移除 `tool_web_search_gov` 中 `has_external_web_intent` 阻断门禁（保留函数导出兼容）；常量放宽为 `MAX_REACT_ROUNDS = 12`、`MAX_TOOLS_PER_ROUND = 5`、`WEB_SEARCH_MAX_CALLS_PER_QUESTION = 10`、`WEB_SEARCH_TIMEOUT_SECONDS = 15.0`、`limit=8` 与 `items[:8]`；`PolicyToolContext` 新增 `seen_web_queries: set[str]` 归一化去重提示防重复词打转；规划 `web_hint` 开放模型按需自主联网，严禁将网页摘要伪造为 `clause_id` 引文；
  - 官方/科研域名统一与 AI 发现松绑：`core/source_guard.py::ALLOWED_DOMAIN_SUFFIXES = ('.gov.cn', '.edu.cn', '.org.cn', '.ac.cn')`（保留商业黑名单与反 SSRF）；`backend/services/policy_discovery_agent.py::validate_strict_gov_url` 复用 `validate_source_url`，`_ensure_site_gov_query` 去强拼 `site:gov.cn`（保留空白整理与 `max_len` 截断），移除 `_HARD_MAX_CHANNELS`（6）与 `_HARD_MAX_CANDIDATES`（50）；`backend/schemas.py::DiscoveryAiSearchIn.max_candidates` 移除 `le=50`；`DiscoveryPanel.vue` 改用 `<el-input-number :min="1" :step="10" />` 并保留 10 个既有源码锚点；
  - 政策库手动导入放开 `.pdf`/`.md` 与去 10 MB：`backend/services/policy.py::ALLOWED_IMPORT_EXTS = ('.html', '.htm', '.txt', '.md', '.docx', '.pdf')`，`_MIME_BY_EXT` 补入 `'.md': 'text/markdown; charset=utf-8'`；服务层与 `backend/routers/policies.py` 双处移除 `MAX_IMPORT_BYTES` 413 拦截；复用 `core/policy_fetcher.py::_validate_file_magic` 拦截伪装 PDF/DOCX（`422 invalid_file_magic`），无文本层 PDF 报 `422 extracted_text_too_short` 并提示「纯图片扫描件或加密 PDF」；`PoliciesView.vue` 同步放开 `.pdf`/`.md`、移除 10 MB 校验并更新官方/科研域名提示；
  - 企业建档去字数/项数拦截并保留自定义标签：`backend/schemas.py` 移除 `SmartIntakeRequest.intro` 2000 字上限及 `EnterpriseCreateRequest`/`EnterpriseUpdateRequest`/`ProfileConfirmRequest` 列表 20/30 项上限；`backend/services/enterprise.py` 移除 `MAX_INTRO_CHARS` 422 拒收改以 `LLM_INTRO_BUDGET_CHARS = 12000` 软裁剪，`_ensure_str_list` 与 `backend/services/profile.py` 取消项数硬拦截（保留单项 `<= 64` 字符校验）；`backend/services/dictionary.py` 三类 `normalize_*` 先标准词/别名映射、再原样保留合理自定义非空业务词去重（过滤纯标点/控制字符/超 64 字项）；`EnterprisesView.vue` 移除 `maxlength="2000"` 并为 `policy_types` 下拉补上 `filterable allow-create default-first-option`。
- C9.17 高校科研团队双主体视角与科研政策通道接入契约（版本号保持 `1.0.0` 不递增）：
  - 数据模型与双库幂等迁移：`Enterprise.subject_type`（`String(32), default='enterprise', index=True`）、`EnterpriseProfile.research_meta`（`JSON(none_as_null=True), nullable=True`，严格 9 键公开白名单 `institution`/`leader_name`/`leader_title`/`research_fields`/`representative_projects`/`lab_platforms`/`partner_enterprises`/`secondary_regions`/`team_summary`）、`Policy.eligible_subjects`（`JSON(none_as_null=True), nullable=True`）；`scripts/migrate_c9_17_research_team.py` 实现 SQLite/PG16 双兼容幂等加列加索引并仅对 `eligible_subjects IS NULL` 存量政策确定性回填（绝不覆写已标注记录），接入 `scripts/init_prod.py` 第 15 项 `c9_17_research_team`；`backend/services/policy.py::import_manual_policy` 自动填充 `eligible_subjects`；
  - 隐私键加固与非抢占科研演示种子：`backend/services/enterprise.py` 扩展 `_SENSITIVE_KEY_EXACT`/`_SENSITIVE_KEY_SUBSTRINGS` 拦截 `phone`/`mobile`/`telephone`/`email`/`mail`/`birthday`/`birth_date`/`date_of_birth`/`home_address`/`address` 及中文个人隐私键（仅校验键名，不误伤 `research_fields` 值中的「商用密码」）；保持既有 `ensure_demo_enterprise()` 100% 不变，新增 `ensure_demo_research_team(session, tenant_id=None)` 仅在 `SEED_DEMO_DATA=1` 下由 `scripts/init_prod.py` 调用，幂等创建「北京交通大学工业互联网安全研究中心」（`subject_type='research_team'`、`is_active=False` 绝不抢占「北京双湃智安」激活态、零个人隐私字段）；`backend/services/profile.py::confirm_profile` 支持 `subject_type`/`research_meta` 并为科研团队缺省行业补 `M73`、不强求 `scale`；
  - 双轨确定性匹配与跨行业防误杀：`core/matching.py` 新增 `infer_eligible_subjects` / `is_subject_excluded`，`score_pair` 对 `subject_type=='enterprise'` 100% 保持原样；对 `subject_type=='research_team'` 排除纯 `['enterprise']` 政策（计入 `counts.subject_excluded` 并以 `snapshot_subject_excluded` 存入 `PolicyMatch.matched_conditions` 供快照摘要读取）、支持 `secondary_regions` 跨区匹配、`research_fields`+`keywords` 融合加权、科研方向命中跨行业政策时降档放行（「科研方向命中，跨行业参考」）防止工信/网安 `I65` 政策被误杀，并生成 `application_mode_hint`（`高校/科研团队可独立牵头` / `支持与 <协同企业> 产学研联合申报`）；`backend/services/matching.py` 保持 `_compute_all_for_profile` 3 元组向后兼容并增设 4 元组内部辅助函数；
  - 科研官方通道扩充：`config/discovery_channels.yaml` 在原有 18 条基础上追加 8 条 `*.gov.cn` 官方科研/基金/网信/教育栏目（共 26 条：NSFC、科技部、国家密码管理局、中央网信办、教育部、北京科委、北京教委、辽宁教育厅），`backend/services/policy_discovery.py::load_discovery_channels` 透传可选 `target_subjects` 列表；
  - 问答、ReAct 与批量导出自适应联动：`backend/services/qa.py::_format_profile_context(session, prof, ent=None)`、`core/policy_react_agent.py::tool_get_match_breakdown`、`backend/services/match_export.py::build_content_disposition(..., subject_type='enterprise')` 与 `_build_docx_bytes` 均支持科研团队中文画像、中文协同地区、申报方式提示与独立文件名前缀（`科研团队有效可申报政策汇总_`），全程零裸编码/内部 ID，企业主体输出 100% 保持原样；
  - 前端双主体体验：`frontend/src/api/types.ts`、`EnterprisesView.vue`、`ProfileCard.vue`、`App.vue` 新增「企业 / 高校科研团队」主体切换、筛选、9 键科研公开表单与隐私警示、`ProfileCard` 中文展示及顶栏主体徽章（智能建档仅向 `/api/enterprises/smart-intake` 提交 `{ name, intro }`，不动 `routers/enterprises.py` 与 `components.d.ts`）。
- C9.18 全站前端精修、问答动态追问与批量一页纸打印契约（无数据库迁移，版本号保持 `1.0.0` 不递增）：
  - 标题脏后缀清洗：`backend/services/policy.py::clean_policy_title(title)` 与 `frontend/src/utils/policyTitle.ts::cleanPolicyTitle(title)` 循环剥离尾部冗余栏目后缀（如 `_政策文件`、`_政策解读`、`政策解读_政策解读`、` - 政策文件`、`__通知公告`），新手动入库时兜底清洗，绝不篡改历史数据库行；全站 8 个展示页（`PoliciesView`、`MatchTier`、`WatchlistView`、`CalendarView`、`HandoutView`、`AdminReviewView`、`PolicyDetailView`、`QaView`）统一接入；
  - 政策问答零额外调用动态追问：`backend/services/qa.py` 保持 `_parse_stream_output(raw_text) -> tuple[str, Any]` 2 元组兼容不变，新增 `_parse_stream_output_with_suggestions(raw_text) -> tuple[str, Any, list[str]]` 与 `_sanitize_dynamic_suggestions(raw)`（去前导序号、长度 `4..45` 字、禁含内部词、去重、最多 3 条）；流式有/无证据与同步提示词统一引导在既有 `---CITATIONS_JSON---` 后输出 `{"citations": [...], "suggested_questions": [...]}`（兼容裸 `list`），动态追问优先采用、空/无效时回落 `generate_suggested_questions()`，流式正文零泄露；`QaView.vue` 按激活主体动态切换企业/科研团队开场 4 示例并卡片化展示「推荐追问」；
  - 批量一页纸接口与打印：`backend/schemas.py::HandoutEnterpriseSummaryOut` 增补可选 `subject_type` 与 `research_meta`（严格 9 键公开白名单 + `secondary_region_names`，零 PII），新增 `HandoutBatchIn`、`HandoutBatchSkippedItemOut`、`HandoutBatchResponseOut`；`core/handout.py` 新增 `build_batch_handouts(session, tenant_id, *, policy_ids=None, profile_id=None, as_of=None, applicable_only=True, tiers=None, keyword=None)`，复用 `_resolve_target_profile`、`_compute_all_for_profile`、`window_reason` 与 `build_handout` 单一真相源，仅已发布解读入 `items`，其余入 `skipped` 并附中性中文 `reason_label`（绝不编造）；`backend/routers/handouts.py` 新增 `POST /api/handout/batch`（强鉴权 `401`、query/body 禁传 `tenant_id` 报 `422`、非 JSON `415`、跨租户 `profile_id` 报 `404`）；`MatchesView.vue` 下拉新增「批量生成一页纸（合并打印 / 存 PDF）」跳转 `/handout?batch=1&...`，`HandoutView.vue` 支持 `?batch=1` 多页 `.batch-sheet`（`break-after: page`）合并 A4 打印与 `showSkipped` 轻量展开跳过清单；
  - 全局中文包与逐页精修：`frontend/components.d.ts` 预列 `ElConfigProvider`、`ElTooltip`；`App.vue` 包裹 `<el-config-provider :locale="zhCn">` 且菜单改「主体画像」；`OverviewView`、`EnterprisesView`、`AuditLogView`（两表 `ID 86`、`所属租户 145`、状态码 `170px`、中文操作类型 + tooltip、`formatAuditDetail`）、`SourcesPanel`（补 `.ac.cn` + 接入方式中文）、`DiscoveryPanel`（「科研/基金」徽章 + `subjectTab` 主体筛选）、`AdminReviewView`（终态 `approved` 展示「含语义提示（已通过）」/「已核验通过」）、`DictionaryPanel`（默认 `'department'`）全部完成精修并完整保留既有全部测试源码锚点。
- C9.19 多模态文件/官网智能建档、政策库仅外链原地补齐与官网版本巡检契约（零数据库迁移，版本号保持 `1.0.0` 不递增）：
  - 公网企业/高校主页安全抓取（`core/source_guard.py`）：保持 `validate_source_url` 100% 不变；新增 `validate_public_http_url(url)` 与 `safe_fetch_public_url(url, *, max_bytes=5*1024*1024, timeout=15.0, max_redirects=3, resolver=None, http_client_factory=None)`，放行普通公网企业官网与高校主页（不限 `.gov.cn`），强制拦截非 HTTP(S)、凭据、IP 字面量、本地/单标签内网名、DNS 命中私网/Fake-IP，逐跳重验防重定向绕过，对 401/403/429、滑块页与企查查/天眼查等已知登录墙域名返回 `status='login_wall'` 与清晰中文提示；
  - 双通道智能建档与科研团队 9 键抽取（`backend/services/enterprise.py` + `backend/routers/enterprises.py`）：`POST /api/enterprises` 保持严拒 multipart `415` 零回归；扩展 `POST /api/enterprises/smart-intake`（`_ALLOWED_SMART_INTAKE_KEYS = {'name', 'intro', 'source_url', 'subject_type'}`，支持公网链接抓取与名称自动推断）；新增 `POST /api/enterprises/smart-intake/upload`（注册在 `/{enterprise_id}` 之前，支持 `.pdf/.docx/.txt/.md/.png/.jpg/.jpeg` 魔数校验 + `TemporaryDirectory` 阅后即焚解析 + 手机/邮箱/身份证/银行卡/出生日期/住址全量脱敏，绝不落盘 `data/` 或写附件表）；`subject_type='research_team'` 时启用科研团队专用 Prompt + 确定性兜底抽取 9 键 `research_meta`（含省市中文名自动映射 `regions` 6 位编码）并强制过 `_validate_research_meta` 白名单；响应 `provenance` 标明 `input_source` 与 `file_discarded: true`，写 `AuditLog(action='enterprise_smart_intake')` 且零敏感明文；
  - 政策库仅外链原地补齐（`backend/services/policy.py` + `backend/routers/policies.py`）：仅 `admin` 可执行（非 admin `403`，禁传 `tenant_id` `422`）；新增 `backfill_link_only_policy_bytes` / `backfill_link_only_policy_from_url` / `backfill_link_only_batch` 与路由 `POST /api/policies/backfill-link-only-batch`（静态优先）、`POST /api/policies/{policy_id}/backfill-url`、`POST /api/policies/{policy_id}/backfill-file`（multipart 或 JSON `raw_text`）；保留原 `policy_id` 原地升级为 `full_text`，落盘 `manual/{YYYY}/{MM}/{policy_id}{ext}` 且 `PolicyFile(origin='manual_import', extracted_sha256=sha256)` 100% 通过 `citation_gate` 检查 11–15；已有 `full_text` 报 `409 already_full_text`，跨政策重复报 `409 duplicate_policy_file`，写 `AuditLog(action='policy_backfill_full_text')`；
  - 官网政策版本变更巡检与只增不改版本链（`backend/services/policy_update.py` + `backend/routers/policies.py` + `backend/services/notifications.py`）：`NOTIFICATION_CATEGORIES` 与 `NotificationOut` / `NotificationDrawer.vue` 增补 `'policy_change'`；新增 `check_policy_official_update` / `check_policies_official_updates_batch` 与路由 `POST /api/policies/check-updates-batch`（静态优先）、`POST /api/policies/{policy_id}/check-update`；哈希一致刷 `last_verified_at` 返 `unchanged`；哈希变化严格只增不改创建修订版 `Policy`（`revision_of`/`supersedes` 链接旧版、继承来源/地区/类型/行业、重算 `eligible_subjects`、旧版原为 `active` 时置 `superseded` 且原文完整保留）、复用 `compute_clause_diff(session, new_pid, compare_to=old.policy_id)` 生成差异摘要、向已关注旧版政策的租户活跃用户推送租户隔离 `policy_change` 站内通知（链接新版详情）、写 `AuditLog(action='policy_update_detected')`；二次重检返回 `already_recorded` 幂等不重复建版；抓取失败安全降级 `fetch_failed`。
- C9.20 全站收官抛光、深色主题适配、双主体雷达/检索闭环与定时官网更新巡检契约（零数据库迁移，版本号保持 `1.0.0` 不递增）：
  - 定时巡检串联官网更新检测（`backend/services/policy_discovery.py::run_scheduled_patrol`）：新增可选关键字参数 `include_update_check: bool = True` 与 `update_check_limit: Optional[int] = None`（默认读取环境变量 `DISCOVERY_SCHEDULE_UPDATE_CHECK_LIMIT`，缺省 `30`，`0` 跳过）；在 `run_channel_patrol` 提交并清理缓存后，于独立 `try ... except Exception` 内调用 `policy_update.check_policies_official_updates_batch(session, limit=eff_limit, actor={'sub': 'scheduler', 'role': 'admin'}, resolver=resolver, http_client_factory=http_client_factory)` 并 `session.commit()`（异常时 `rollback` 降级绝不中断主巡检）；返回体保持 `'skipped': False, 'run': res['run']` 完全兼容，新增 `'update_check'` 汇总字典；
  - 全站联合检索适配高校科研团队（`backend/services/search.py::search_all`）：保持 `category='enterprise'` 键名兼容不变；主体检索外联同租户 `EnterpriseProfile.research_meta` 公开白名单子集（仅 `institution`/`leader_name`/`research_fields`/`collab_enterprises`），支持直接检索带头人姓名、研究方向、依托机构与协同企业并严格按 `tenant_id` 与未归档隔离；`category_label` 更新为 `'主体画像'`，`snippet` 按 `subject_type` 适配为「高校科研团队 · 当前激活画像 / 未归档主体画像」，`empty_hint` 更新为 `'请输入关键词以检索政策库、关注台账、问答记录与主体画像'`；
  - 前端双主体闭环、5 处标题清洗、深色主题对比度与收官细节：`MatchesView.vue` 新增主体徽章、科研团队 `research_meta` 摘要、`subject_excluded` 过滤提示及 `asOf`/`includeClosed`/`selectedTier`/`keyword` 与 `route.query` 双向同步，`MatchTier.vue` 展示 `application_mode_hint` 徽章；`ClauseDiffDrawer`/`SearchView`/`DiscoveryPanel`/`DictionaryPanel`/`NotificationDrawer` 补齐 `cleanPolicyTitle`；`CalendarView`/`PolicyDetailView`/`ClauseDiffDrawer` 清除硬编码浅色白块改用 `main.css` 语义变量；`router/index.ts` 校准 `/enterprises`（`主体画像`）与 `/handout`（`一页纸速递`）并增 `router.afterEach` 动态 `document.title`；`App.vue`/`OverviewView`/`WatchlistView`/`EnterprisesView` 清理双主体残留文案；`UsersManageView` 两表 `ID` 扩至 `86`、`SelfCheckPanel` 格式化时间、`AuditLogView` 补齐 4 个中文操作类型、`PoliciesView` 管理员次级批量按钮收拢进「批量治理 ▾」下拉菜单。
- 解读读取：只读已发布版本；生成另走 POST。
- 一页纸：只读已发布解读；无则 `status=absent`。
- 问答：基于原文与补充材料友好作答，严禁编造引文透出与官方资格结论/承诺，`link_only` 政策显式拦截 `409`。

## 6. 冻结时机

| 阶段 | 冻结内容 | 状态 |
|---|---|---|
| C0 | auth/tenant/health/模型配置接口 | 已冻结 |
| C1 | 建表/种子、PI 导入、仅外链政策守卫 | 已冻结（`966adad`） |
| C2 | 企业画像、激活、双轨建档、双湃种子、迁移脚本 | 已冻结（`fbe0237` / `f971b4c`；2026-12-14 解除 20 户上限） |
| C4 | matching 签名、权重配置与定点序列化 | 已冻结（`491790a`） |
| C5 | citation_gate 签名与错误码 | 已冻结（`6ddd4ca`） |
| C6 | QA/自评接口 | 已冻结（`c923113`） |
| C7 | 关注台账、申报日历、变更追踪与条款 diff 接口 | 已冻结（`9500568`） |
| C3 | 政策库检索筛选、来源治理与手动保底导入接口 | 已冻结（`2cf63a6`） |
| C8 | handout 与双锁 `/api/config/ui` 接口 | 已冻结（`cdd35d9`） |
| C8.5a | 图形验证码/协议/密码策略、纯 ASGI 流量日志、五分类审计、品牌主题样式接口 | 已冻结（`2a822f5`） |
| C8.5b | 多类型通知中心、字典管理、用户分组绑定、全站联合搜索接口 | 已冻结（`1a9ae65`） |
| C9 | 生产编排覆写、动态 `CORS_ORIGINS`、环境预检/初始化/离线打包脚本与部署手册 | 已冻结（`303dbac`） |
| C9.5 | 侧栏固定、三套主题重构、全链路 Decimal Token 成本统计与环境变量透传收口 | 已冻结（`65c0402`） |
| C9.6a | 重点地区官方栏目巡检、单篇 URL 直抓、统一候选池入库与缓存清理契约 | 已冻结（`d678613`） |
| C9.6b | AI 政策发现 Agent、站内/搜索扩展口、轻量定时巡检与 C9.6a 底座热修 | 已冻结（`9dba3ce`） |
| C9.7a | 侧栏瘦身、一级菜单拆出、可插拔搜索/SearXNG、文件魔数校验、核心字典明细与一页纸优化 | 已冻结（`a25c3db`） |
| C9.7b | 按政策分会话流式多轮问答、停止生成、重新生成与 `chat_stream` 连接释放 | 已冻结（`9aa30e5`） |
| C9.8 | 五容器默认编排、`DISCOVERY_SEARCH_ENDPOINT` 默认直连 SearXNG 与离线 5 镜像打包 | 已冻结（`5104f31`） |
| C9.9 | 政策发现会话级临时结果、可逆不再推荐清单、全国 GB/T 2260 地区库与精准度优化 | 已冻结（`6acf7d9`） |
| C9.10 | 自定义模型参考单价（元 / 百万 Tokens）、逐模型三级回落与历史未定价安全回补 | 已冻结（已提交入库） |
| C9.11 | 政策问答体验重构、多附件沙盒、非破坏性逐条引文过滤与撤回重生成 | 已冻结（`b209207`） |
| C9.12 | 全站体验打磨、独立问答会话治理、C9.11 安全加固与 `v1.0.0` 收口 | 已冻结（`527999e`） |
| C9.13 | 政策问答轻量 ReAct 工具代理、SSE `step`/推荐追问与 `models.yaml` 百万 Token 口径统一 | 已冻结（`4e90d20`） |
| C9.14 | 政策解读分级发布、旧待审单只追加收口与人工复核台可视化重构 | 已冻结（`1317c5e`） |
| C9.15 | 企业有效政策批量导出（`.docx`/`.csv`）、建档修复、Redis AOF 挂载与版本纪律固化 | 已冻结（`f5d0f4c`） |
| C9.16 | 全站去人为限制（ReAct 自主联网、`.ac.cn`/去 6 栏 50 条、手动 `.pdf`/`.md` 去 10 MB、画像去字数/项数并保留自定义标签） | 已冻结（`d4d7b48`） |
| C9.17 | 高校科研团队双主体视角、双轨匹配与跨行业防误杀、8 条科研通道（共 26 条）及问答/ReAct/批量导出联动 | 已冻结（`e886dcb`） |
| C9.18 | 全站中文包与标题脏后缀清洗、逐页前端精修、零额外耗时问答动态追问与批量一页纸（`POST /api/handout/batch`） | 已冻结（`69d092e`） |
| C9.19 | 多模态文件（阅后即焚）/ 官网链接智能建档、政策库仅外链原地补齐正文与官网版本变更只增不改巡检 | 已冻结（`ac85ba6`） |
| C9.20 | 全站收官抛光、深色主题对比度修复、双主体雷达/检索闭环、5 处标题清洗与定时官网更新巡检串联 | 已冻结（2026-12-27） |
