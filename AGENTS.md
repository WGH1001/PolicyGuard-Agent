# AGENTS · 策衡（PolicyGuard-Agent）工程红线与协作纪律

> 任何 AI（Claude Code / Gemini / Codex / Cursor 等）参与本项目前**必读**。
> 本文档只放“违反必返工”的硬规矩；完整背景见 `HANDOVER.md`、`docs/architecture/00-架构方案.md`、`docs/architecture/01-页面与路由清单.md`。

## 冷启动口令

新会话开场标准句：

> 「先读取 AGENTS.md 和 HANDOVER.md，再读 docs/architecture/00-架构方案.md 与 01-页面与路由清单.md，汇报理解后等我派活。」

## 项目一句话

**策衡**：企业政策资质预审智能体。企业轻量画像 → 三级硬过滤 → 三档相关性匹配 → 五段式解读 + 条款三联引用 → 适用条件自评 → 关注台账/申报日历 → 一页纸速递。只做预检与自评，不做资格认定，不承诺申报结果。

## 基座来源（借壳移植）

| 来源 | 用途 | 边界 |
|---|---|---|
| `Contract-Review-Agent` v2.0.39 | **主基座**：FastAPI + PG16 + Redis + Nginx 四容器、bcrypt + token_version 鉴权、worker/SSE、`quote_verifier`、`statute_verifier`、`law_fetcher`、`rag`、`preprocessor`、Vue 3 + Element Plus | 保留工程骨架；删除合同审查业务路由/页面/模型，不保留合同领域逻辑 |
| `BidGuard-Agent` | 定向移植：`llm_gateway` 的 inner 锁定 + `reasoning_effort=low`（若主基座版本不足）、`privacy_sanitizer`（可选）、`hybrid_retriever`（P1） | 只移植模块，不搬标书业务代码 |
| `PI-agent` 2026-11-25 | **只读参考 + 数据源**：`matching.py`（88 行）、`citation_gate.py`（159 行）、五段式解读/问答规范、页面与文案参考、已导出数据包 | 禁止直接搬运 `DEMO_TENANT`、旧路由、旧模型网关、旧前端；只按 `docs/architecture/02-核心算法移植蓝本.md` 重写 |

只读参考路径：

- 原交付包：`E:\agent\05_PI企业政策资质预审助手-王禹翔-未完成\PI-agent交付包\PI-agent`
- 接管体检副本：`E:\agent\PI-agent-handover-reference`（含 baseline commit 与体检记录）
- 数据包：`data/migration/pi_export_20261211/`（76 MB，见 `docs/migration/数据导出说明.md`）

## 一、功能铁律（违反 = 返工）

1. **凡能算的绝不进大模型**：地区/行业/有效期过滤、三档打分、日期差、金额/比例比较、条款坐标、引用校验、去重 100% 确定性 Python；LLM 只做语义理解与文案生成，输出仍须经确定性校验。
2. **匹配分数用 `Decimal`**：权重固定（地区 national .20 / province .25 / city-district .30；行业 .30 / .10；类型 .20 / .08；关键词 .05 × 最多 3 个；时效 .05 / .03；缺行业标签或类型 ×0.8 降档；阈值 strong ≥.70 / possible ≥.40 / low）。任何权重改动必须走评测并回写本文档。
3. **引用三联**：`clause_id` + `char_start/char_end` + `quote`；`quote` 必须逐字等于 `extracted_text` 切片，且源文件 SHA256 未变；`clause.text` 必须等于源切片。任一不通过 → 不得发布，自动进人工复核队列。
4. **无原文依据必须拒答**：不判断企业资格、不承诺申报通过、不替代官方审核；所有页面固定免责声明。
5. **数字/日期/文号事实**：必须能在引文或精确元数据字段中找到；非逐字解释句携带事实时必须转人工复核（`fact_semantics_uncertain`）。
6. **模型只能走 inner**：端点/模型名走 `config/models.yaml` + 环境变量（`MODEL_ENV`、`PRIVATE_API_KEY`、`INNER_MODEL_*`），**禁止在代码里硬编码 `GLM-5.2-Inner`**；`STRICT_INNER_MODEL_ONLY=true` 时必须拒绝公网地址与非白名单模型；`reasoning_effort=low`；禁止静默 fallback；无配置时明确报错，不假装生成。客户数据不出内网。
7. **多租户**：政策库/条款/来源台账为**全局共享内容**，仅 `admin` 维护与复核；企业画像、匹配、自评、台账、问答、复核记录必须带 `tenant_id`，所有查询带租户条件，跨租户一律 404；**禁止 `DEMO_TENANT`**、禁止 `tenant_id=None` 作为业务默认。
8. **不采集敏感材料**：财务报表、研发辅助账、员工明细、社保、审计报告、知产证书原件、申报材料原件一律不采集；画像只存地区、行业、政策类型、关键词、规模、已有资质。
9. **来源白名单与版本纪律**：只接入登记过的官方渠道；政策原文/附件按 SHA 存储；版本只增不改，现行/修订/废止/被替代四态；绝不静默覆盖旧版。
10. **仅外链政策**：36 篇只有元数据/外链、没有正文的政策统一标「正文待补充（仅外链）」；不生成自动解读、不进引用闸门；不得用模型补写正文。演示前把精力放在补充 20–30 条真实北京/国家 2027/常年受理政策。
11. **用户可见文案**：不出现内部 ID、文件路径、模型名、prompt 版本、`clause_id` 原文；必须出现时用中性中文标签。

## 二、验收纪律

1. **一卡一验、全绿入库**：每张卡完成必须跑相关 pytest（匹配/引用必须含新增测试向量）与前端 `vue-tsc --noEmit && vite build` 零错误。
2. **基线**：首次导入基座后先跑通基座既有测试（以 `HANDOVER.md` 为准），再改任何代码；合同业务测试在删除对应模块时同步移除，不得留红。
3. **验收靠实测不靠汇报**：任何“已修好/已通过”必须当场跑命令；状态断言必须实数；不引用历史报告冒充本次结果。
4. **产出物入盘必机检**：外部 AI 产出落盘前查 `](http`、markdown 围栏、行数、编码、UTF-8/LF。
5. **关键链路必须真实语料实弹**：匹配用 `pi_export_20261211` 的 167 篇/19,375 条；引用用真实政策条款；禁止只跑合成单测就宣布完成。

## 三、协作与提交纪律

1. **改文件前先报备清单**：动手修改/删除文件前先列清单，经用户确认后执行。
2. **一卡一 commit**：任何 commit 必须经用户最终确认；严禁自行 `commit`/`amend`；未定方案不 commit。
3. **任务卡只记技术/功能改动**：文档同步、门面润色不立卡；编号随技术卡递增；卡文档放 `docs/cards/`。
4. **并行修改防冲突**：一方粘贴/实现期间，另一方停手相关文件；`types.ts`/`index.ts` 相关卡串行。
5. **文档同步**：每完成一卡，立即同步 `HANDOVER.md`（基线/交付记录）、`INTERFACE.md`（签名/契约）、`docs/cards/`（卡归档）。
6. **提交信息**：中文一句话说明“做了什么 + 验收结果”，不带 AI 署名；commit 前 `git status -s` 必须匹配卡面白名单。
7. **跨平台卫生**：UTF-8（无 BOM）+ LF；PowerShell 5.1 不支持 `&&`；库模块静默，不 `print()`。
8. **前端约定**：Element Plus 深路径按需引入，禁止从根 barrel 导入 `ElMessage` 等；新增组件在 `components.d.ts` 预列；企业浅色风，沿用主基座设计 token。
9. **版本纪律**：平时功能迭代、体验优化与 Bug 修复一律不递增版本号（保持 `backend/version.py`、`frontend/package.json` 等当前版本不变）；**仅在用户明确要求打包部署包或正式发版时**，才同步推进 `backend/version.py`、`frontend/package.json`、`docker-compose*.yml`、`.env*.example`、`deploy/install.sh` 的版本号。

## 四、目录速记

```text
core/                 # 内核：llm_gateway / quote_verifier / statute_verifier /
                      # law_fetcher / rag / preprocessor / matching / citation_gate / handout
backend/              # FastAPI：auth / database / models / worker / routers / services
frontend/src/         # Vue 3 + Element Plus：views / components / stores / api / router
config/               # models.yaml（inner 锁定）+ 来源白名单 + 匹配权重
data/migration/       # PI 导出数据包（不入 git；ETL 导入）
docs/architecture/    # 架构方案、页面路由清单、核心算法移植蓝本、任务卡总览
E:/agent/Contract-Review-Agent   # 独立主基座仓库（只读参考）
docs/cards/           # 当前迭代任务卡
tests/                # pytest；匹配/引用必须有测试向量
deploy/               # nginx / Docker 部署
```

## 五、文档阅读清单（按需深入）

1. `AGENTS.md`（本文）——硬规矩；
2. `HANDOVER.md`——当前版本、跨 Agent 交接快照、基线、运行入口、红线与待办；
3. `INTERFACE.md`——C1 已落地接口、C2 规划签名与数据类契约；
4. `docs/architecture/00-架构方案.md`——技术选型、模块、数据模型、里程碑；
5. `docs/architecture/01-页面与路由清单.md`——精简后的页面/路由/API；
6. `docs/architecture/02-核心算法移植蓝本.md`——matching / citation_gate 移植细则；
7. `docs/architecture/03-任务卡总览.md`——首轮卡拆分；
8. `docs/migration/数据导出说明.md`——167/19,375/177 数据包与导入规则；
9. `E:/agent/Contract-Review-Agent`——独立主基座仓库（只读参考，不复制进本仓）。

## 六、徐总演示主线（最高优先级）

1. 输入「北京双湃智安」→ 2 秒内出企业卡（北京市 / 软件和信息技术服务业 / 网络安全 / 中小企业 / 已有高企 + 科技型中小企业）。
2. 一键确认画像 → 匹配雷达：强相关 3–5 条、可能相关 5–8 条，每条有匹配原因。
3. 点开北京高企（2027/当前窗口）→ 五段式解读 + 条款三联引用 + 原文高亮。
4. 自评清单：是/否/不确定，只汇总“否”项，挂免责声明。
5. 认领入台账 → 日历 T-30/7/3/1 提醒。
6. 问答：“双湃智安符合专精特新小巨人吗？”→ 条款引用 + 缺项 + 不结论。
7. 一页纸政策速递（A4，水印 + 原文二维码）。
8. 全流程 inner 模型，数据不出内网。

## 七、当前状态（2026-12-14）

- 主基座已导入；**C0 baseline commit `52daf1a` 已打；C1 数据模型与 PI 导入已完成并确认提交（C1 commit 见 `git log -1`）。**
- C0 实测：合同路由/页面已迁出；容器 `policyguard-app/postgres/redis/nginx` 四容器 healthy；Nginx 宿主端口 8084、PG 15434、本地裸跑 8020；`MODEL_ENV` + `STRICT_INNER_MODEL_ONLY` + `INNER_MODEL_ALLOWED_HOSTS` 内网锁 + 出口脱敏已接入；`pytest tests` 15 passed；`vue-tsc --noEmit && vite build` 绿；`/api/health/ready` 通过。**C1 已完成并实测（`pytest` 25 passed），已确认提交；跨 Agent 交接快照见 `HANDOVER.md` §0。**
- 数据包已导出并 `VERIFY.json` 全绿：167 篇政策（131 篇有正文、36 篇仅外链）、341 个文件、19,375 条条款、177 条金标准、14 条台账 + 1 条语料来源、6 地区 / 8 行业。
- C8.5 通用平台规范对齐卡排在核心业务闭环之后、C9 部署之前；参考 WebOperon W22/W23。
- 旧包容器已停止；原包与体检副本均为只读参考。
