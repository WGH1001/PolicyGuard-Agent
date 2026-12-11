# INTERFACE · 策衡（PolicyGuard-Agent）

> 版本：v0（2026-12-11）
> 状态：**C0/C4/C5 后冻结**；当前只是规划签名，未实现。
> 规则：签名冻结后严禁修改；如必须改，先经用户确认并回写本文件。

---

## 1. 核心算法接口（规划）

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

# services/enterprise.py
def lookup_enterprise(session, tenant_id, name: str, intro: str | None = None) -> dict: ...
```

## 2. 数据类（规划）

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

## 3. API 契约（规划）

- 所有租户接口从 token 取 `tenant_id`，不接受前端传租户。
- 跨租户一律 404，不泄露存在性。
- 错误结构：`{"detail": {"code": "...", "message": "..."}}`。
- 解读读取：只读已发布版本；生成另走 POST。
- 一页纸：只读已发布解读；无则 `status=absent`。
- 问答：无依据/资格类必须显式拒答，不返回猜测。

## 4. 冻结时机

| 阶段 | 冻结内容 |
|---|---|
| C0 | auth/tenant/health/模型配置接口 |
| C4 | matching 签名与权重配置 |
| C5 | citation_gate 签名与错误码 |
| C6 | QA/自评接口 |
| C8 | handout 接口 |
