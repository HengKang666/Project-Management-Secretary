# 一键部署（本机 → 云服务器）

## 推分支就发（推荐）

推 `deploy/**` 分支即自动发两套：GitHub Actions 跑 `.github/workflows/deploy.yml`
→ 校验 → 构建前端 → `pack.sh` → `deploy/deploy_both.py`。

```bash
git checkout -b deploy/2026-12-02
git push origin deploy/2026-12-02      # 触发发布
```

仓库 **Settings → Secrets and variables → Actions** 里配这几项（一次配好）：

| Secret | 必填 | 说明 |
|---|---|---|
| `DEPLOY_HOST` | 是 | `47.121.183.81` |
| `DEPLOY_USER` | 否 | 默认 `root` |
| `DEPLOY_PASSWORD` | 二选一 | SSH 口令 |
| `DEPLOY_SSH_KEY` | 二选一 | SSH 私钥全文 |

没配时 workflow 打印「跳过部署」并以成功结束，不会给分支挂红叉。

## 本机发

```bash
bash deploy/pack.sh                                   # 打包（需 web/dist 已构建）
python deploy/deploy_both.py --dry-run                # 先看两套参数
python deploy/deploy_both.py --host 47.121.183.81     # 发两套；--only prod / sandbox 只发一套
```

口令：`--password` / `--password-file` / `环境变量 DEPLOY_PASSWORD`。
本机习惯写在 `.local/deploy.env`（gitignored）。

## 服务器端会做什么（`deploy/deploy.sh`）

1. **预检**：部署包/基础镜像/PG 容器/env 文件是否就绪；磁盘不足给警告
2. **备份**：`pg_dump` + `nginx kb.conf` + `.env.production` → `/root/agentkownlg/_deploy_bak_<时间>/`
3. **换代码**：解到 `merged.new`，保留 `.env.production`，再原子切换目录（失败可回退）
4. **构建镜像**：`deploy/Dockerfile.merged` → `kb-merged:latest`，**只用现有基础镜像，不联网拉取**
5. **补表**：`t_chat_session` / `t_nc_typo` 不存在时才导入 `db/chat_tables.sql`、`db/lexicon.sql`
6. **起容器 + 健康检查**（最多 90s）；失败自动回滚到 `kb-merged:prev` 并恢复旧代码目录
7. **nginx**：只改 `NGINX_CONF` 指定的那一份；改完先 `nginx -t`，失败自动还原
8. **汇总**：版本戳（`.deploy_version`）、镜像 ID、容器状态、磁盘、备份路径

## 硬约束（别改）

| 约束 | 原因 |
|---|---|
| `FROM kb-backend:latest` 不能换 | 磁盘只剩 ~2.2G，拉 `python:3.11-slim` 会直接撑爆 |
| 不能 `docker compose down` 整个 kb-prod | 会把 `kb-postgres` 一起停掉（数据库在里面） |
| `.env.production` 不重新生成 | 重新生成会轮换 `INTERNAL_SERVICE_TOKEN`，打断 sga 的对接 |
| 备份只留最近 3 份 | 磁盘紧张，脚本自动轮转 `_deploy_bak_*`（不动手工 `_bak_*`） |

## 失败怎么办

- 看 `/root/agentkownlg/deploy.log`
- 脚本回滚后服务仍是上一版本，可直接重跑
- 手工回滚：`docker rm -f kb-merged && docker run ... kb-merged:prev`（参数见 `deploy.sh` 的 `run_container`）
- 数据库回滚：`gunzip -c _deploy_bak_*/ad_new.sql.gz | docker exec -i kb-postgres psql -U kb -d ad_new`

## 首次部署（新机器）

本脚本假设这些**已存在**：Docker、`kb-backend:latest` 基础镜像、`kb-postgres` 容器（库 `ad_new`）、
`/root/agentkownlg/merged/.env.production`。全新机器需先按 `docs/02-部署/Linux部署说明.md` 准备，
再用本脚本做日常发布。

## 站点参数（2026-11-19 起：一份脚本发多套）

同一台机器上跑两套实例时，**只靠环境变量区分，脚本本身不再写死任何一套的名字**：

| 环境变量 | 默认 | 说明 |
|---|---|---|
| `CONTAINER` | `kb-merged` | 容器名。两套必须不同 |
| `PORT` | `8200` | 本机端口。两套必须不同 |
| `DB` | `ad_new` | 该实例的产品库名。两套必须不同（C-04） |
| `IMAGE` / `PREV_IMAGE` | `kb-merged:latest` / `kb-merged:prev` | 镜像名。两套必须不同，否则一套回滚会拖到另一套 |
| `VOL_PREFIX` | `kb_merged` | 数据卷前缀：`${VOL_PREFIX}_uploads`。两套必须不同 |
| `NGINX_CONF` | `/etc/nginx/conf.d/kb.conf` | **只改这一份**配置文件 |
| `NGINX_TEMPLATE` | `<新代码>/deploy/nginx/kb.conf` | 根路径站点模板；带前缀站点用 `deploy/nginx/prefix.conf` |
| `SITE_PREFIX` | 空 | 站点前缀（如 `sandbox`）。非空时用前缀模板，追加 `location ^~ /<前缀>/ { proxy_pass .../; }` |
| `HEALTH_PATH` | `/<前缀>/health` 或 `/health` | 健康检查路径 |
| `SITE_CONFIG` | `$APP_DIR/config/site.json` | 引导配置（现场库连接 + 初始管理员），挂进容器 `/app/config/site.json` |
| `NET` | `kb-prod_kbnet` | 容器接入的 docker 网络。**第二套必须改成它自己的网络**（沙箱是 `kb-sandbox-net`），否则容器解析不到自己的库容器，健康检查必挂 |
| `PG` | `kb-postgres` | 备份与建表检查用的 PG 容器。**第二套必须改成它自己的库容器**（沙箱是 `kb-pg-sandbox`），否则会拿生产库做备份与判断 |

`NET` 与 `PG` 默认值都指向随州那套。发第二套时少写这两个变量，容器会起来但连不上库：
部署日志里会看到 `健康检查失败，回滚`，`docker logs` 里是 `failed to resolve host 'kb-pg-sandbox'`。

发第二套时（示例，**不连服务器、照这里填就行**）：

```bash
CONTAINER=kb-backend-sandbox PORT=8210 DB=skeleton PG=kb-pg-sandbox NET=kb-sandbox-net \
IMAGE=kb-sandbox:latest PREV_IMAGE=kb-sandbox:prev VOL_PREFIX=kb_sandbox \
NGINX_CONF=/etc/nginx/conf.d/sandbox.conf SITE_PREFIX= \
SITE_CONFIG=/root/agentkownlg/sandbox/config/site.json \
APP_DIR=/root/agentkownlg/sandbox \
bash /root/agentkownlg/sandbox/deploy.sh /root/agentkownlg/sandbox/merged.tar.gz
```

⚠️ 该机器上沙箱的 nginx 是**独立主机名** `sandbox.xibuyj.cn`（`server_name` 写死，`location /` 直接反代 8210），
不是路径前缀。发它时 `SITE_PREFIX=` 必须留空，脚本才会走「已指向 8210，跳过」那条分支；
填了 `sandbox` 会往配置文件末尾追加一段 `location ^~ /sandbox/`，落在 server 块外面，`nginx -t` 失败并回滚。

⚠️ 只发随州时，宜昌（沙箱）的容器、镜像、库、nginx 段都不会被碰到 —— 这是
`FR-REL-002` 的判据：另一套的登录态与会话不受影响。
