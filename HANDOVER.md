# HANDOVER · 策衡（PolicyGuard-Agent）

> 版本：v0.1（2026-12-11）
> 状态：**C0 基座已完成并实测；本轮打第一笔 baseline commit，尚未写 PolicyGuard 业务代码。**

---

## 1. 当前事实

| 项 | 状态 |
|---|---|
| 主基座 | `Contract-Review-Agent` v2.0.39 已复制；C0 已删合同路由/页面，合同实现仅保留在独立仓库 `E:/agent/Contract-Review-Agent` |
| 基座原始文档 | 独立仓库 `E:/agent/Contract-Review-Agent`（不在本仓复制） |
| 新工程契约 | 根 `AGENTS.md`（新）；`INTERFACE.md`（v0）；本文件 |
| 架构方案 | `docs/architecture/00-架构方案.md`（待确认） |
| 页面/路由 | `docs/architecture/01-页面与路由清单.md`（待确认） |
| 算法蓝本 | `docs/architecture/02-核心算法移植蓝本.md` |
| 任务卡 | `docs/architecture/03-任务卡总览.md`（待确认） |
| 数据包 | `data/migration/pi_export_20261211/`（76 MB，`VERIFY.json` 全绿） |
| 旧包 | 原包只读；体检副本 `E:/agent/PI-agent-handover-reference` |
| 旧容器 | `pi_handover_20261125` 已 down；其他项目容器未动 |
| 新容器 | `policyguard-app/postgres/redis/nginx` 已启动，四容器 healthy |
| C0 实测 | `pytest tests` 15 passed；`vue-tsc --noEmit && vite build` 绿；`/api/health/ready` database=ok、redis=ok |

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

1. 用户确认 C0 实测结果 → 打第一笔干净的 `C0 baseline` commit（当前尚未 commit）。
2. C1：政策/租户数据模型 + 数据导入（167/341/19,375/177 全绿）。
3. C2–C10：按 `docs/architecture/03-任务卡总览.md` 推进。

## 4. 当前风险

- V2.0 PRD 正式文件未到手；先按会议口径，PRD 到手后做差异对照。
- 旧基座 407 项合同测试已随合同业务迁出；新基座基线为 `tests/test_c0_base.py` 15 项。
- 原计划 `8083` 被 `gemini-web2api-go.exe` 占用，C0 收尾已改用 `8084`；8084 已核验 `127.0.0.1 / 0.0.0.0 / [::]` 均无占用。
- 36 篇仅外链政策无正文；统一标「正文待补充（仅外链）」，不进自动解读/引用，不补抓。
- 数据包 76 MB 不入 git；重新生成用 `scripts/export_pi_data.py`。

## 5. 运行入口（C0 已实测）

Nginx `http://127.0.0.1:8084`；PG16 `127.0.0.1:15434`；本地裸跑后端 `8020`；app/redis 仅容器网络。8081 禁用。
原计划 `8083` 被 `gemini-web2api-go.exe` 占用，已改用 `8084`；8084 已核验无监听，健康检查通过。
