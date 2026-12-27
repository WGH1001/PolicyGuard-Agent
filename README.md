# 策衡（PolicyGuard-Agent）· 企业政策资质预审智能体

> **企业轻量画像 → 三级硬过滤 → 三档相关性匹配雷达 → 五段式解读与条款三联引用 → 适用条件自评 → 流式多轮问答 → 关注台账/申报日历 → A4 一页纸速递。**
> **只做预检与自评，不做资格认定，不承诺申报结果。**

**当前版本：v1.0.0（2026-12-27） · 基线状态：`C0–C9.20` 全链路已交付 · 201 项全离线自动化测试通过 · Docker 五容器编排（`Nginx` / `App` / `PostgreSQL 16` / `Redis` / `SearXNG`）**

---

## 一、核心能力全景（8 大模块）

| 模块 | 能力 | 说明与实现约束 |
|---|---|---|
| 🏢 **双主体画像与智能建档** | 企业 / 高校科研团队双视角多模态建档与切换 | 支持「企业」与「高校科研团队」双主体建档，智能建档支持三通道输入：① 上传公开介绍文件（PDF/Word/TXT/MD/图片）阅后即焚内存解析、② 抓取公网企业官网/高校主页（防 SSRF + 登录墙友好提示）、③ 粘贴简介文本；全量 PII（手机/邮箱/身份证/银行卡/出生日期/住址）自动脱敏，科研团队完整抽取 9 项公开学术与协同元数据并自动映射协同省市编码（无 2000 字与标签项数硬拦截，保持 `POST /api/enterprises` 严拒敏感材料与文件附件）。 |
| 📚 **政策库、补齐与版本巡检** | 188 篇双批次政策 + 366 省市地区 + 仅外链原地补齐 + 官网版本更新巡检 | 内置核验通过的双批次官方政策语料（**188 篇政策 / 362 文件 / 20,799 条款 / 177 金标准条件**）；管理员支持对「正文待补充（仅外链）」政策一键官方 URL 补抓、单篇上传/粘贴原地补齐与批量补抓（保留原 `policy_id` 且 100% 过引用闸门检查 11–15）；支持单篇与批量检测官网正文变更，哈希一致刷新核验时间，哈希变化按「只增不改」自动创建修订新版、保留旧版原文、生成条款 Diff 摘要并向关注台账所属租户推送 `policy_change` 站内提醒；内置标准 GB/T 2260 **366 个**全国省市地区（`config/china_regions.json`）。 |
| 🎯 **双轨确定性匹配雷达** | 三级硬过滤 + 双主体 `Decimal` 打分 + 筛选保活与批量导出 | 100% 确定性 Python + `Decimal` 定点计算（地区 / 行业 / 主体资格 / 申报窗口 / 有效期过滤与降档因子）；科研团队视角展示依托机构/核心研究方向/协同企业摘要、显式提示已过滤纯企业政策条数、支持跨区域协同匹配、科研方向命中跨行业防误杀并以醒目标签展示「高校/科研团队可独立牵头」或「产学研联合申报」；筛选条件与路由参数双向同步、从详情返回保留筛选状态；支持一键批量导出有效期内可申请政策（企业/科研自适应 Word `.docx` 汇总报告与防公式注入 `.csv`，零泄密并记入审计日志）。 |
| 📝 **解读与引用闸门** | 五段式解读 + 分级发布 + 可视化复核台 | LLM 生成结构化五段式政策解读，强制经 `clause_id + char_start/char_end + quote` 逐字切片核验与源文件 SHA256 校验；仅硬错误阻断入人工复核队列，纯语义待核软提示直接发布并温和提醒；人工复核台支持五段可视化编辑、引文与原文并排对照、一键对齐原文与 AI 重新生成自动收口旧待审单。 |
| 💬 **自评与流式多轮问答** | 适用条件自评 + 自主 ReAct 工具代理 + 独立多会话 SSE 问答 + 动态追问与多附件沙盒 | 支持「是 / 否 / 不确定」适用条件自评与缺项汇总；支持自主 ReAct 多工具检索（最多 12 轮 / 每轮 5 工具 / 单问最多 10 次自主换词联网与同词去重护栏）与实时轨迹折叠展示、零额外 LLM 调用的每轮上下文动态推荐追问（缺失自动回落确定性模板）、双主体开场示例、独立多会话治理（同政策多会话、置顶/重命名/搜索/删除）、多附件安全沙盒（魔数校验 + 隐私脱敏 + 预算节选 + 删盘含伴生 OCR 缓存）、安全 Markdown 渲染、一键复制回答、单条撤回/清空/原地重新生成、中文画像与状态标签、非破坏性逐条引文过滤（0 编造引文透出）与原文高亮跳转；显式 `link_only` 政策严格 `409` 拦截。 |
| 📅 **台账、日历与一页纸** | 关注台账 / 申报日历 / Diff / 单篇与批量一页纸 | 认领政策入关注台账，自动生成 `T-30 / 7 / 3 / 1` 申报日历提醒；支持政策修订条款级 Diff 比对；支持单篇与批量一页纸 A4 速递合并打印/另存 PDF（含倾斜水印、核验原文二维码、仅汇总已发布解读并明示跳过原因、自动清洗标题栏目脏后缀）。 |
| 🔍 **政策巡检与 AI 发现** | 26 官方栏目巡检 + 定时官网更新检测 + AI 发现 Agent | 统一放行 `.gov.cn / .edu.cn / .org.cn / .ac.cn` 官方与科研受控域名（保留商业黑名单与反 SSRF）；支持 **26 条**重点官方栏目定期巡检（含国家自然科学基金委、科技部、国家密码管理局、中央网信办、教育部、北京科委/教委、辽宁教育厅等 8 条科研专项通道）、定时巡检自动串联官网政策更新检测（`DISCOVERY_SCHEDULE_UPDATE_CHECK_LIMIT` 可控且异常降级不中断主巡检）、无 6 栏目/50 条候选人为封顶及单篇官方 URL 安全直抓（`.pdf`/`.docx` 字节魔数校验 + 导航索引页拦截 + 同篇查重）；AI 政策发现支持 SearXNG 与商业搜索可插拔、会话级 AI 临时候选与退出清理、可逆「不再推荐清单」与批量撤回。 |
| 💰 **成本看板与平台治理** | 全链路 Token 成本 + 双主体全站检索 + 深色主题与安全底座 | 按「个人配置单价 > 管理员全局参考价表 > 系统默认参考价」逐模型三级回落，统一「元 / 百万 Tokens」精确 `Decimal` 计价（严格区分未配置与 `0` 元免费算力）并支持历史未定价安全回补；全站联合检索支持直搜科研团队带头人/研究方向/依托机构/协同企业并严格租户隔离；具备多租户硬隔离、三角色分权、双锁登录、五分类审计、通知中心、字典管理及浅岩 / 暖砂 / 深蓝三套主题全站对比度适配。 |

---

## 二、五容器架构与目录结构

### 2.1 五容器编排服务

| 服务 | 镜像 / 实现 | 网络与端口 | 职责 |
|---|---|---|---|
| `nginx` | `nginx:alpine` | 宿主机对外 `0.0.0.0:8084 -> 80`（生产可用 `APP_PORT` 配为 `80`） | 前端静态托管、API 反代与 SSE 流式直通（`proxy_buffering off`） |
| `app` | `Dockerfile`（Python 3.12 + 前端构建） | 仅容器网络 `8000` | FastAPI 服务端、Core 内核、`init_prod.py` 与可选定时巡检 |
| `postgres` | `postgres:16-alpine` | 宿主机回环 `127.0.0.1:15434 -> 5432` | PostgreSQL 16 主数据库与数据持久化卷 |
| `redis` | `redis:7-alpine` | 仅容器网络 `6379` | 限流 / 巡检锁 / 缓存支撑（启用 AOF 持久化绑定 `./data/redis-data`，未配时自动进程内降级） |
| `searxng` | `docker.io/searxng/searxng:latest` | 仅容器网络 `8080`（不暴露宿主机端口） | 动态政策发现内网搜索引擎，支持按需切换商业搜索接口 |

### 2.2 仓库目录速览

```text
backend/              FastAPI 服务端（auth / database / models / middleware / routers / services / utils）
core/                 核心确定性与网关模块（llm_gateway / matching / citation_gate / quote_verifier /
                      policy_retriever / clause_diff / handout / source_guard / policy_fetcher / ...）
frontend/             Vue 3 + TypeScript + Element Plus（Vite 构建，深路径按需引入，三套主题切换）
config/               models.yaml（inner 锁定）+ china_regions.json + discovery_channels.yaml + 权重/白名单
data/migration/       两批已核验政策数据包（不入镜像无关层；离线包统一打包）
scripts/              init_prod.py / migrate_c*.py / check_prod_env.py / package_offline_bundle.py / 导入脚本
deploy/               install.sh / ctl.sh / uninstall.sh / .env.prod.example / nginx/nginx.conf / searxng/settings.yml
docs/                 architecture/（架构与路由）、cards/（任务卡）、ops/（运维手册）
tests/                pytest 全离线自动化测试套件
```

---

## 三、快速启动与本地测试

### 3.1 Docker 五容器一键启动（推荐）

```bash
# 1. 复制环境变量模板并按需修改口令 / AUTH_SECRET / PRIVATE_API_KEY
cp .env.example .env

# 2. 构建并拉起五容器
docker compose up -d --build

# 3. 确认五容器均处于 healthy 状态并验证就绪探针
docker compose ps
curl http://127.0.0.1:8084/api/health/ready
```

访问入口：`http://127.0.0.1:8084`（若本机已存在 PG16 历史卷，新建或升级后可执行 `docker exec policyguard-app python scripts/init_prod.py --skip-import` 运行幂等迁移）。

### 3.2 本地开发与测试命令

- **本地裸跑后端 / 前端热重载（可选）**：

  ```powershell
  # 后端（约定本地开发端口 8020）
  uvicorn backend.main:app --host 127.0.0.1 --port 8020

  # 前端开发服务（另开终端）
  cd frontend; npm run dev
  ```

- **容器化全量离线测试（推荐，宿主机无需装 `.venv`）**：

  ```powershell
  docker compose run --rm --no-deps `
    -e POLICYGUARD_ADMIN_PASSWORD=AdminPass123! `
    -e POLICYGUARD_REVIEWER_PASSWORD=ReviewPass123! `
    -e POLICYGUARD_READER_PASSWORD=ReaderPass123! `
    -e ENABLE_DEMO_QUICK_LOGIN=0 `
    -e REDIS_URL= `
    -v "${PWD}\tests:/app/tests:ro" `
    -v "${PWD}\pytest.ini:/app/pytest.ini:ro" `
    app python -m pytest tests/ -q
  ```

- **前端类型检查与生产构建**：

  ```powershell
  cd frontend; npm run build
  ```

> 说明：测试命令通过 `-e ENABLE_DEMO_QUICK_LOGIN=0` 确保本地 `.env` 中的开发快捷登录开关不会干扰生产安全门禁测试。

---

## 四、内网生产离线打包与部署入口

在完成测试与构建的构建机上生成包含 **5 个容器镜像** 的离线部署包，并在目标内网 Linux 主机一键部署：

```bash
# 1. 构建机打包（自动校验并汇总 5 镜像 + 前端 dist + 全量配置与双批次语料 + 运维脚本）
cd frontend && npm run build && cd ..
docker compose build app
python scripts/package_offline_bundle.py --version 1.0.0

# 2. 内网目标机解压并一键安装（以 docker-compose.yml + docker-compose.prod.yml 覆写启动）
tar -xzf policyguard-offline-deploy-1.0.0.tar.gz -C /opt/policyguard
cd /opt/policyguard && sha256sum -c SHA256SUMS
chmod +x install.sh ctl.sh uninstall.sh
./install.sh --prod --host <内网服务器IP> --port 8084

# 3. 常用运维命令
./ctl.sh status     # 五容器状态与健康检查
./ctl.sh check      # 生产环境变量安全预检
./ctl.sh init       # 幂等迁移与政策语料导入校验
./ctl.sh backup     # PG16 数据库压缩备份
```

完整步骤、生产口令安全规范（禁开发默认口令、`DEBUG=0`、`ENABLE_API_DOCS=0`、`STRICT_INNER_MODEL_ONLY=true`）与常见故障排查见 [`docs/ops/内网生产部署手册.md`](docs/ops/内网生产部署手册.md)。

---

## 五、文档导航与安全边界

### 5.1 核心文档索引

| 文档 | 用途 |
|---|---|
| [`AGENTS.md`](AGENTS.md) | 工程红线、功能铁律与协作提交规范 |
| [`HANDOVER.md`](HANDOVER.md) | 版本基线、跨环节交接快照、实测数据与复现命令 |
| [`INTERFACE.md`](INTERFACE.md) | `core` / `backend` 核心签名契约与数据表约定 |
| [`docs/architecture/00-架构方案.md`](docs/architecture/00-架构方案.md) | 整体架构设计与核心链路说明 |
| [`docs/architecture/01-页面与路由清单.md`](docs/architecture/01-页面与路由清单.md) | 页面视图、路由权限与 API 清单 |
| [`docs/ops/内网生产部署手册.md`](docs/ops/内网生产部署手册.md) | 空白 Debian 12 初始化、五容器离线安装、带数据升级、3 分钟回退、ESXi 要点与排障 |
| [`docs/ops/README.md`](docs/ops/README.md) | 运维目录脚本与手册索引 |
| [`docs/cards/`](docs/cards/) | `C0–C9.20` 迭代任务卡归档 |

### 5.2 安全、隐私与合规边界

- **模型内网硬锁**：模型调用统一经由 `core/llm_gateway.py` + `config/models.yaml` + `MODEL_ENV` 路由；开启 `STRICT_INNER_MODEL_ONLY=true` 时严格拦截公网及非白名单模型端点，缺配明确报错不静默 fallback，出口执行隐私脱敏，确保客户数据不出内网。
- **不采集敏感材料**：不采集企业财务报表、研发辅助账、员工明细、社保、审计报告、知产证书原件及申报材料原件。
- **严格多租户隔离**：政策库与来源台账为全局共享（仅 `admin` 维护），企业画像、匹配、自评、台账、问答与复核记录按 `tenant_id` 强制隔离，跨租户访问统一返回 `404`。
- **只做预检与自评**：无原文逐字依据必须拒答，不做企业资格裁决、不承诺申报通过、不替代官方审核；用户可见界面与导出物不暴露内部 ID 与系统提示词细节。
