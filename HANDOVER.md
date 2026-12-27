# HANDOVER · 策衡（PolicyGuard-Agent）

> 版本：v1.0.0（2026-12-27）
> 状态：**C0–C9.20（`v1.0.0`）已验收并随本轮提交；五容器健康运行。**
> 交接对象：Antigravity / 后续 AI / 接管工程师。
> 冷启动：先读本文件 §0 与 `AGENTS.md`，再读 `docs/architecture/00-架构方案.md`、`01-页面与路由清单.md`、`03-任务卡总览.md`。

---

## 0. 跨 Agent 交接快照（2026-12-15）

### 0.1 交接坐标

| 项 | 现状 |
|---|---|
| 仓库 | `E:\agent\PolicyGuard-Agent` |
| 分支 | `main` |
| 最新 commit | C9.20 已验收并随本轮提交（基线 `ac85ba6`，版本号保持 `v1.0.0` 不递增） |
| C1 状态 | **已提交 `966adad`**（13 个文件） |
| C2 状态 | **已提交 `fbe0237`** + **`f971b4c`** + **`976ee01`**（解除单租户 20 户上限）+ **`92dbb74`**（双湃默认 4 类偏好幂等种子） |
| C3 状态 | **已提交 `2cf63a6`**；`core/source_guard.py` + `backend/services/{policy,source}.py` + `backend/routers/{policies,sources}.py` + `SourcesPanel.vue` + `PoliciesView.vue` + `AdminSettingsView.vue` + `migrate_c3_sources.py` + `citation_gate.py` 单行兼容 |
| C4 状态 | **已提交 `491790a`** + **`976ee01`**（`summary` 全局政策库新鲜度校验） |
| C5 状态 | **已提交 `6ddd4ca`**；`core/text_normalize.py` + `core/citation_gate.py` + `backend/services/{interpretation,review}.py` + `backend/routers/{interpretations,reviews}.py` + `PolicyDetailView.vue` + `AdminReviewView.vue` + `CitationPanel.vue` + `migrate_c5_interpretation.py` |
| C6 状态 | **已提交 `c923113`**；`core/policy_retriever.py` + 共享 `validate_qa_citations` + `backend/services/{self_check,qa}.py` + `backend/routers/{self_checks,qa}.py` + `SelfCheckPanel.vue` + `QaView.vue` + `migrate_c6_qa.py` + 50 题评测集 |
| C7 状态 | **已提交 `9500568`**；`core/clause_diff.py` + `backend/services/{watchlist,calendar}.py` + `backend/routers/{watchlist,calendar}.py` + `ClauseDiffDrawer.vue` + `WatchlistView.vue` + `CalendarView.vue` + `MatchTier.vue`/`PolicyDetailView.vue` 快捷认领 + `migrate_c7_watchlist.py` |
| C8 状态 | **已提交 `cdd35d9`**；`core/handout.py`（ISO/IEC 18004 V1–V10 QR SVG）+ `backend/routers/handouts.py` + 双锁 `/api/config/ui` + `HandoutView.vue`/`OverviewView.vue`/`LoginView.vue` + `App.vue` 打印样式 + `selectedAvailableId` 修复 |
| C8.5a 状态 | **已提交 `2a822f5`**；`core/platform_security.py` + `backend/middleware/traffic_log.py`（纯 ASGI）+ `backend/routers/platform.py` + `branding.ts` + `BrandingThemePanel.vue` + `migrate_c8_5a_security_logs_branding.py` + 登录验证码/协议/密码策略/五分类日志/品牌主题 |
| C8.5b 状态 | **已提交 `1a9ae65`**；`backend/services/{notifications,dictionaries,search}.py` + `backend/routers/{notifications,dictionaries,search}.py` + `NotificationDrawer.vue`/`DictionaryPanel.vue`/`SearchView.vue` + `migrate_c8_5b_notify_dict_search.py` + 4 类业务钩子与用户分组强校验 |
| C9 状态 | **已提交 `303dbac`**；`docker-compose.prod.yml` + `deploy/{.env.prod.example,install.sh,ctl.sh,uninstall.sh}` + `scripts/{check_prod_env,init_prod,package_offline_bundle}.py` + `docs/ops/内网生产部署手册.md` + 动态 `CORS_ORIGINS` |
| C9.5 状态 | **已提交 `65c0402`**；`App.vue` 侧栏 `sticky` 固定 + 顶栏三色主题切换器 + `main.css`/`branding.ts` 三套主题重构 + `core/llm_gateway.py` Decimal 计价/`usage_hook` + `LlmUsageLog`/`llm_usage.py`/`UsageCostPanel.vue` + 3 链路零明文落库 + 隐私/主机环境变量透传收口 |
| C9.6a 状态 | **已提交 `d678613`**；`config/discovery_channels.yaml`（18 条全国/北京/辽宁/沈阳 `*.gov.cn` 官方栏目）+ `core/source_guard.py::safe_fetch_url`（per-hop 重定向校验）+ `core/policy_fetcher.py` + `backend/services/policy_discovery.py` + `PolicyDiscoveryRun`/`PolicyDiscoveryCandidate` + `/api/sources/discovery/*` & `/api/policies/{fetch-url,import-url}` + `DiscoveryPanel.vue`/`SourcesPanel.vue`/`PoliciesView.vue` + `migrate_c9_6_discovery.py` |
| C9.6b 状态 | **已提交 `9dba3ce`**；C9.6a 底座热修 + `policy_discovery_agent.py` + `lifespan` 非阻塞防重入定时巡检 + `DISCOVERY_*` 环境变量透传 |
| C9.7a 状态 | **已提交 `a25c3db`**；`App.vue` 移除 `.sidebar-footer` 并将 `/admin/{discovery,usage,audit}` 升格为一级菜单 + `AdminSettingsView.vue` 精简 4 Tab 及旧 `?tab=` 重定向 + `policy_discovery_agent.py` 可插拔搜索（`auto`/`searxng`/`bocha`/`zhipu`/`qianfan`）+ `deploy/searxng/settings.yml`（`--profile search`）+ `core/policy_fetcher.py` `.pdf`/`.docx` 魔数校验 + `GET /api/dictionaries/core/{kind}` + `DictionaryPanel.vue` 明细展开 + `HandoutView.vue` A4 紧凑去重 |
| C9.7b 状态 | **已提交 `9aa30e5`**；`core/llm_gateway.py::chat_stream` 补充 `finally` 关闭上游 `stream_iter` + `QaAskIn`/`QaAskStreamIn.history_turns`（`0..5`，流式默认 `3`）+ `backend/services/qa.py`（`_load_qa_history`、`_StreamDelimiterFilter`、`ask_policy_qa_stream`、三道 0-Token 拦截与引用闸门覆盖落库规范拒答、单次记账）+ `POST /api/qa/ask/stream`（线程队列桥接 + 断连检测不落库）+ `frontend/src/api/sse.ts` + `QaView.vue` 双栏按政策分会话流式重构（停止生成/重新生成） |
| C9.8 状态 | **已提交 `5104f31`**；`docker-compose.yml` 移除 `searxng` `profiles` 默认拉起五容器（`nginx`/`app`/`postgres`/`redis`/`searxng`），仅 `expose: ["8080"]`、增加内网 `healthcheck` 且 `app` 不依赖 `searxng`；`docker-compose*.yml`、`.env.example` 与 `deploy/.env.prod.example` 默认 `DISCOVERY_SEARCH_ENDPOINT=http://searxng:8080/search`、`DISCOVERY_SEARCH_PROVIDER=auto`；`package_offline_bundle.py` 增补第 5 镜像 `docker.io/searxng/searxng:latest` -> `searxng-latest.tar.gz`；同步 `install.sh`/`uninstall.sh`/部署手册/`test_c9_deploy.py` |
| C9.9 状态 | **已提交 `6acf7d9`**；`clear_ai_pending_candidates` 按 `triggered_by` 隔离与先提交后删盘 + `run_ai_policy_discovery(clear_previous_pending=True)` Step 1 后即时提交 + 不跨管理员跳过他人 AI `pending` + `POST /api/auth/logout` + `clear-ai`/`batch-ignore`/`batch-restore`/`restore` + `policy_discovery_unblock` 审计 + `30s/240s/10/50` 上限 + 工具 A 严控 `sc > 0` + 导航索引页拦截 + `searxng` 仅留 `bing` + `config/china_regions.json`（365 条）与 `migrate_c9_9_regions.py` + `DiscoveryPanel.vue` 重构（不再推荐清单/撤回/`ElPopconfirm`/动态全量地区/`:persistent="false"`） |
| C9.10 状态 | **已提交入库**；统一「元 / 百万 Tokens」展示与输入 + `format_decimal_plain` 无科学计数法 + 逐模型三级回落（个人 `>` 全局表 `model_pricing_configs` `>` `config/models.yaml`）+ `NULL`/`0` 严格区分 + `UserModelConfig` 4 可空单价列与成对校验 + `GET/PUT/DELETE /api/platform/llm-usage/pricing`（支持含 `/` 模型名与安全历史未定价回补）+ `ModelConfigForm.vue`/`UsageCostPanel.vue` 升级 + `migrate_c9_10_model_pricing.py` + `test_c9_5_usage_theme.py` 旧断言修正 |
| C9.11 状态 | **已提交 `b209207`**；重构政策问答分流（新增 `greeting_guide`/`general_policy_qa`，取消资格 0-Token 秒拒转为 `qualification_analysis`）+ 全局问答 `require_confirmed=False` 平滑降级 + 多级兜底检索（全库扩检/跨政策兜底/单政策前 8 条总览/无旧版降级/有附件必作答）+ 非破坏性逐条引文过滤（`qa_citation_filtered` 审计，严禁吞字变红框，不改 `core/citation_gate.py`）+ 取消 `history_turns` 5 轮硬上限改为 6000 字滑动预算 + 多附件沙盒 `qa_attachments`（魔数校验/脱敏/18000 字预算节选/`<qa_attachment_sandbox>`/提交后同步删盘及伴生 `.ocr.txt`/`.ocr.json`）+ `DELETE /api/qa/{attachments,records,sessions}` + `replace_record_id` 原地重生成 + `QaView.vue` `.att-tray` 托盘/清空对话/撤回删除/视觉去红框 + `migrate_c9_11_qa_attachments.py` + `package_offline_bundle` 排除 `qa_attachments` |
| C9.12 状态 | **已提交 `527999e`**（`v1.0.0`，2026-12-21）；新增 `QaSession` 独立会话治理（`GET/POST /api/qa/sessions`、`PATCH/DELETE /api/qa/sessions/{session_id}`，同政策多会话/置顶/重命名/搜索/删除联动删盘与 `qa_session_delete` 审计，保持 `policy_id` 双模兼容）+ `migrate_c9_12_qa_sessions.py` 存量无损回填与双库幂等迁移 + C9.11 两条加固（大小写不敏感 `</qa_attachment_sandbox>` 转义、`409 qa_attachment_already_bound` 防劫持）+ `Region`/`Industry` 中文画像翻译（零裸编码）+ 零依赖安全 Markdown（`markdown.ts`）+ 通用 `CopyActionBtn.vue` 与 `clipboard.ts` 清理 + 全站跨页动线打通（`PolicyDetailView` ↔ `AdminReviewView` ↔ `QaView` ↔ `PoliciesView`/`MatchTier`/`EnterprisesView`）+ 统一升版 `v1.0.0` 与侧栏低调版本显示（`.sidebar-version`） |
| C9.13 状态 | **已提交 `4e90d20`**（2026-12-21）；新增 `core/policy_react_agent.py`（快速通道 + 最多 4 轮 / 每轮最多 3 个工具 + 5 个租户隔离确定性工具 `search_policy_clauses`/`get_match_breakdown`/`get_self_check_status`/`search_qa_attachments`/`web_search_gov` + 单线程复用 Session 防锁死 + `cancel_event` 实时中断 + Mock LLM 零回归兼容 + 2–3 条确定性推荐追问）+ `QaRecord` 新增 `react_steps_json`/`suggested_questions_json` 与 `scripts/migrate_c9_13_react_qa.py`（接入 `init_prod.py` 第 14 项）+ SSE `event: step` 实时推送 + `ReActSteps.vue`（流式自动展开/完成自动折叠中文轨迹）与 `QaView.vue` 推荐追问胶囊 + `config/models.yaml` 与 `core/llm_gateway.py` 统一「元 / 百万 Tokens（`*_per_1m` + `unit: per_1m_tokens`）」双键纯 `Decimal` 兼容，默认模型切至 `DeepSeek-V4.1-Flash-1214`（保留 `1017` 定价项）并同步 `ModelConfigForm.vue` |
| C9.14 状态 | **已提交 `1317c5e`**（`v1.0.0`，2026-12-22，无数据库迁移）；`core/citation_gate.py::validate_citations` 分级发布（仅硬错误阻断与入人工复核队列，纯 `fact_semantics_uncertain` 软提示直接 `published`/`auto_checked` 且保留 `errors` 与 `semantic_verified=False`，不动 18 项规则与 `validate_qa_citations`）+ `backend/services/review.py::decide_review` 的 `revise` 通过发布保留软提示 `new_errors`（不强清 `[]`，保持 `approve` 硬错误 `409` 护栏）+ `backend/services/interpretation.py::generate_interpretation` 新版无硬错误自动发布时只追加历史收口同租户同政策旧 `pending`/`needs_revision` 复核单（`action='auto_resolved_by_regenerate'`，绝不删单）+ `PolicyDetailView.vue` 已发布解读软提示温和提醒条 + `AdminReviewView.vue` 彻底可视化重构（零原始 JSON、零英文错误码、中文时间、五段可视化卡片严格对齐 `INTERPRETATION_SECTIONS`、引文与原文并排对照、一键对齐原文、中文条款搜索下拉、AI 重新生成解读、中文审核历史，保留 `查看政策详情 →` 与 `route.query.review_id` 锚点） |
| C9.15 状态 | **已提交 `f5d0f4c`**（`v1.0.0`，2026-12-22，无数据库迁移）；修复 `EnterprisesView.vue` 两处裸 `@click="openSmartIntake"` 导致的 `[object PointerEvent]` 问题并增加草稿三态数据来源提示；新增 `backend/services/match_export.py` 与 `POST /api/matches/export`（复用 `matching.py` 与 `core/matching.py::window_reason`，二次硬校验 `status=='active' & window_reason is None`，零新增依赖生成 `.docx` 汇总报告与 UTF-8-SIG 防公式注入 `.csv`，仅引用 `published & is_current=True` 解读、RFC 5987 中文文件名、先 `commit` 写 `matches_batch_export` 审计再流式输出）；`download.ts` 补强对象型 `{ code, message }` 解析，`MatchesView.vue` 新增「批量导出有效政策」下拉与轻量自定义导出弹窗，`HandoutView.vue` 增加 `no-print` 引导（保留全部 4 个旧锚点）；`docker-compose.yml` 为 `redis` 启用 `--appendonly yes` 与 `./data/redis-data:/data` 并在 `.gitignore` 补录 `data/redis-data/`；校准 `docker-compose*.yml`/`.env*.example` 残留 `0.1.0` → `1.0.0`；`deploy/install.sh` 增加 `mkdir -p data/{pgdata,redis-data,storage}`、保留已有 `APP_PORT` 提示与 `/api/health` 版本核验；`AGENTS.md` §三固化平时迭代不递增版本号纪律 |
| C9.16 状态 | **已提交 `d4d7b48`**（2026-12-22，无数据库迁移，保持 `v1.0.0` 不升版）；`core/policy_react_agent.py` 移除 `_EXTERNAL_WEB_INTENT_RE` 联网硬门禁（保留导出兼容），放宽为 `MAX_REACT_ROUNDS=12` / `MAX_TOOLS_PER_ROUND=5` / `WEB_SEARCH_MAX_CALLS_PER_QUESTION=10` / `WEB_SEARCH_TIMEOUT_SECONDS=15.0` / `limit=8` 与 `items[:8]` 并新增 `seen_web_queries` 同词去重护栏；`core/source_guard.py` 扩展 `ALLOWED_DOMAIN_SUFFIXES` 至 `('.gov.cn', '.edu.cn', '.org.cn', '.ac.cn')`（商业黑名单与反 SSRF 不动）；`policy_discovery_agent.py` 统一复用 `validate_source_url`、取消强拼 `site:gov.cn`、移除 6 栏目 / 50 候选硬上限；`services/policy.py` 与 `routers/policies.py` 双处放开 `.pdf`/`.md`、移除 10 MB 硬拦、接入 `_validate_file_magic` 拦截伪装 PDF/DOCX 并对无文本层 PDF 给出扫描件中文提示；`schemas.py` / `enterprise.py` / `profile.py` 移除 2000 字 intro 拒收（改 LLM 入口 `LLM_INTRO_BUDGET_CHARS=12000` 软裁剪）与 20/30 项列表硬拦截，`dictionary.py` 三类 `normalize_*` 保留合理自定义业务词（`<= 64` 去重）；前端同步更新 `DiscoveryPanel.vue`（`<el-input-number :min="1">`，保留 10 个既有锚点）、`PoliciesView.vue`、`EnterprisesView.vue`（去 2000 字限制并给 `policy_types` 补 `allow-create`）；校准 7 份既有测试（含 `test_c9_deploy.py` `.209` IP 正则收紧与 `test_c9_6a_discovery.py` L531–543）并新增 `test_c9_16_unshackle_and_agent_search.py` |
| C9.17 状态 | **已提交 `e886dcb`**（2026-12-22，保持 `v1.0.0` 不升版）；新增高校科研团队双主体视角（`Enterprise.subject_type` / `EnterpriseProfile.research_meta` 严格 9 键公开白名单 / `Policy.eligible_subjects`），个人隐私键名拦截加固（不误伤「商用密码」等列表值）；新增 `scripts/migrate_c9_17_research_team.py`（SQLite/PG16 双库幂等 + 仅回填 `eligible_subjects IS NULL` 绝不覆写已标注记录，接入 `scripts/init_prod.py` 第 15 项 `c9_17_research_team`）与非抢占式幂等演示科研团队种子 `ensure_demo_research_team()`（`北京交通大学工业互联网安全研究中心`，`is_active=False`，不动「北京双湃智安」激活态）；`core/matching.py` 与 `backend/services/matching.py` 双轨匹配（纯企业政策对科研团队剔除计入 `subject_excluded` 并落入快照、支持 `secondary_regions` 跨区匹配、`research_fields`+`keywords` 融合、科研方向命中跨行业 `I65` 防误杀降档放行、标注 `application_mode_hint` 独立牵头/产学研联合申报，企业主体路径 100% 保持原样）；`config/discovery_channels.yaml` 新增 8 条科研/基金/网信/教育 `*.gov.cn` 官方栏目（18 → 26 条，`load_discovery_channels` 透传 `target_subjects`）；`qa.py` / `policy_react_agent.py` / `match_export.py` 适配科研团队中文上下文与 `.docx`/`.csv` 报告（零裸码）；前端 `EnterprisesView.vue` / `ProfileCard.vue` / `App.vue` 落地双主体切换、9 键表单与隐私警示；新增 `tests/test_c9_17_research_team.py`（7 passed，既有 182 项 0 改动全绿） |
| C9.18 状态 | **已提交 `69d092e`**（2026-12-24，无数据库迁移，保持 `v1.0.0` 不升版）；`App.vue` 接入 Element Plus 中文语言包 `<el-config-provider :locale="zhCn">`（`components.d.ts` 预列 `ElConfigProvider`、`ElTooltip`）并将菜单升级为「主体画像」；全站动态适配「企业 / 科研团队」称呼（`OverviewView`、`EnterprisesView`、`WatchlistView`、`HandoutView` + `HandoutEnterpriseSummaryOut` / `core/handout.py::_enterprise_summary` 输出公开学术摘要零 PII）；新增前后端标题脏后缀清洗 `frontend/src/utils/policyTitle.ts::cleanPolicyTitle` 与 `backend/services/policy.py::clean_policy_title`（新入库兜底，不篡改历史行），全站 8 个展示页统一接入；逐页精修 `OverviewView`（去 `Decimal`/`0-Token` 过时文案）、`EnterprisesView`（`主体画像`/`新建主体`/更新时间 `176`/科研团队行展示）、`AuditLogView`（两表 `ID 86`/`所属租户 145`/状态码 `170px`/中文操作类型+tooltip/`formatAuditDetail`）、`SourcesPanel`（补 `.ac.cn` + 接入方式中文）、`DiscoveryPanel`（「科研/基金」徽章 + 主体筛选）、`AdminReviewView`（终态 `approved` 显示「含语义提示（已通过）」/「已核验通过」并保留非终态锚点）、`DictionaryPanel`（默认 `'department'`）；`qa.py` 复用 `---CITATIONS_JSON---` 尾块输出动态 `suggested_questions`（保持 `_parse_stream_output` 2 元组兼容、新增 `_parse_stream_output_with_suggestions` 与 `_sanitize_dynamic_suggestions`，空/无效平滑回落确定性模板，零额外 LLM 耗时），`QaView.vue` 落地双主体开场 4 示例与推荐追问卡片；新增 `core/handout.py::build_batch_handouts` 与 `POST /api/handout/batch`（仅汇总已发布解读，未解读明确入 `skipped` 绝不编造），`MatchesView.vue` 下拉增「批量生成一页纸（合并打印 / 存 PDF）」，`HandoutView.vue` 落地 `?batch=1` 多页 `.batch-sheet` A4 连续分页打印；新增 `tests/test_c9_18_ux_batch_handout_and_suggestions.py`（4 passed，既有 189 项 0 改动全绿） |
| C9.19 状态 | **已提交 `ac85ba6`**（2026-12-26，零数据库迁移，保持 `v1.0.0` 不升版）；`core/source_guard.py` 新增公网企业/高校主页安全校验与抓取 `validate_public_http_url` / `safe_fetch_public_url`（不限 `.gov.cn`、逐跳防 SSRF/Fake-IP、识别企查查/天眼查等登录墙与 401/403/滑块页返清晰中文提示，保持 `validate_source_url` 100% 不变）；`backend/services/enterprise.py` 与 `routers/enterprises.py` 扩展 `POST /api/enterprises/smart-intake`（支持 `subject_type` / `source_url` / 名称自动推断）并新增 `POST /api/enterprises/smart-intake/upload`（`.pdf/.docx/.txt/.md/.png/.jpg/.jpeg` 魔数校验 + `TemporaryDirectory` 阅后即焚解析 + 手机/邮箱/身份证/银行卡/出生日期/住址全量脱敏 + 高校科研团队 9 键 `research_meta` 抽取与省市编码映射，保持 `POST /api/enterprises` 拒绝 multipart 415 零回归）；`backend/services/policy.py` 与 `routers/policies.py` 新增管理员仅外链原地补齐 `backfill_link_only_policy_bytes` / `backfill_link_only_policy_from_url` / `backfill_link_only_batch` 及路由 `POST /api/policies/{backfill-link-only-batch,{policy_id}/backfill-url,{policy_id}/backfill-file}`（保留原 `policy_id`、落盘 `origin='manual_import'` 100% 过 `citation_gate` 检查 11–15、防重 409、已有正文 409）；新增 `backend/services/policy_update.py` 与路由 `POST /api/policies/{check-updates-batch,{policy_id}/check-update}`（哈希一致刷 `last_verified_at`、哈希变化严格只增不改新建修订版 `Policy` 链 `revision_of`/`supersedes`、旧版标 `superseded` 原文完好、`compute_clause_diff` 产差异摘要、向关注台账所属租户活跃用户发送 `category='policy_change'` 隔离通知、二次重检幂等不重复建版、抓取失败安全降级）；`notifications.py` / `schemas.py` / `NotificationDrawer.vue` / `stores/notifications.ts` 补齐 `policy_change` 分类；前端重构 `EnterprisesView.vue`（3 通道建档 + 阅后即焚提示 + 科研团队 9 键核对表单）、`PoliciesView.vue`（一键抓正文/上传补齐/批量补抓/批量与单篇更新检测）、`PolicyDetailView.vue`（检测官网更新 + 差异提醒条一键对比或跳新版）；新增 `tests/test_c9_19_multimodal_intake_backfill_and_updates.py`（5 passed，既有 193 项 0 改动全绿） |
| C9.20 状态 | **已验收并随本轮提交（2026-12-27，零数据库迁移，保持 `v1.0.0` 不升版）**；匹配雷达双主体完整呈现与路由保活（`MatchesView.vue` 增主体徽章、科研团队 `research_meta` 依托机构/研究方向/协同企业摘要、`subject_excluded` 过滤提示、`asOf`/`includeClosed`/`selectedTier`/`keyword` 与 `route.query` 双向同步及中性文案，`MatchTier.vue` 展示 `application_mode_hint` 独立牵头/产学研联合申报徽章）；补齐剩余 5 处标题脏后缀清洗 `cleanPolicyTitle`（`ClauseDiffDrawer`/`SearchView`/`DiscoveryPanel`/`DictionaryPanel`/`NotificationDrawer`）；修复深蓝深色主题对比度白块（`CalendarView`/`PolicyDetailView`/`ClauseDiffDrawer` 全面改用 `main.css` 语义变量）；路由标签页同步 `router.afterEach` `document.title` 与双主体残留文案清理（`router/index.ts`/`App.vue`/`OverviewView`/`WatchlistView`/`CalendarView`/`PolicyDetailView`/`SearchView`/`EnterprisesView`）；全站检索 `backend/services/search.py` 联查 `EnterpriseProfile.research_meta` 公开字段（`institution`/`leader_name`/`research_fields`/`collab_enterprises`）并按主体适配 `category_label` 与 `snippet`（`category='enterprise'` 契约兼容、严格跨租户隔离）；窄列/时间/审计/顶栏精修（`UsersManageView` 两表 ID 列宽扩至 `86`、`SelfCheckPanel` 格式化时间、`AuditLogView` 补齐 4 个中文操作类型、`PoliciesView` 管理员次级批量按钮收拢进「批量治理 ▾」下拉）；`backend/services/policy_discovery.py::run_scheduled_patrol` 接入官网更新检测（`include_update_check`/`update_check_limit`/`DISCOVERY_SCHEDULE_UPDATE_CHECK_LIMIT`，透传 `resolver`/`http_client_factory`，异常降级不中断主巡检）；新增 `tests/test_c9_20_polish_and_scheduled_updates.py`（3 passed，既有 198 项 0 改动全绿） |
| 本地环境清理 | 已从 `.env.example` 生成本地 `.env`（`.gitignore` 忽略，`PRIVATE_API_KEY` 已配置）；已清理旧合同残留 `.workbuddy/` 与 `.idea/` |
| C4–C9.20 卡 | `C4`（`491790a`）；`C5`（`6ddd4ca`）；`C6`（`c923113`）；`C7`（`9500568`）；`C3`（`2cf63a6`）；`C8`（`cdd35d9`）；`C8.5a`（`2a822f5`）；`C8.5b`（`1a9ae65`）；`C9`（`303dbac`）；`C9.5`（`65c0402`）；`C9.6a`（`d678613`）；`C9.6b`（`9dba3ce`）；`C9.7a`（`a25c3db`）；`C9.7b`（`9aa30e5`）；`C9.8`（`5104f31`）；`C9.9`（`6acf7d9`）；`C9.10`（`6852868`）；`C9.11`（`b209207`）；`C9.12`（`527999e`）；`C9.13`（`4e90d20`）；`C9.14`（`1317c5e`）；`C9.15`（`f5d0f4c`）；`C9.16`（`d4d7b48`）；`C9.17`（`e886dcb`）；`C9.18`（`69d092e`）；`C9.19`（`ac85ba6`）；`C9.20`（已验收并随本轮提交） |
| PRD 文档 | `docs/prd/企业政策资质预审助手_产品需求文档_V2.0.docx` 与 `docs/prd/智能体开发_通用版_要点.md` 均已随 `27c82e9` 入库 |
| 下一 AI 首条纪律 | **C9.20 已全量验收并随本轮提交；后续任何改动仍须先报备文件清单，平时迭代严禁递增版本号，未经用户确认不得 commit/amend。** |

### 0.2 实测快照（2026-12-27）

| 项 | 精确结果 |
|---|---|
| Python 测试 | 容器化全量 `pytest tests/ -q`（带 `-e ENABLE_DEMO_QUICK_LOGIN=0`，只读挂载全量源码、语料包、部署模板及 `HANDOVER.md`/`INTERFACE.md`）→ **201 passed in 316.55s (0:05:16)**（0 failed / 0 skipped / 0 warnings，既有 198 项 0 改动全绿 + C9.20 新增 3 项全绿） |
| 前端构建 | `cd frontend; npm run build`（`vue-tsc --noEmit && vite build`）→ **绿**，本地 `built in 9.57s`、容器镜像构建 `built in 9.61s`（`index-Dglc8Y7S.js` `410.74 kB` / `index-XKlw2oPr.css` `103.71 kB`） |
| 五容器 | `policyguard-app`（`policyguard-agent:1.0.0` 已重建）healthy、`policyguard-nginx`（已重启刷新上游）healthy、`policyguard-postgres` healthy、`policyguard-redis`（`--appendonly yes` + `./data/redis-data:/data`）healthy、`policyguard-searxng`（`docker.io/searxng/searxng:latest`，仅内网 `8080/tcp`）healthy |
| Nginx 入口 | `0.0.0.0:8084->80/tcp`、`[::]:8084->80/tcp`（`http://127.0.0.1:8084/` 200 命中 `index-Dglc8Y7S.js` / `index-XKlw2oPr.css`，`/api/health` 200 `"version":"1.0.0"`，`/api/health/ready` 200） |
| PostgreSQL 16 | `127.0.0.1:15434->5432/tcp`；已跑 `migrate_c2_enterprise` 至 `migrate_c9_17_research_team`（首跑新增 3 列 + 索引并回填 188 篇存量政策 `eligible_subjects`，二跑全 `false` / `0` 幂等）及 `init_prod.py --skip-import` 双跑幂等（26 条官方栏目、`policy_sources=62`、`enterprises=3`） |
| 本地裸跑后端 | 约定端口 `8020`；当前未启动。需要时：`uvicorn backend.main:app --host 127.0.0.1 --port 8020` |
| 健康检查 | `http://127.0.0.1:8084/api/health/ready` → `{"status":"ready","checks":{"database":"ok","redis":"ok"},"version":"1.0.0"}` |
| 容器数据 | 全局政策库：**188 政策**（基线 `pi_export_20261211` 167 篇未动，含 36 `link_only`；增量 `beijing_2027_batch` **21/21 篇** / 21 文件 / 1,424 条款 / 57 `policy_industries` / 6 `application_windows`，`sha_bad=0`/`slice_bad=0`/`cl_sha_bad=0`）；演示主体：`北京双湃智安`（`subject_type=enterprise` / `110000` / `I65` / `confirmed` / `is_active=true` / `strong=9`/`possible=10`/`closed_excluded=9`/`subject_excluded=0`）与 `北京交通大学工业互联网安全研究中心`（`subject_type=research_team` / `110000` / `M73` / `confirmed` / `is_active=false` / `strong=4`/`possible=6`/`low=61`/`subject_excluded=36`） |
| C5 实测 | 已提交 `6ddd4ca`；两批实库检查 11：`beijing_2027_batch` **21/21**（HTML+PDF）、`pi_export_20261211` `.txt` **119/119** / `.docx` **108/108** / `.html` **12/12** 逐字一致；`POL-BJ27-001/010`、`POL-BJ27-020/021` 校验全绿；读路径 `22.7ms`/`41.8ms`；内网 `DeepSeek-V4.1-Flash-1017` 实弹生成 0 硬错误 |
| C6 实测 | 已提交 `c923113`；6 篇含条件政策扩展名均为 `.html`（0 `.pdf`）；`8084` 实测 31 条条件 / 152 条可追问 / 0-Token 拒答；50 题评测 **50/50** |
| C7 实测 | 已提交 `9500568`；`migrate_c7_watchlist.py` PG16/SQLite 双跑幂等；`8084` 实库冒烟全通；离线双版本 `clause_diff` 全绿 |
| C3 实测 | 已提交 `2cf63a6`；`migrate_c3_sources.py` PG16/SQLite 双跑幂等；`8084` 实库 188/362/36 冒烟全通并已还原 |
| C8 实测 | 已提交 `cdd35d9`；独立 QR 解码器往返校验 V1/V6/V7/V8/V9/V10 全绿；`/api/config/ui` 双锁测试全绿；`8084` 实库核验通过 |
| C8.5a 实测 | 已提交 `2a822f5`；`migrate_c8_5a_security_logs_branding.py` PG16 双跑幂等；`nginx -> app` 实库冒烟全通 |
| C8.5b 实测 | 已提交 `1a9ae65`；`migrate_c8_5b_notify_dict_search.py` PG16 双跑幂等；`nginx -> app` 实库冒烟全通 |
| C9 实测 | `docker compose -f docker-compose.yml -f docker-compose.prod.yml config --quiet` 通过；`policyguard-agent:0.1.0` 已构建，四容器 healthy；`bash -n` 通过；PG16 `scripts/init_prod.py --skip-import` 双跑幂等；`package_offline_bundle.py --skip-images --dry-run`（428 项白名单）通过；`tests/test_c9_deploy.py` **6 passed** |
| C9.5 实测 | 已提交 `65c0402`；容器化 `pytest tests/ -q` **125 passed**（0 warnings）；`vue-tsc --noEmit && vite build` 绿；PG16 `migrate_c9_5_llm_usage.py` 双跑与 `init_prod.py --skip-import` 幂等 |
| C9.6a 实测 | 已提交 `d678613`；`pytest tests/ -q` **130 passed**（0 warnings）；PG16 `migrate_c9_6_discovery.py`（18 条栏目来源、`policy_sources=54`）与 `init_prod.py --skip-import` 二次幂等 |
| C9.6b 实测 | 已提交 `9dba3ce`；`pytest tests/ -q` **135 passed**（0 warnings）；`test_c9_deploy.py` **7 passed**；`8084` 四容器 healthy |
| C9.7a 实测 | 已提交 `a25c3db`；`pytest tests/ -q` **139 passed**；前端构建绿 |
| C9.7b 实测 | 已提交 `9aa30e5`；标准容器化 `pytest tests/ -q` **144 passed in 159.85s**（0 warnings）；挂载 `frontend/src:ro` 定向 `test_c9_7b_qa_stream.py + test_qa.py` **9 passed in 10.30s**；`8084` 健康检查 `200`、Nginx `proxy_buffering off` 与未登录 `401` 校验通过 |
| C9.8 实测 | 已提交 `5104f31`；`pytest tests/ -q` **144 passed in 167.47s**（0 warnings）；开发与生产 Compose 校验、`bash -n`、5 镜像 `dry-run`（432 项）与五容器 `healthy` 均通过 |
| C9.9 实测 | 已提交 `6acf7d9`；容器化全量 `pytest tests/ -q` **149 passed in 171.13s**（0 warnings）；挂载 `frontend/src:ro` + `components.d.ts:ro` 跑 `test_c9_9_discovery_experience.py` **5 passed in 7.14s**；PG16 `migrate_c9_9_regions.py` 双跑与 `init_prod.py --skip-import` 双跑幂等 |
| C9.10 实测 | 容器化全量 `pytest tests/ -q`（`-e ENABLE_DEMO_QUICK_LOGIN=0`）**155 passed in 176.64s (0:02:56)**（0 warnings）；挂载 `frontend/src:ro` + `components.d.ts:ro` 跑 `test_c9_5_usage_theme.py tests/test_c9_10_model_pricing.py` **10 passed in 12.01s**；`vue-tsc --noEmit && vite build` 绿（`built in 7.21s`）；PG16 `migrate_c9_10_model_pricing.py` 双跑（首跑补齐 4 列，二跑空数组幂等）与 `init_prod.py --skip-import` 双跑幂等；`package_offline_bundle.py --skip-images --dry-run`（435 项）含 `scripts/migrate_c9_10_model_pricing.py`；重建 `app` 并重启 `nginx` 后五容器全部 `healthy`，`8084` 返回 `200 ready`、新包 `index-BETkAc5a.js` 与未登录 `/api/platform/llm-usage/pricing` 返回 `401` |
| C9.11 实测 | 已提交 `b209207`；容器化全量 `pytest tests/ -q`（`-e ENABLE_DEMO_QUICK_LOGIN=0`，挂载 `frontend/src:ro` + `components.d.ts:ro`）**160 passed in 234.40s (0:03:54)**（0 failed / 0 skipped / 0 warnings）；`cd frontend; npm run build` 绿；PG16/SQLite `migrate_c9_11_qa_attachments.py` 与 `init_prod.py --skip-import` 双跑幂等 |
| C9.12 实测 | 已提交 `527999e`；容器化全量 `pytest tests/ -q` **163 passed in 251.36s (0:04:11)**（0 warnings）；PG16/SQLite `migrate_c9_12_qa_sessions.py` 与 `init_prod.py --skip-import` 双跑幂等；`8084` `v1.0.0` 全通 |
| C9.13 实测 | 已提交 `4e90d20`；容器化全量 `pytest tests/ -q` **168 passed in 256.98s (0:04:16)**（0 warnings）；PG16/SQLite `migrate_c9_13_react_qa.py` 与 `init_prod.py --skip-import` 双跑幂等；`8084` 全通 |
| C9.14 实测 | 已提交 `1317c5e`；容器化全量 `pytest tests/ -q` **172 passed in 247.85s**（0 warnings）；前端构建绿；五容器 healthy |
| C9.15 实测 | 已提交 `f5d0f4c`；容器化全量 `pytest tests/ -q` **177 passed in 269.20s**（0 warnings）；实库「北京双湃智安」批量导出 `.docx`/`.csv` `19` 篇全通；五容器 healthy |
| C9.16 实测 | 已提交 `d4d7b48`；容器化全量 `pytest tests/ -q` **182 passed in 279.85s (0:04:39)**（0 warnings）；前端构建绿；五容器 healthy |
| C9.17 实测 | 已提交 `e886dcb`；容器化全量 `pytest tests/ -q` **189 passed in 279.50s (0:04:39)**（0 warnings）；PG16 `migrate_c9_17_research_team.py` 与 `init_prod.py --skip-import` 双跑幂等；北交大科研团队实库冒烟全通；五容器 healthy |
| C9.18 实测 | 已提交 `69d092e`；容器化全量 `pytest tests/ -q`（`-e ENABLE_DEMO_QUICK_LOGIN=0`，全量只读挂载）**193 passed in 326.77s (0:05:26)**（0 failed / 0 skipped / 0 warnings）；前端构建绿；五容器 healthy |
| C9.19 实测 | 已提交 `ac85ba6`；容器化全量 `pytest tests/ -q`（`-e ENABLE_DEMO_QUICK_LOGIN=0`，全量只读挂载）**198 passed in 318.81s (0:05:18)**（0 failed / 0 skipped / 0 warnings，既有 193 项 0 改动全绿 + `test_c9_19_multimodal_intake_backfill_and_updates.py` 5 passed）；前端构建绿；五容器 healthy |
| C9.20 实测 | 容器化全量 `pytest tests/ -q`（`-e ENABLE_DEMO_QUICK_LOGIN=0`，全量只读挂载）**201 passed in 316.55s (0:05:16)**（0 failed / 0 skipped / 0 warnings，既有 198 项 0 改动全绿 + `test_c9_20_polish_and_scheduled_updates.py` 3 passed）；`cd frontend; npm run build` 绿（本地 `9.57s` / 容器 `9.61s`，`index-Dglc8Y7S.js` `410.74 kB` / `index-XKlw2oPr.css` `103.71 kB`）；重建 `app` 并重启 `nginx` 后五容器全部 `healthy`，`8084/` 200 命中新包、`/api/health` 返回 `200 {"version":"1.0.0"}`、`/api/health/ready` 返回 `200 ready` |
| 8081 | **禁用**（本机 VMware NAT 全局禁用） |

**容器化 pytest 标准复现命令（宿主机无需安装 `.venv`）：**

```powershell
docker compose run --rm --no-deps `
  -e POLICYGUARD_ADMIN_PASSWORD=AdminPass123! `
  -e POLICYGUARD_REVIEWER_PASSWORD=ReviewPass123! `
  -e POLICYGUARD_READER_PASSWORD=ReaderPass123! `
  -e REDIS_URL= `
  -v "E:\agent\PolicyGuard-Agent\tests:/app/tests:ro" `
  -v "E:\agent\PolicyGuard-Agent\pytest.ini:/app/pytest.ini:ro" `
  app python -m pytest tests/ -q
```

> 说明：`docker-compose.yml` 默认注入 `POLICYGUARD_*_PASSWORD=policyguard-dev-password` 会覆盖 `tests/conftest.py` 的 `setdefault`，因此运行容器化测试时必须显式传入测试密码并清空 `REDIS_URL`。

> 2026-12-14 实测时 Docker 曾重启，四容器均已重新拉起并恢复 healthy；若接手时看到 `starting`，等待 30–60 秒再查。

### 0.3 本地资产与只读参考仓

**不入 git 的本地资产：**

- `E:\agent\PolicyGuard-Agent\data\migration\pi_export_20261211`（76 MB；`.gitignore` 已忽略 `data/migration/`；`VERIFY.json.ok=true`）
- `E:\agent\PolicyGuard-Agent\data\migration\beijing_2027_batch`（D1 增量包，21/21 篇已满额落盘并导入 PG16，含 `offline_raw/` 补齐的 3 篇；已忽略）
- `E:\agent\PolicyGuard-Agent\data\pgdata`（PG16 运行数据，已忽略）
- `E:\agent\PolicyGuard-Agent\frontend\node_modules`、`frontend\dist`（已忽略）
- `.env`（已由 `.env.example` 生成并被 `.gitignore` 忽略，已配置 `PRIVATE_API_KEY`）

**4 个只读参考仓（不在本仓内，不复制进 git）：**

1. `E:\agent\Contract-Review-Agent`——主基座 v2.0.39；合同业务原实现只在这里保留。
2. `E:\agent\BidGuard-Agent`——`privacy_sanitizer`、`STRICT_INNER_MODEL_ONLY`、`reasoning_effort=low`、`hybrid_retriever` 参考。
3. `E:\agent\WebOperon-Agent`——C8.5 通用平台规范参考（W22/W23：验证码、协议、账密复杂度、ASGI 日志、主题、通知、字典、全站搜索）。
4. `E:\agent\PI-agent-handover-reference`——旧 PI 包接管体检副本（只读，含 baseline 与体检记录）。

**额外只读数据源：**

- `E:\agent\05_PI企业政策资质预审助手-王禹翔-未完成\PI-agent交付包\PI-agent`——旧 PI 原始交付包（只读，不搬 `DEMO_TENANT`/旧路由/旧网关）。

### 0.4 已拍板但未落地的红线

> 以下是 2026-12-11 评审已拍板、但 C2 及以后才落地的约束。C0/C1 已完成的项不重复；违反任一条即返工。

#### A. 产品与结论

1. 只做预检与自评：**不做资格认定、不承诺申报通过、不替代官方审核**；所有面向用户的解读/自评/问答必须带固定免责声明。
2. 不做“全自动申报”：只输出匹配、解读、材料清点、台账与日历提醒。
3. 12/31 前不做：OCR/企业资料上传/Agent 动态追问（v1.1）；全系统 RLS（v1 只做应用层 `tenant_id`）；SSE 流式问答（v1 非流式）；公网模型/静默 fallback；大规模政策爬虫。

#### B. 模型与数据

4. 模型只能走公司 inner：`config/models.yaml` + `MODEL_ENV`/`PRIVATE_API_KEY`/`INNER_MODEL_*`；禁止硬编码 `GLM-5.2-Inner`；`STRICT_INNER_MODEL_ONLY=true` 拒绝公网/非白名单；`reasoning_effort=low`；无配置明确报错，不假装生成。
5. 客户数据不出内网；出口统一走 `privacy_sanitizer`；本地 `.env` 已配置 `PRIVATE_API_KEY`（C5 已实弹回归内网 `DeepSeek-V4.1-Flash-1017` 生成 0 硬错误；C6 问答可按需实弹回归）。
6. 不采集敏感材料：财务报表、研发辅助账、员工明细、社保、审计报告、知产证书原件、申报材料原件；画像只存地区、行业、政策类型、关键词、规模、已有资质（C2 卡写死）。
7. 政策库/条款/来源台账全局共享，仅 `admin` 维护与复核；企业画像、匹配、自评、台账、问答、复核记录严格按 `tenant_id` 隔离；跨租户一律 404；禁止 `DEMO_TENANT`、禁止 `tenant_id=None` 作为业务默认。
8. 36 篇仅外链政策统一「正文待补充（仅外链）」；`content_status=link_only`、`raw_text=NULL`、`auto_interpretation_enabled=false`；不生成自动解读、不进引用闸门、不补抓；不伪造正文。
9. 采集精力转向 20–30 条真实北京/国家 2027 或常年受理政策；已截止政策明确标注，不改假日期。
10. 来源白名单与版本纪律：只接登记官方渠道；原文/附件按 SHA 存储；版本只增不改；现行/修订/废止/被替代四态；不静默覆盖旧版。

#### C. 匹配与引用（C4/C5）

11. 凡能算的绝不进大模型：地区/行业/有效期过滤、三档打分、日期差、金额/比例、条款坐标、引用校验、去重 100% 确定性 Python。
12. 匹配分数必须用 `Decimal`，权重固定（地区 national .20 / province .25 / city-district .30；行业 .30 / .10；类型 .20 / .08；关键词 .05 × 最多 3 个；时效 .05 / .03；缺行业标签或类型 ×0.8；strong ≥.70 / possible ≥.40 / low）；改权重必须评测并回写 `AGENTS.md`。
13. 引用三联：`clause_id` + `char_start/char_end` + `quote`；`quote` 逐字等于源切片，`clause.text` 等于源切片，源文件 SHA256 未变；任一项失败不得发布，自动进人工复核。
14. 五段式解读固定五段；读取路径只读已发布版本，不在请求中重算 18,739 条条款；生成另走 POST；旧包 30 秒读路径事故不得重演。
15. 数字/日期/文号事实必须能在引文或精确元数据中找到；非逐字解释句携带事实时转人工复核（`fact_semantics_uncertain`）；无原文依据必须拒答。
16. 36 篇仅外链政策不得进入 C4 匹配之外的自动解读/引用/问答链路；`policy_guard.assert_auto_interpretable` 是统一入口。

#### D. 页面与平台（C2–C8.5）

17. **C2 企业画像边界（2026-12-14 修订）**：**已解除单租户 20 个未归档企业数量硬上限**（保留 `limit: None` 兼容返回与归档计数）；同一 tenant 同时只有 1 个激活画像；只允许轻量字段，禁止敏感材料/文件上传/OCR/动态追问；双轨智能建档（无 Key 确定性字典兜底 + 有 Key inner 结构化抽取）；双湃种子幂等且受 `SEED_DEMO_DATA=0` 约束；跨租户一律 404。
18. **C8.5 通用平台规范对齐**：排在核心业务闭环之后、C9 之前；按公司《智能体开发（通用版）.pdf》补齐图形验证码、用户/隐私协议、账密复杂度、ASGI 流量日志、Logo/标题/背景主题样式管理、多类型通知中心、功能/用户分组字典、全站搜索筛选排序；参考 WebOperon W22/W23 成熟实现；不回归核心闭环。
19. C6 自评只汇总“否/不确定”项，不给出资格结论；C6 问答必须引用条款、列缺项、资格类问题拒答。
20. C7 台账五态流转，日历 T-30/7/3/1 提醒；审计只追加，不覆盖历史。
21. C8 一页纸 A4、水印、原文二维码；无已发布解读时显示 `status=absent`，不临时生成。
22. C9 通用内网虚拟机生产部署（离线打包、生产安全覆写、四容器、inner、数据不出内网）见 `docs/ops/内网生产部署手册.md`；C10 全量回归/验收/PPT/演示视频。

#### E. 交付纪律

23. 一卡一验、全绿入库；匹配/引用必须带真实条款测试向量；禁止只跑合成单测宣布完成。
24. 一卡一 commit，任何 commit 必须经用户最终确认；严禁自行 `commit`/`amend`；提交信息中文一句话，不带 AI 署名；commit 前 `git status -s` 必须匹配卡面白名单。
25. 文档同步：每卡完成立即回写 `HANDOVER.md`、`INTERFACE.md`、`docs/cards/`。
26. 端口纪律：Nginx `8084`、PG16 `15434`、本地裸跑 `8020`；**8081 禁用**；不要回退到 8083（被 `gemini-web2api-go.exe` 占用）。

### 0.5 建议接手顺序

1. 审查复核 **C9**（通用内网生产打包、一键部署初始化与运维手册）。
2. 人工在 `/admin/review` 复核发布 `POL-BJ27-001`（或预生成 20–30 条北京政策解读），使 `/handout` 实库可直接演示已发布 A4 速递，随后进入 **C10（验收/PPT/演示视频）**。

---

## 1. 当前事实

| 项 | 状态 |
|---|---|
| 主基座 | `Contract-Review-Agent` v2.0.39 已复制；C0 已删合同路由/页面，合同实现仅保留在独立仓库 `E:/agent/Contract-Review-Agent` |
| 基座原始文档 | 独立仓库 `E:/agent/Contract-Review-Agent`（不在本仓复制） |
| 新工程契约 | 根 `AGENTS.md`；`INTERFACE.md`（v1.1）；本文件 |
| 架构方案 | `docs/architecture/00-架构方案.md`（C0 已按此落地，已补官方来源采集与代理合规边界） |
| 页面/路由 | `docs/architecture/01-页面与路由清单.md`（C0 已按此落地） |
| 算法蓝本 | `docs/architecture/02-核心算法移植蓝本.md` |
| 任务卡 | `docs/architecture/03-任务卡总览.md`（C0–C8.5 已全数提交；下一阶段为 C9） |
| 数据包 | `data/migration/pi_export_20261211/`（76 MB，`VERIFY.json` 全绿） |
| 旧包 | 原包只读；体检副本 `E:/agent/PI-agent-handover-reference` |
| 旧容器 | `pi_handover_20261125` 已 down；其他项目容器未动 |
| 新容器 | `policyguard-app/postgres/redis/nginx` 已启动，四容器 healthy |
| C0 实测 | `pytest` 15 passed；`vue-tsc --noEmit && vite build` 绿；`/api/health/ready` database=ok、redis=ok；commit `52daf1a` |
| C1 实测 | SQLite/PG 均导入 167 政策 / 341 文件 / 19,375 条款 / 177 条件；36 篇 link_only；二次导入计数不变；`pytest` 25 passed；commit `966adad` |
| C2 实测 | 企业画像/单激活/双湃种子/双轨建档，`pytest` 40 passed（commit `fbe0237` + `f971b4c`；2026-12-14 解除 20 户上限） |
| C4 实测 | 12 组匹配向量全绿；`pytest` 56 passed；`vue-tsc --noEmit && vite build` 绿；实库 167 篇纯计算 `0.8–1.1ms`、热查询 `25ms`；commit `491790a` |

## 2. 数据包（详见 docs/migration/数据导出说明.md）

```text
167 篇政策（131 有正文 / 36 仅外链，标「正文待补充」）
341 个政策文件（SHA 全核对）
19,375 条条款（坐标 0 失败）
177 条金标准条件（quote SHA 0 失败）
15 条来源（14 台账 + 1 语料来源）
6 地区 / 8 行业（演示范围）
32 条政策行业映射 / 7 条申报窗口
```

## 3. 下一步

1. 复核提交 **C9.9**（政策发现会话级临时结果、可逆不再推荐清单、全国 GB/T 2260 地区库与精准度优化）。
2. 人工在 `/admin/review` 复核发布 `POL-BJ27-001`（或预生成 20–30 条北京政策解读），推进 C10（验收材料与演示视频）；另可按需评估清理 `tests/test_c9_5_usage_theme.py:409` 中 C9.7a 迁移遗留的 `UsageCostPanel` 旧断言及在 `deploy/searxng/settings.yml` 显式禁用偶发超时的 `duckduckgo`。

## 4. 当前风险

- `docs/prd/企业政策资质预审助手_产品需求文档_V2.0.docx` 与 `docs/prd/智能体开发_通用版_要点.md` 均已随 `27c82e9` 入库。
- 旧包容器已停止；原包与体检副本均为只读参考。
- **检查 11 历史 PDF 附件提示**：`pi_export_20261211` 含 17 份历史 `.pdf` 附件（原由 `pypdf` 抽取），当前容器仅安装 `pymupdf`，检查 11 严格 fail-closed 判 `source_changed`（未放宽）；**6 篇含 `policy_conditions` 的政策经核查均为 `.html`（0 份 `.pdf`）**，`beijing_2027_batch` 21/21 与 `pi_export` `.txt`/`.docx`/`.html` 均 100% 逐字通过。
- **当前实库暂无 `revision_of`/`supersedes` 关联**：188 篇政策中 `revision_of`/`supersedes` 均为空，`version_comparison` 提问会诚实拒答 `no_comparable_version`（离线测试已覆盖有关联版本比对路径）。
- **当前字典与语料差异提醒（C4 实测发现）**：`backend/services/dictionary.py` 的 `ALLOWED_POLICY_TYPES` 列为 `'研发创新'`，而 PG16 实际导入语料使用 `'研发支持'`（5 篇）与 `'政策指引'`（1 篇）；后续演示口径对齐时可按需补充别名或扩字典。
- **C0–C8 核心业务闭环已全部完成并经复核确认提交（前端已复建 `vue-tsc --noEmit && vite build`，C8 单元测试 + C0 基座 19 项 & 全量 101 项实测通过）。**
- 旧基座 407 项合同测试已随合同业务迁出；新基座基线为 `tests/test_c0_base.py` 15 项 + C1 10 项。
- 原计划 `8083` 被 `gemini-web2api-go.exe` 占用，C0 收尾已改用 `8084`；8084 已核验 `127.0.0.1 / 0.0.0.0 / [::]` 均无占用。
- 36 篇仅外链政策无正文；统一标「正文待补充（仅外链）」，不进自动解读/引用/问答，不补抓。
- 数据包 76 MB 不入 git；重新生成用 `scripts/export_pi_data.py`。
- C0–C8.5 已全部复核提交，全站占位页已全部清零；C9 通用内网生产打包与部署已实现待复核，随后进入 C10 验收交付。
- 官方采集与代理合规边界（C3 约束）：已登记政务渠道（`*.gov.cn` 等）定向采集 + 手动导入/离线包保底合规；严禁爬取查策网等第三方商业聚合平台或全量公众号；`pytest` 100% 离线化（HTML fixture）；采集器 HTTP 客户端默认 `trust_env=False`，遇 `198.18.0.0/15` TUN Fake-IP 拦截须在日志明确提示检查 `fake-ip-filter`。

## 5. 运行入口（C0 已实测）

Nginx `http://127.0.0.1:8084`；PG16 `127.0.0.1:15434`；本地裸跑后端 `8020`（当前未启动）；app/redis 仅容器网络。8081 禁用。
原计划 `8083` 被 `gemini-web2api-go.exe` 占用，已改用 `8084`；8084 已核验无监听，健康检查通过。
