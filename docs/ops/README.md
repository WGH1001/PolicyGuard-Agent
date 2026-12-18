# 运维与部署

本目录包含策衡（PolicyGuard-Agent）生产运维说明与配置：

- 通用内网虚拟机生产部署手册（五容器：`Nginx` / `App` / `PG16` / `Redis` / `SearXNG`，含空白 Debian 12 裸机初始化、离线安装、带数据升级回退与 ESXi 开机要点）——见 [`docs/ops/内网生产部署手册.md`](内网生产部署手册.md)；
- 离线打包、环境预检与幂等初始化（`scripts/package_offline_bundle.py`、`scripts/check_prod_env.py`、`scripts/init_prod.py`、`deploy/{install,ctl,uninstall}.sh`）；
- 5 镜像离线部署包生成与校验（`nginx` / `app` / `postgres` / `redis` / `searxng`）；
- 升级/回滚、PG16 备份恢复、健康检查与常见故障排查。
