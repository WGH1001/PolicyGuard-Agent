# INTERFACE · 策衡（PolicyGuard-Agent）

> 版本：v0.8（2026-12-15）
> 状态：**C0–C7（至 `9500568`）已提交/冻结；C3 政策库检索筛选、来源治理与手动保底导入已实现并实测全绿（`97 passed`，待审查侧复核与 commit）。**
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

## 1. 核心算法接口（C4–C7 已冻结；C3 待复核确认冻结）

```python
# core/matching.py
def region_prefix(region_code: str | None) -> str: ...
def window_reason(policy, as_of: date) -> str | None: ...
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

# backend/services/qa.py（C6 已实现）
def classify_question(question: str) -> str: ...
def list_qa_policies(session) -> list[dict]: ...
def ask_policy_qa(session, tenant_id: int, question: str, *, policy_id: str | None = None,
                  profile_id: int | None = None, actor: dict | None = None,
                  llm_client=None, embedding_client=None) -> dict: ...
def list_qa_records(session, tenant_id: int, *, policy_id=None, profile_id=None,
                    question_type=None, refused=None) -> dict: ...
def get_qa_record(session, tenant_id: int, record_id: int) -> dict: ...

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

# core/source_guard.py（C3 已实现）
def validate_source_url(url: str) -> str: ...
def check_host_dns(hostname: str, *, resolver=None) -> tuple[str, str | None]: ...
def probe_source_url(url: str, *, timeout: float = 8.0, max_redirects: int = 3,
                     resolver=None, http_client_factory=None) -> dict: ...
def split_text_into_clauses(extracted_text: str) -> list[dict]: ...

# backend/services/policy.py（C3 已实现）
def list_policies(session, *, page=1, page_size=20, keyword=None, region_code=None,
                  industry_code=None, policy_type=None, status=None, content_status=None,
                  source_id=None, sort='published_desc') -> dict: ...
def get_policy_facets(session) -> dict: ...
def get_policy_versions(session, policy_id: str) -> dict: ...
def import_manual_policy(session, *, raw_bytes: bytes, ext: str, title: str, source_id: str,
                         region_code: str, policy_type: str, industry_codes=None, **kwargs) -> dict: ...
def update_policy_status(session, policy_id: str, *, raw_fields: dict, actor=None) -> dict: ...

# backend/services/source.py（C3 已实现）
def list_sources(session, *, level=None, status=None, origin=None, keyword=None) -> dict: ...
def create_source(session, *, source_name: str, **kwargs) -> dict: ...
def update_source(session, source_id: str, *, fields: dict, actor=None) -> dict: ...
def check_source_connectivity(session, source_id: str, *, actor=None,
                              resolver=None, http_client_factory=None) -> dict: ...

# scripts/migrate_c3_sources.py（C3 已实现）
def migrate(database_url: str | None = None) -> dict[str, object]: ...

# core/handout.py（C8 规划）
def build_handout(session, tenant_id, policy_id, profile_id) -> dict: ...

# backend/auth.py（C5 新增）
def require_reviewer(user_payload: dict | None) -> dict: ...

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
def smart_intake(session, tenant_id: int, name: str, intro: str | None = None,
                 gateway=None, *, actor: dict | None = None) -> dict: ...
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
- 解读读取：只读已发布版本；生成另走 POST。
- 一页纸：只读已发布解读；无则 `status=absent`。
- 问答：无依据/资格类必须显式拒答，不返回猜测。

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
| C3 | 政策库检索筛选、来源治理与手动保底导入接口 | 待复核确认冻结 |
| C8 | handout 接口 | 规划 |
