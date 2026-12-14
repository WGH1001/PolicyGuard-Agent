# 策衡（PolicyGuard-Agent）· 企业政策资质预审智能体

> 企业轻量画像 → 三级硬过滤 → 三档相关性匹配 → 五段式解读 + 条款三联引用 → 适用条件自评 → 关注台账/申报日历 → 一页纸速递。
> **只做预检与自评，不做资格认定，不承诺申报结果。**

**当前状态（2026-12-11）**：主基座（Contract-Review-Agent v2.0.39）已导入；数据包已导出并核验全绿；**尚未写 PolicyGuard 业务代码**，等待架构方案、页面/路由清单与任务卡确认。

---

## 一、先读什么

1. `AGENTS.md` —— 工程红线与协作纪律（必读）。
2. `docs/architecture/00-架构方案.md` —— 技术选型、模块、数据模型、里程碑。
3. `docs/architecture/01-页面与路由清单.md` —— 精简后的页面/路由/API。
4. `docs/architecture/02-核心算法移植蓝本.md` —— `matching` / `citation_gate` 移植细则。
5. `docs/architecture/03-任务卡总览.md` —— 首轮卡拆分（待确认）。
6. `docs/migration/数据导出说明.md` —— 167/19,375/177 数据包与导入规则。

## 二、基座与目录

```text
backend/              FastAPI（主基座 Contract v2.0.39）
core/                 内核（llm_gateway / quote_verifier / statute_verifier / rag / ...）
frontend/             Vue 3 + Element Plus（主基座壳，后续替换为政策页面）
config/               models.yaml（inner 锁定）+ 来源白名单 + 匹配权重
data/migration/       PI 导出数据包（76 MB，未入 git）
docs/architecture/    架构、页面路由、算法蓝本、任务卡
E:/agent/Contract-Review-Agent   独立主基座仓库（只读参考）
docs/cards/           任务卡
tests/                pytest
```

只读参考：

- 原交付包：`E:\agent\05_PI企业政策资质预审助手-王禹翔-未完成\PI-agent交付包\PI-agent`
- 接管体检副本：`E:\agent\PI-agent-handover-reference`
- 数据包：`data/migration/pi_export_20261211/`（`VERIFY.json` 全绿）

## 三、数据包（已核验）

| 项 | 数量 |
|---|---:|
| 政策 | 167（131 篇有正文，36 篇仅外链，统一标「正文待补充」） |
| 政策文件 | 341（SHA 全部核对） |
| 条款 | 19,375（坐标 0 失败） |
| 金标准条件 | 177（quote SHA 0 失败） |
| 来源台账 | 14 + 1 条语料来源 |
| 地区 / 行业 | 6 / 8 |
| 事项行业映射 / 申报窗口 | 32 / 7 |

> 数据包是一次性导出结果，不提交 git；重新生成见 `scripts/export_pi_data.py`。

## 四、本地运行（C0/C1 已实测）

规划端口（避开已有 BidGuard 8000 / Contract 8079 / WebOperon 8080）：

```text
Nginx 入口     http://localhost:8084
App 内部       app:8000（仅容器网络）
本地裸跑后端   127.0.0.1:8020
PostgreSQL16   127.0.0.1:15434
Redis          redis:6379（仅容器网络）

> 8081 被本机 VMware NAT 全局禁用，严禁使用。
```

```powershell
# 1) 四容器（首次先 cp .env.example .env 并改掉默认密码 / AUTH_SECRET）
docker compose up -d --build
docker ps --format "table {{.Names}}	{{.Status}}	{{.Ports}}"

# 2) 健康检查（8084 已核验 127.0.0.1 / 0.0.0.0 / [::] 均无占用）
curl http://localhost:8084/api/health/ready

# 3) 本地裸跑后端（可选，端口 8020）
$env:DATABASE_URL="postgresql+psycopg2://policyguard:<密码>@127.0.0.1:15434/policyguard"
uvicorn backend.main:app --host 127.0.0.1 --port 8020

# 4) 前端开发（可选，代理到 8020）
cd frontend; npm run dev
```

> C0 实测：四容器 healthy，`/api/health/ready` 返回 database=ok、redis=ok；`pytest tests` 15 passed；`vue-tsc --noEmit && vite build` 绿。
>
> C1 实测：SQLite/PG 均导入 167 政策 / 341 文件 / 19,375 条款 / 177 条件；36 篇 `link_only`；导入脚本可重复执行，`pytest` 25 passed。
>
> **端口说明**：原计划的 `8083` 被本机 `gemini-web2api-go.exe` 占用，C0 收尾已统一改用 `8084`（`127.0.0.1:8084` 实测返回 PolicyGuard 健康响应）；8081 保持禁用。

## 五、边界

- **模型**：只能走公司 inner；端点/模型名由 `config/models.yaml` + `MODEL_ENV`/`PRIVATE_API_KEY` 决定，不硬编码；`STRICT_INNER_MODEL_ONLY=true` 拒绝公网与非白名单端点；`reasoning_effort=low`。
- **数据**：不采集财务报表、员工明细、社保、审计报告、知产证书原件；客户数据不出内网。
- **结论**：不判断资格、不承诺通过、不替代官方审核；固定免责声明。
- **参考包**：旧 PI 包只读；不搬 `DEMO_TENANT`、旧路由、旧模型网关、旧前端。
