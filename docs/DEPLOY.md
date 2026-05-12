# 部署操作手册

单机 rootless podman 部署的操作指南。**为什么是这套设计 / 数据流 / 已知缺口** 见 [`DEPLOY-topology.md`](DEPLOY-topology.md)。

部署链路：

```
本地: scripts/local_build_upload.sh    （buildx + scp）
       │
       ▼
服务器: scripts/server_load_and_run.sh  （podman load + 启 squid + 启 app + 自检）
```

`squid` 是 egress proxy，强制所有出网走白名单——所以**新增 skill 带 HTTP 调用时，必须先更新白名单，否则部署后该调用会被静默拒绝（squid 返回 403）**。

---

## 服务器前置（首次部署）

第一次给一台 **Ubuntu 22.04 + rootless podman** 的服务器部署，先确认两件事，否则首跑 `server_load_and_run.sh` 会在拉 squid 镜像或起容器时卡住。

### docker.io 可达（拉 squid 镜像）

`server_load_and_run.sh` 会 `podman pull docker.io/ubuntu/squid@sha256:...`。如果服务器到 `docker.io` 不通（典型症状：`dial tcp ...:443: i/o timeout`），配一个镜像源——镜像源会回源 docker.io 抓同一份内容，digest pin **不破**（digest 是内容哈希，镜像源服务的内容一致，digest 就一致）：

```bash
mkdir -p ~/.config/containers
cat > ~/.config/containers/registries.conf <<'EOF'
unqualified-search-registries = ["docker.io"]

[[registry]]
prefix = "docker.io"
location = "docker.io"

[[registry.mirror]]
location = "docker.m.daocloud.io"
EOF
```

可换的镜像源（任选其一，写在 `[[registry.mirror]].location` 里）：

| 镜像源 | URL |
|---|---|
| DaoCloud | `docker.m.daocloud.io` |
| dockerproxy.cn | `dockerproxy.cn` |
| docker.1ms.run | `docker.1ms.run` |
| 中科院软件所 | `mirror.iscas.ac.cn` |

如果你不信任公共镜像源（怕中间人、怕镜像源跑路），改走"本机 skopeo 拉成 OCI 归档 → scp → server skopeo 灌入存储"——OCI 归档保留 manifest digest，digest pin 仍然成立；`docker save | docker load` 不保留 digest，不能走那条路。

### podman 版本要求：≥ 4.0（必须）

**Ubuntu 22.04 默认的 podman 3.4.4 跑不起来**。这个组合上累计有 5 处不兼容（`podman rm -t` 不识别、`--tmpfs uid=` 拒绝、CNI conflist 版本错位、`--internal` 网络拒绝 dnsname plugin、`podman run` 多 `--network` 只认最后一个），更致命的是 rootless 多容器自建 CNI 网络依赖一个叫 `rootless-cni-infra` 的辅助容器，**它的镜像（`quay.io/libpod/rootless-cni-infra:3`）已经从 quay.io 退役**——导致 podman 静默退化到每容器独立 slirp4netns，inter-container 流量根本不通。这条没法 workaround，必须升级。

#### 升级到 podman 4.x（Kubic libcontainers unstable repo）

OBS unstable repo 维护 Ubuntu 22.04 的 podman 4.x + netavark + aardvark-dns。"unstable" 是 OBS 命名习惯（= latest），不是字面意义的不稳定：

```bash
# 1. 加 repo
sudo mkdir -p /etc/apt/keyrings
curl -fsSL https://download.opensuse.org/repositories/devel:/kubic:/libcontainers:/unstable/xUbuntu_22.04/Release.key \
  | sudo gpg --dearmor -o /etc/apt/keyrings/devel_kubic_libcontainers_unstable.gpg
echo "deb [signed-by=/etc/apt/keyrings/devel_kubic_libcontainers_unstable.gpg] https://download.opensuse.org/repositories/devel:/kubic:/libcontainers:/unstable/xUbuntu_22.04/ /" \
  | sudo tee /etc/apt/sources.list.d/devel-kubic-libcontainers-unstable.list

# 2. apt update + 升级 podman / 装 netavark / aardvark-dns
sudo apt update
sudo apt install -y podman netavark aardvark-dns

# 3. 切 network backend 到 netavark（runtime 用户的 containers.conf；这里假设是 ``platform``）
sudo -iu platform bash -c '
  mkdir -p ~/.config/containers
  printf "\n[network]\nnetwork_backend = \"netavark\"\n" >> ~/.config/containers/containers.conf
'

# 4. 清掉 CNI 时代的容器 / 网络 / 镜像残留（reset 会清掉所有 image / container / volume，所以要重新 podman load）
sudo -iu platform bash -c 'yes | podman system reset'

# 5. 重新走部署链路：local_build_upload.sh + server_load_and_run.sh
```

升级后会拿到 podman 4.6.2 + netavark 1.3.0 + aardvark-dns 1.6.0（截至 2026-05），容器名 DNS、`--internal` 网络多容器互通、`--cap-drop=ALL` + `--user proxy` 严格 hardening 全部原生工作。

> **Ubuntu 24.04 默认就带 podman 4.9.x**——新部署的服务器优先选 24.04，省掉这一步。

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
whitelist (https://api.anthropic.com): HTTP 401   (expect non-000)
blocked   (http://example.com):        HTTP 403   (expect 403)
Egress proxy:        PASS
```

---

## 3. 自检失败：症状 → 原因 → 排查

| 自检失败现象 | 可能原因 | 排查命令 |
|---|---|---|
| `whitelist HTTP 000` | squid 没起来 / 网络没拉通 | `podman ps --filter name=skill-squid` `podman logs skill-squid` |
| `whitelist HTTP 403` | 域名拼写错了 / squid.conf 没更新 | `podman exec skill-squid grep dstdomain /etc/squid/squid.conf` |
| `blocked HTTP 000` | app 没走 proxy（HTTPS_PROXY 没生效） | `podman exec agent-skill-platform env \| grep -i proxy` |
| `blocked HTTP 200` | squid ACL 顺序错了 / 没 `deny all` | `podman exec skill-squid cat /etc/squid/squid.conf` |
| Health check FAIL | app 启动失败 | `podman logs --tail 80 agent-skill-platform` |

---

## 4. 回滚 / 逃生口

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

需要 debug 时直接在服务器跑：

```bash
# 1. squid 在不在跑
podman ps --filter name=skill-squid

# 2. app 容器的网络挂载（最硬的"是否走代理路径"判据——比 env 强，因为
#    env 是可设但可被代码忽略，network 是 podman 视角的事实）
podman inspect agent-skill-platform --format '{{.NetworkSettings.Networks}}'
# 新路径期望: map[skill-app-net:{...}]                    ← 只挂 internal 网络
# 老路径期望: map[podman:{...}]                           ← SKIP_EGRESS_PROXY=1 时

# 3. app 容器环境变量是否注入
podman exec agent-skill-platform env | grep -i proxy
# 期望 HTTP_PROXY / HTTPS_PROXY = http://skill-squid:3128

# 4. 白名单 / 非白名单 / 内网兜底
podman exec agent-skill-platform curl -sS -o /dev/null -w 'HTTP %{http_code}\n' \
  https://api.anthropic.com/v1/        # 期望 非 000
podman exec agent-skill-platform curl -sS -o /dev/null -w 'HTTP %{http_code}\n' \
  http://example.com/                  # 期望 HTTP 403
podman exec agent-skill-platform curl --max-time 3 -sS -o /dev/null -w 'HTTP %{http_code}\n' \
  http://169.254.169.254/              # 期望 HTTP 000（DNS+路由双重失败）

# 5. squid log
podman logs --tail 20 skill-squid
# TCP_TUNNEL/200 = 白名单 CONNECT 通；TCP_DENIED/403 = 非白名单被拒

# 6. 内核视角的路由表（终极事实）
podman exec agent-skill-platform ip route
# 新路径期望: 只有 "10.89.0.0/16 dev eth0 ..." 一行，没有 default
# 老路径期望: 第一行是 "default via 10.88.0.1 dev eth0"
```

---

## 7. 常见坑

1. **改 `squid.conf` 必须重新走 `local_build_upload.sh`**——它通过 scp 到服务器，再由 `server_load_and_run.sh` 的 hash 比对触发重启。不能在服务器直接改文件——下次部署会被覆盖。
2. **dev / CI 不走 squid**——本地 `uvicorn` 是直连公网；只有 `server_load_and_run.sh` 链路上才有白名单。生产上线前必须在 staging 完整跑一次。
3. **白名单按域名精确匹配**：当前 `dstdomain api.anthropic.com` 不含子域。若上游某天改走 `console.anthropic.com` 类子域，需要显式列子域，或换成 `.anthropic.com` 通配（dstdomain 是后缀匹配，前导点是安全的）。**别用 `anthropic.com` 这种无点形式**——会被 typo-squat。
4. **`SKIP_EGRESS_PROXY=1` 切回去后立刻切回来**——别在生产留着这个 env 不管。
