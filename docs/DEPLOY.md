# 部署建议

部署侧的安全 / 网络约束。代码层的安全机制在 `CLAUDE.md` "Security" 段，本文只覆盖**部署 ops 必须做的事**。

---

## 1. 出口流量管控（egress allowlist）

### 1.1 项目代码做了什么 / 没做什么

代码层的 `hook_block_ssrf`（`src/security/guard.py`）是**黑名单制**：

| 目标 | hook 行为 |
|------|----------|
| 内网 IP（RFC 1918 / loopback / link-local / multicast / unspecified / reserved） | ❌ deny |
| 已知容器 / 元数据 hostname（`localhost` / GCP IMDS / Docker / k8s service DNS） | ❌ deny |
| 任意公网 IP / 公网 hostname | ✅ allow（**不查 DNS、不验证域名归属**） |
| 平台自身的 Python httpx 调用（`api/chat/summary.py`、`mcp_servers/online_search.py`） | hook **完全看不到**——只跑在 LLM 工具调用前，内部 HTTP 走自己的路 |

**结论**：

- 防 LLM 被诱导打内网（SSRF / 元数据服务窃取）—— **代码已挡死**。
- 防 LLM 联网时只能去白名单域名（反 exfil） —— **代码不管**，部署层做。
- 防 DNS rebinding（公网域名解析到 `10.x.x.x`）—— **代码挡不住**（不解析 DNS），部署层兜底。

### 1.2 业务实际需要的出口（最小白名单）

| 目标域名 | 用途 | 来源 |
|---------|------|-----|
| `api.anthropic.com` | 主 LLM | `claude-agent-sdk` |
| `${ANTHROPIC_BASE_URL 域名}` | 自定义 LLM 网关（如果用） | env var |
| `api.minimaxi.com` | 备用摘要模型（`SUMMARY_MODEL` 走 minimax 时） | `api/chat/summary.py` |
| `dashscope.aliyuncs.com` | 阿里百炼联网搜索后端 | `mcp_servers/online_search.py` |
| `www.bing.com` | 联网搜索 fallback（百炼解析失败时降级） | `mcp_servers/online_search.py` |
| `${YSINSIGHT_KNOWLEDGE_QA_URL 域名}` | YS 知识库 skill（如果安装该 skill） | skill `scripts/knowledge_qa.py` |

未来加新 skill 如果发起 HTTP 请求（比如 Python 子进程里 `import httpx`），**bash policy 拦不住、SSRF hook 看不见**——只能靠出口防火墙。新增 skill 时按需加进白名单。

### 1.3 推荐姿势：Egress proxy（Squid）

应用层代理是最稳的方案——能看到 SNI / Host header，能挡 DNS rebinding，配置按域名而不是 IP（IP 段会变）。

`docker-compose.yml` 片段：

```yaml
services:
  squid:
    image: ubuntu/squid:latest
    volumes:
      - ./deploy/squid.conf:/etc/squid/squid.conf:ro
    networks: [egress]

  agent-skill-platform:
    build: .
    environment:
      HTTP_PROXY: http://squid:3128
      HTTPS_PROXY: http://squid:3128
      NO_PROXY: localhost,127.0.0.1
    networks: [egress]
    depends_on: [squid]

networks:
  egress: {}
```

`deploy/squid.conf` 最小白名单：

```conf
acl SSL_ports port 443
acl Safe_ports port 80 443
acl CONNECT method CONNECT

acl whitelist dstdomain api.anthropic.com api.minimaxi.com
acl whitelist dstdomain dashscope.aliyuncs.com www.bing.com
acl whitelist dstdomain .your-ysinsight-domain.example  # 替换成你自己的域名

http_access deny !Safe_ports
http_access deny CONNECT !SSL_ports
http_access allow whitelist
http_access deny all

http_port 3128
```

> Anthropic SDK / httpx 都尊重 `HTTP_PROXY` / `HTTPS_PROXY` 环境变量，不需要改代码。

### 1.4 Kubernetes NetworkPolicy

NetworkPolicy 不支持按域名白名单（只能 CIDR / Pod selector），所以这层只解决**绝对不能进内网**，按域名管还是得叠加 1.3 的 squid 或 Istio egress gateway。

```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: agent-skill-platform-egress
spec:
  podSelector:
    matchLabels: { app: agent-skill-platform }
  policyTypes: [Egress]
  egress:
    # DNS 必须开（否则啥也访问不了）—— 但只准 kube-dns
    - to:
        - namespaceSelector: { matchLabels: { kubernetes.io/metadata.name: kube-system } }
          podSelector: { matchLabels: { k8s-app: kube-dns } }
      ports:
        - { protocol: UDP, port: 53 }
    # 业务出口：拒绝所有 RFC 1918 / 元数据段
    - to:
        - ipBlock:
            cidr: 0.0.0.0/0
            except:
              - 10.0.0.0/8
              - 172.16.0.0/12
              - 192.168.0.0/16
              - 169.254.0.0/16
              - 127.0.0.0/8
      ports:
        - { protocol: TCP, port: 443 }
```

### 1.5 裸机 / VM iptables 兜底

不上容器 / 不上代理时，最低限度：

```bash
# 假设业务进程 uid=2000
APP_UID=2000

# 1. 内网全 deny（防 SSRF / 元数据服务）
iptables -A OUTPUT -m owner --uid-owner $APP_UID \
  -d 10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,169.254.0.0/16,127.0.0.0/8 \
  -j REJECT

# 2. DNS 只准走可信解析器
iptables -A OUTPUT -m owner --uid-owner $APP_UID -p udp --dport 53 -d 8.8.8.8 -j ACCEPT
iptables -A OUTPUT -m owner --uid-owner $APP_UID -p udp --dport 53 -j REJECT

# 3. 公网 80 / 443 走 squid（IP 替换成实际值）
iptables -A OUTPUT -m owner --uid-owner $APP_UID -p tcp --dport 443 -d <SQUID_IP> -j ACCEPT
iptables -A OUTPUT -m owner --uid-owner $APP_UID -p tcp --dport 443 -j REJECT
iptables -A OUTPUT -m owner --uid-owner $APP_UID -p tcp --dport 80  -j REJECT
```

注意 iptables 看到的是 IP 不是域名，按域名管必须叠加 squid。

### 1.6 验证

部署完跑一次冒烟，确认白名单是否如预期：

```bash
# 这条应该 200（公网 + 白名单）
curl -x http://squid:3128 https://api.anthropic.com/v1/health

# 这条应该 403 (未白名单)
curl -x http://squid:3128 https://example.com/

# 这条应该 connection refused（直连内网）
curl --connect-timeout 3 http://169.254.169.254/latest/meta-data/
```

---

## 2. 常见坑

1. **HTTPS 不让 L4 防火墙看清目标**——iptables 只看到 IP，按域名管必须在应用层做（squid / Envoy / Istio）。
2. **DNS 不限制 = 白配**——攻击者把恶意域名 A 记录指到 `10.0.0.5`，DNS 一返回应用就直连内网。要么绑定可信 resolver，要么靠 L3 拒绝 RFC 1918（项目目前的姿势，依赖部署层）。
3. **dev / CI 跑 `RUN_INTEGRATION=1` 时没有 L3 隔离**——集成测试会真的访问外网，确认 dev 机不暴露内网服务（特别是 `169.254.169.254`）。生产路径之前先确认出口规则已就位。
4. **Anthropic SDK 旧版可能不读 `HTTPS_PROXY`**——验证一下 SDK 版本，`>=0.1.54` 走 `httpx.AsyncClient` 默认尊重 env。如有问题在 client 里显式传 `http_client=httpx.Client(proxy=...)`。
5. **白名单会随 skill 增加而变**——新增 skill 如果带 HTTP 调用脚本，**必须同步更新本文档 1.2 节** + 部署侧白名单。
