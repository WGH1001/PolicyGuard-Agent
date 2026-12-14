# INTERFACE · 策衡（PolicyGuard-Agent）

> 版本：v0.1（2026-12-14）
> 状态：**C0 已冻结；C1 已落地并提交（见 `git log -1`）；C2 按 `docs/cards/C2-企业画像双湃预置与智能建档卡.md` 执行；C4/C5 仍为规划签名。**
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

## 1. 核心算法接口（C4/C5 规划）

```python
# core/matching.py
def score_pair(profile, policy, industries, as_of, include_closed=False) -> dict | None: ...
def query_matches(session, tenant_id, profile_id=None, as_of=None,
                  include_closed=False) -> dict: ...

# core/citation_gate.py
def validate_citations(session, tenant_id, payload) -> dict: ...

# core/handout.py
def build_handout(session, tenant_id, policy_id, profile_id) -> dict: ...

# services/interpretation.py
def get_interpretation(session, tenant_id, policy_id, profile_id) -> dict: ...
async def generate_interpretation(session, tenant_id, policy_id, profile_id,
                                  gateway) -> dict: ...
```

## 2. C2 企业画像接口（按 C2 卡实现）

```python
# services/enterprise.py
def lookup_enterprise(session, tenant_id, name: str, intro: str | None = None) -> dict: ...
def smart_intake(session, tenant_id, name: str, intro: str | None = None,
                 gateway=None) -> dict: ...
def list_enterprises(session, tenant_id) -> list[dict]: ...
def get_enterprise(session, tenant_id, enterprise_id: int) -> dict | None: ...
def create_enterprise(session, tenant_id, payload: dict, actor: dict) -> dict: ...
def update_enterprise(session, tenant_id, enterprise_id: int,
                      payload: dict, actor: dict) -> dict: ...
def activate_enterprise(session, tenant_id, enterprise_id: int, actor: dict) -> dict: ...
def archive_enterprise(session, tenant_id, enterprise_id: int, actor: dict) -> dict: ...
def get_active_profile(session, tenant_id) -> dict | None: ...
def confirm_profile(session, tenant_id, enterprise_id: int,
                    payload: dict, actor: dict) -> dict: ...
def ensure_demo_enterprise(session, tenant_id) -> dict: ...
```

约定：

- `lookup_enterprise()` 只做确定性字典兜底，不调用模型；`smart_intake()` 是有 Key 时的双轨入口。
- 所有函数首参 `tenant_id` 必须来自 token；服务层不接受前端传入的 `tenant_id`。
- 跨租户查询返回 `None` 或抛 404；不得返回空列表冒充成功。
- 同一 tenant 未归档企业 ≤20；同一 tenant 同时最多 1 个 `is_active=true`；第 21 个/第二个激活返回 409。
- 画像字段只允许地区、行业、规模、政策类型、关键词、已有资质；敏感字段/文件上传一律 422。
- `ensure_demo_enterprise()` 受 `SEED_DEMO_DATA=0` 约束；为 0 时直接返回 `{"skipped": true}`，不写库。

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
- C2 错误码：`enterprise_limit_reached`（409）、`enterprise_not_found`（404）、`enterprise_already_active`（409）、`sensitive_field_rejected`（422）、`profile_not_confirmed`（409）。
- 解读读取：只读已发布版本；生成另走 POST。
- 一页纸：只读已发布解读；无则 `status=absent`。
- 问答：无依据/资格类必须显式拒答，不返回猜测。

## 6. 冻结时机

| 阶段 | 冻结内容 | 状态 |
|---|---|---|
| C0 | auth/tenant/health/模型配置接口 | 已冻结 |
| C1 | 建表/种子、PI 导入、仅外链政策守卫 | 已落地（待 commit） |
| C2 | 企业画像、激活、双轨建档、双湃种子 | 按 C2 卡实现后冻结 |
| C4 | matching 签名与权重配置 | 规划 |
| C5 | citation_gate 签名与错误码 | 规划 |
| C6 | QA/自评接口 | 规划 |
| C8 | handout 接口 | 规划 |
