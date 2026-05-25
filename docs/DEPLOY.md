# 部署操作手册

日常 deploy / 重启 / 改白名单都在这。

- **新机器 / 迁机器 / 升级 podman / 配镜像源** → 见 [`DEPLOY-env.md`](DEPLOY-env.md)（一次性设置，平时不会再翻）
- **为什么是这套设计 / 数据流 / 已知缺口** → 见 [`DEPLOY-topology.md`](DEPLOY-topology.md)

部署链路：

```
本地: scripts/local_build_upload.sh    （buildx + scp）
       │
       ▼
服务器: scripts/server_load_and_run.sh  （podman load + 启 squid + 启 app + 自检）
```

`squid` 是 egress proxy，强制所有出网走白名单——所以**新增 skill 带 HTTP 调用时，必须先更新白名单，否则部署后该调用会被静默拒绝（squid 返回 403）**。

> 前置：podman ≥ 4.0、`platform` 用户的 `~/.config/containers/containers.conf` 已 pin `network_backend = "netavark"`、`.env` 已经在 `/home/platform/svr/agent-skill-platform/` 上。新机器先走 `DEPLOY-env.md`。

---

## 发布镜像（GHCR）

`.github/workflows/docker-release.yml` 在 workflow 内声明 `permissions: packages: write`，用 `secrets.GITHUB_TOKEN` 登录 GHCR — 不需要额外配 PAT secret。

```bash
# 1. 本地打 tag（语义化版本）
git tag v1.2.3
git push origin v1.2.3

# 2. GitHub Actions 自动构建并推送：
#    ghcr.io/ys-insight/agent-skill-platform:v1.2.3
#    ghcr.io/ys-insight/agent-skill-platform:latest
```

服务器拉取需要先 `podman login ghcr.io`（一次性）—— 用一个**只读** PAT（GitHub → Settings → Developer settings → Personal access tokens → classic，勾 `read:packages`）：

```bash
echo 'ghp_xxxxxxxx' | podman login ghcr.io -u <github-username> --password-stdin
```

凭据存在 `~/.config/containers/auth.json`，PAT 过期前都有效。生产部署用 `scripts/server_deploy.sh`（GHCR pull 路径，见下 §2）；CI/GHCR 失效时退回到 `scripts/local_build_upload.sh`（buildx + scp tar 路径）。

应急手动构建：

```bash
docker buildx build --platform linux/amd64 \
  -t ghcr.io/ys-insight/agent-skill-platform:latest . --push
```

### 查看运行中容器的镜像版本

镜像由 CI 注入 OCI 标准 label（`Dockerfile` 的 `ARG VERSION/REVISION/CREATED` + workflow 的 `--build-arg`），读出来即可：

```bash
# 快看：容器名 + image tag
podman ps --format 'table {{.Names}}\t{{.Image}}'

# 准：从 label 读 git tag / commit / 构建时间
podman inspect agent-skill-platform \
  --format '{{index .Labels "org.opencontainers.image.version"}} {{index .Labels "org.opencontainers.image.revision"}} {{index .Labels "org.opencontainers.image.created"}}'
# 输出: v1.2.3 6ea7dd5... 2026-05-23T03:32:00Z

# image 是 :latest 时，对账 GHCR 上具体哪个 tag —— 取 digest 反查
podman inspect agent-skill-platform --format '{{.ImageDigest}}'
# 输出: sha256:abc123...
# 然后翻 https://github.com/orgs/YS-Insight/packages 找匹配 digest 的 tag
```

本地 dev build 没传 `--build-arg` 时 `version=dev` / `revision=unknown` —— 这就是"是 CI 镜像还是本地手搓"的判据。

---

## 1. 白名单（更新频率最高）

### 1.1 当前清单

| 目标 | 用途 | 来源 |
|---------|------|-----|
| `api.anthropic.com` | 主 LLM | `claude-agent-sdk` bundled CLI |
| `api.minimaxi.com` | 备用摘要模型（`SUMMARY_MODEL=minimax` 时）| `src/api/chat/summary.py` |
| `dashscope.aliyuncs.com` | 阿里百炼联网搜索后端 | `src/mcp_servers/online_search.py` |
| `host.containers.internal:9000` | YS 知识库（同宿主机部署）| `src/mcp_servers/knowledge_qa.py`，`.env: YSINSIGHT_KNOWLEDGE_QA_URL` |

> **注**：`online_search.py` 还实现了 `www.bing.com` 作为 dashscope 失败时的 fallback；当前 `deploy/squid.conf` 中已注释（attack surface trade-off）。需要恢复 fallback resilience → 取消那行注释 + 在本表追加一行。

> **切换 model provider**（改 `ANTHROPIC_BASE_URL` 指向新 host，如 anthropic → kimi / minimax / 自建 gateway）**必须**同步把新 host 加进 `public_whitelist`，否则 SDK 调用会被 squid 静默拒绝，返回的 HTML 错误体会通过 `ResultMessage.result` 走到 client（已有 `security.upstream_errors.classify_upstream_error` 做出口保护，把 squid 签名替换成安全文案 + 进 audit，但**不是修复手段**——根因仍是 squid 没放行）。流程同 §1.2。
>
> `scripts/server_load_and_run.sh` 的 egress 自检会读 `.env` 里 `ANTHROPIC_BASE_URL` 决定探什么 host，所以**忘加白名单 → 部署脚本直接 `exit 1`**，不需要手动再跑别的命令。失败时输出会带 `${URL} unreachable — check deploy/squid.conf` 提示。

### 1.2 加一个新域名

1. 编辑 `deploy/squid.conf`，在 `public_whitelist` 段追加：

   ```
   acl public_whitelist dstdomain your-new-host.example
   ```

   **必须精确匹配**——别用通配 `.example.com`，typo-squat（`example.com.evil.example`）后缀匹配会命中。

2. 在本文 §1.1 表格追加一行（来源列要指向具体的源文件）。
3. 走 [§2 完整部署](#2-完整部署流程) 即可，conf hash 变化会自动触发 squid 重启。

### 1.3 加一个新的宿主机端口

如果新的宿主机服务监听非 9000 端口：

1. `deploy/squid.conf` 的 `Safe_ports` 加上新端口
2. 把 `acl host_port_9000 port 9000` 改成 `acl host_ports port 9000 NEW`（注意 ACL 名换了的话，下面 `http_access allow host_internal host_ports` 也要同步）

---

## 2. 完整部署流程

```bash
# === 本地 ===
./scripts/local_build_upload.sh
# 这一步会 buildx + scp 镜像 + scp deploy/squid.conf 到服务器

# === 服务器 ===
ssh ${REMOTE_HOST}
cd ${REMOTE_DIR}
bash ./server_load_and_run.sh
```

`server_load_and_run.sh` 自动跑：

1. Squid：`conf hash` 没变就复用；变了才 `rm -f` + 重启
2. App：tear down 旧容器，重启接代理
3. Health check：`/health` 必须 200
4. Egress 自检：
   - `https://api.anthropic.com` 非 000（白名单 CONNECT 通）
   - `http://example.com` 必须 403（非白名单被 squid 拒）

任一失败 → `exit 1`，最后会自动 dump `podman logs --tail 30 skill-squid` 给你排查。

成功标志（末尾输出）：

```
whitelist (https://api.anthropic.com): HTTP 403   (expect non-000)
blocked   (http://example.com):        HTTP 403   (expect 403)
Egress proxy:        PASS
```

> whitelist 那行的具体状态码取决于 anthropic 对未鉴权探针的反应（实测 2026-05 是 403，过去见过 401、404）。任何非 000 都算 PASS——能拿到 HTTP 层响应就说明 CONNECT tunneling 整链路通了。

---

## 3. 自检失败：症状 → 原因 → 排查

| 自检失败现象 | 可能原因 | 排查命令 |
|---|---|---|
| `whitelist HTTP 000` | squid 没起来 / app→squid TCP 不通 / TLS 握手超时（极少；调大 `--max-time`/`timeout` 重试） | `podman ps --filter name=skill-squid` + `podman logs skill-squid` + `podman exec agent-skill-platform getent hosts skill-squid` |
| `blocked HTTP 000` | app 没走 proxy（HTTPS_PROXY 没生效，比如某个 HTTP client 不读 env） | `podman exec agent-skill-platform env \| grep -i proxy`，再看 app 用的 HTTP client 是否尊重 env |
| `blocked HTTP 200` | squid ACL 顺序错了 / 没 `deny all` 兜底 | `podman exec skill-squid cat /etc/squid/squid.conf` |
| 白名单域名应通但拿到 `HTTP 4xx`（且非 401/403） | 域名拼写错了 / squid.conf 没更新 / 上游真的返回 4xx | `podman exec skill-squid grep dstdomain /etc/squid/squid.conf` + `podman logs --tail 5 skill-squid`（看 TCP_DENIED 还是 TCP_TUNNEL）|
| Health check FAIL | app 启动失败 | `podman logs --tail 80 agent-skill-platform` |

---

## 4. 回滚 / 逃生口

两类回滚场景：**版本回滚**（新 tag 上线后行为异常，退回前一个 tag）vs **架构逃生口**（squid 路径本身崩了）。优先用前者。

### 4.1 版本回滚（回上一个 GHCR tag）

```bash
ssh ${REMOTE_HOST}
cd ${REMOTE_DIR}
VERSION=v1.2.2 bash ./scripts/server_deploy.sh
```

`server_deploy.sh` 会 `podman pull ghcr.io/.../agent-skill-platform:v1.2.2` 替换容器，并保留 squid + 现网拓扑（白名单不动）。`.env` 也不动 —— 如果回滚那个版本需要不同 env，先改 `.env` 再跑。

挑 tag 用 `git tag --sort=-creatordate | head` 看最近的版本，或者翻 GHCR Packages 页 (`https://github.com/orgs/YS-Insight/packages`) 找已发布的 tag。

如果 GHCR pull 慢/不通 → fallback 到 tar 路径：本地 `git checkout v1.2.2 && ./scripts/local_build_upload.sh`，服务器 `bash ./server_load_and_run.sh`。

### 4.2 紧急逃生口（绕过 squid）

如果 squid 路径出问题需要紧急回滚到旧架构：

```bash
SKIP_EGRESS_PROXY=1 bash ./server_load_and_run.sh
```

效果：app 重新挂回 podman 默认网络 + `--add-host`，直接出公网，不经 squid。squid 容器保留不动。

**仅用作紧急回滚**——切回之后 in-band 防御缺位，攻击面回到 squid 上线之前的状态。问题修好后立刻：

```bash
unset SKIP_EGRESS_PROXY
bash ./server_load_and_run.sh
```

---

## 5. 升级 squid 镜像（digest pin）

`server_load_and_run.sh` 把 `SQUID_IMAGE` 固定到了具体的 manifest list digest，**不会被动 follow `:latest`**——这是有意的：CVE / patch 升级时机由 ops 决定，不被 Docker Hub 哪天偷偷换 tag 牵着走。

升级步骤：

```bash
# 1. 本地拉一次 latest，拿到新 digest（任何 arch 都行，manifest list digest 跨平台 portable）
docker pull ubuntu/squid:latest
docker inspect ubuntu/squid:latest --format '{{ index .RepoDigests 0 }}'
# 输出: ubuntu/squid@sha256:NEW_DIGEST

# 2. 编辑 scripts/server_load_and_run.sh 的 SQUID_IMAGE 默认值
#    把旧 sha256:... 替换成新的

# 3. 上传 + 重新部署
./scripts/local_build_upload.sh
ssh ${REMOTE_HOST} bash ${REMOTE_DIR}/server_load_and_run.sh
# 注意：digest 变化等同于 conf hash 变化的效果——squid 容器会被 rm -f 后重启
```

**紧急 CVE 临时绕过**（不修改脚本，单次 override）：

```bash
SQUID_IMAGE='docker.io/ubuntu/squid@sha256:HOTFIX_DIGEST' \
  bash ${REMOTE_DIR}/server_load_and_run.sh
```

事后必须把修复 digest 写回脚本——否则下次部署又回到旧版本。

---

## 6. 手动验证（不依赖 server_load_and_run.sh 的自检）

需要 debug 时直接在服务器跑（全部以 `platform` 用户执行，rootless podman）。app 镜像是 `python:3.12-slim`，**不带 curl/nc/ping**，所有容器内探测都用 `python3` + stdlib：

```bash
# 1. squid 在不在跑
podman ps --filter name=skill-squid

# 2. app 容器的网络挂载（最硬的"是否走代理路径"判据——比 env 强，因为
#    env 是可设但可被代码忽略，network 是 podman 视角的事实）
podman inspect agent-skill-platform --format '{{.NetworkSettings.Networks}}'
# 默认模式期望: map[skill-app-net:0x...]                       ← 只挂 internal 网络
# SKIP_EGRESS_PROXY=1 时期望: map[podman:0x...]                ← 退化到默认 podman 桥接

# 3. app 容器环境变量是否注入
podman exec agent-skill-platform env | grep -iE 'proxy'
# 期望 HTTP_PROXY / HTTPS_PROXY = http://skill-squid:3128

# 4. 白名单 / 非白名单 / 内网兜底（探针用 python urllib，自动读 HTTP_PROXY env）。
#    timeout=8 跟 server_load_and_run.sh 自检对齐——TLS 握手经 squid 偶尔需要
#    5s 以上，timeout=5 会偶发 URLError。
PROBE='import urllib.request, urllib.error, sys
try:
    r = urllib.request.urlopen(sys.argv[1], timeout=8)
    print("HTTP", r.status)
except urllib.error.HTTPError as e:
    print("HTTP", e.code)              # squid 拒绝 HTTP / 上游返回非 2xx 都走这条
except Exception as e:
    print("000", type(e).__name__)     # TCP / CONNECT / TLS / DNS 失败统一映射 000
'
podman exec agent-skill-platform python3 -c "$PROBE" "https://api.anthropic.com/v1/"
# 期望: 非 000（拿到任何 HTTP 状态码都说明 CONNECT tunneling 通了；anthropic 没鉴权
# 时返回 401/403 都正常）

podman exec agent-skill-platform python3 -c "$PROBE" "http://example.com/"
# 期望: HTTP 403（squid in-band 拒绝非白名单 GET）

podman exec agent-skill-platform python3 -c "$PROBE" "http://169.254.169.254/"
# 期望: HTTP 403（云元数据 endpoint。app 走 HTTP_PROXY → squid 收到 GET，
# 不在 public_whitelist → http_access deny all → in-band 403。即便有 SSRF 也
# 出不了 squid 这道关）

# 5. squid log
podman logs --tail 20 skill-squid
# TCP_TUNNEL/200 = 白名单 CONNECT 通；TCP_DENIED/403 = 非白名单被拒；其他 ERR_* = 上游异常

# 6. 内核视角的路由表（终极事实）
podman exec agent-skill-platform python3 -c 'print(open("/proc/net/route").read())'
# 等价于 ip route。十六进制小端 + bitmask 字段——0000590A=10.89.0.0,
# 00FFFFFF=255.255.255.0, Flags 0001=U（本地直连，没 gateway）。netavark 的
# --internal 网络只写一行本地路由，没 default —— 跟 CNI 3.4.4 时代的行为不同。
# 默认模式期望: 只有 10.89.0.0/24 一行
# SKIP_EGRESS_PROXY=1 时: 多一行 default via 10.88.0.1（普通 podman 桥接出外网）

# 7. 容器名解析（netavark + aardvark-dns 提供）
podman exec agent-skill-platform getent hosts skill-squid
# 期望: 10.89.0.x  skill-squid.dns.podman   ← FQDN 是 aardvark 的命名习惯

# 8. 负载快照在跑 + 按 skill 归并是否正确（每 LOAD_SNAPSHOT_INTERVAL_S 秒一行，默认 60s）
podman exec agent-skill-platform sh -c "grep '\[load-snapshot\] ' logs/agent.log | tail -3"
# 期望: 至少一行全局快照（http=/cli_pool=/turns= 等字段齐全）

# 跑过至少一次带 KB/搜索的请求后，确认 per-skill 行的 skill 是真实 id 而非 unknown。
# kb=/search= 的 skill 归并依赖 MCP 工具回调里 current_session() contextvar 能拿到
# 请求的 session——若这里大面积显示 skill=unknown（且确有 KB/搜索流量），说明 contextvar
# 没传播到工具回调，需排查（gauge 仍全局可用，只是 per-skill 维度退化）。
podman exec agent-skill-platform sh -c "grep '\[load-snapshot-skill\]' logs/agent.log | grep -E 'kb=[1-9]|search=[1-9]' | tail -5"
# 期望: skill= 是 datavibe-orchestrator / ysinsight-* 等真实 id，不是 unknown
```

---

## 7. 常见坑

1. **改 `squid.conf` 必须重新走 `local_build_upload.sh`**——它通过 scp 到服务器，再由 `server_load_and_run.sh` 的 hash 比对触发重启。不能在服务器直接改文件——下次部署会被覆盖。
2. **dev / CI 不走 squid**——本地 `uvicorn` 是直连公网；只有 `server_load_and_run.sh` 链路上才有白名单。生产上线前必须在 staging 完整跑一次。
3. **白名单按域名精确匹配**：当前 `dstdomain api.anthropic.com` 不含子域。若上游某天改走 `console.anthropic.com` 类子域，需要显式列子域，或换成 `.anthropic.com` 通配（dstdomain 是后缀匹配，前导点是安全的）。**别用 `anthropic.com` 这种无点形式**——会被 typo-squat。
4. **`SKIP_EGRESS_PROXY=1` 切回去后立刻切回来**——别在生产留着这个 env 不管。

---

## 配置参考

操作员关心的 env 列在这里。完整字段（含调试 / 价格 / 模型 token 等深度调优）见 `.env.example` 与 `src/config.py` / `src/api/middleware.py`。

### 必填（缺会被 `STRICT_PRODUCTION_CHECK=1` 启动期拦下）

| 变量 | 说明 |
|------|------|
| `API_AUTH_TOKEN` | `/api/v1/*` 的 Bearer token；`/health` 不要 |
| `CORS_ALLOWED_ORIGINS` | 逗号分隔；**不接受 `*`** |
| `ANTHROPIC_API_KEY` 或 `ANTHROPIC_AUTH_TOKEN` | LLM 凭据；后者用于自建/兼容 gateway |
| `STRICT_PRODUCTION_CHECK` | `1` 时启动期校验上面两项；生产强烈建议开 |

### LLM / 模型路由

| 变量 | 默认 | 说明 |
|------|------|------|
| `ANTHROPIC_BASE_URL` | — | 改 host 必须同步加 `deploy/squid.conf` 白名单 |
| `SUMMARY_MODEL` | — | clean summary 模型；空时复用主模型 |
| `SUMMARY_ENABLED` | `true` | 关掉就不跑 clean summary |
| `FALLBACK_MODEL` | — | 主模型失败时降级；空表示不降级 |
| `ENABLE_THINKING` | `adaptive` | `off` / `always` / `adaptive` |
| `ENABLE_THINKING_BUDGET` | `10000` | thinking token 上限 |

### 工具后端

| 变量 | 说明 |
|------|------|
| `DASHSCOPE_API_KEY` | 阿里百炼联网搜索；空则 `online_search` 不可用 |
| `ONLINE_SEARCH_BING_FALLBACK` | `true` 时 dashscope 失败回退 Bing（需 `www.bing.com` 在白名单） |
| `YSINSIGHT_KNOWLEDGE_QA_URL` / `_TOKEN` | YS 知识库 MCP；URL 必须在白名单 |
| `YSINSIGHT_KNOWLEDGE_QA_TIMEOUT` | KB 单次查询超时；默认 600s |

### 并发 / 限流 / 超时

| 变量 | 默认 | 说明 |
|------|------|------|
| `API_GLOBAL_CONCURRENCY` | `64` | 进程内并发上限（跨 session 的请求级）；超过 429 + `Retry-After` |
| `API_MAX_BODY_BYTES` | `1048576` | 请求体上限；超 413 |
| `API_QUEUE_RETRY_AFTER` | `30` | 429 返回的 `Retry-After` 秒数 |
| `RATE_LIMIT_STORAGE_URL` | — | redis URL；空则进程内（重启清零） |
| `MAX_TURNS` | `150` | 单 session 累计 turn 上限；resume 不重置 |
| `TOOL_DISPATCH_MAX_BATCH` | `16` | 单条 message 内并发工具调用的建议上限（prompt 建议值，非硬限）；天花板是 Anthropic 侧 rate limit / 输出 token，不是本后端 |
| `KB_MAX_PARALLEL` | `8` | KB 独立主题并行查询的建议上限（prompt 建议值）；直接压 KB 上游，按后端余量调 |
| `SEARCH_AGENT_THRESHOLD` | `10` | online_search 超过该 query 数改用 Agent 子代理（prompt 建议值） |
| `REQUEST_TIMEOUT_SECONDS` | `1800` | per-message idle timeout |
| `TOOL_RUNTIME_CEILING_SECONDS` | `3600` | 单工具调用最长执行时长 |
| `SESSION_TTL_HOURS` | `24` | session 过期；后台清理 |

### 日志 / 审计

| 变量 | 默认 | 说明 |
|------|------|------|
| `LOG_LEVEL` | `INFO` | root logger 级别 |
| `LOG_DIR` | — | `agent.log` / `agent_audit.log` 输出目录；空则只 stdout |
| `AUDIT_LOG_BACKUP_DAYS` | `365` | audit log 保留天数 |
| `LOAD_SNAPSHOT_INTERVAL_S` | `60` | 周期 `[load-snapshot]` 负载快照间隔；调小抓更细尖峰、日志行更密。容量规划 grep 见 `93.logging.md §5` |
| `UVICORN_RELOAD` | `false` | 生产保持 `false` |
