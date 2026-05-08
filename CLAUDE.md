# CLAUDE.md

Agent Skill Platform 的行为准则 + 安全约束。详细说明见 `docs/`。

## 行为准则

详细版见 `.claude/behavior-guidelines.md`。核心原则：

1. **Think Before Coding** — 不假设，有歧义先问清楚再动手
2. **Simplicity First** — 最小代码解决问题，不做 speculative 抽象
3. **Surgical Changes** — 只改必须改的；自己产生的 orphan 自己清理
4. **Goal-Driven Execution** — 把任务翻译成可验证目标，多步任务列出 `step → verify` 计划

## Security（阻断，不询问）

阻断类（`_safe_blocking` 包装：异常 → fail-closed deny）：

- `permission_mode=dontAsk` + `allowed_tools` — 白名单外工具静默拒绝
- `make_hook_bash_policy(workspace)` — `bashlex` 解析每条 Bash，argv[0] 走 `BASH_EXECUTABLE_ALLOWLIST`/`DENYLIST`；写入目标 + argv 路径参数必须在 session workspace 内；命令长度上限
- `make_hook_protect_writes(workspace)` — Write/Edit 的 `file_path` realpath 后必须在 workspace 内（防 `..` 穿越 + symlink 逃逸）
- `hook_protect_sensitive_files` — 阻止 Read 访问 `.env`、`~/.ssh/`、`/etc/` 等
- `hook_block_ssrf` — 阻止 WebFetch 访问内网地址
- `max_turns=50` — 防止无限循环

观察告警类（`_safe_observation` 包装：异常 → fail-soft，记 audit）：

- `hook_scan_tool_response` — PostToolUse 扫描 WebFetch/WebSearch/MCP 返回内容；命中 `INJECTION_KEYWORDS_REJECT` 则注入 `additionalContext` 告知 LLM 视其为不可信资料 + `systemMessage` 通知用户
- `hook_detect_injection` — 用户 prompt 关键词扫描
- `sanitize_text()` — 输出路径清洗，覆盖 `repo_root/`、`/Users/<u>/`、`/home/<u>/`、`~/`、`/etc/`、`/var/`、`/private/`、容器内 `/app/`
- 全部工具调用写入 `logs/agent_audit.log`；Stop hook 会话结束记录

> Bash policy / Write 保护是 per-session factory（绑定 `cwd_override` = `results/<session_id>/workspace`）。模块级 hook 拿不到 workspace 路径，无法做包含校验。

## Agent skills

### Issue tracker

Issues tracked as local markdown under `.scratch/`. See `docs/agents/issue-tracker.md`.

### Triage labels

Canonical triage labels used as-is. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context repo — one `CONTEXT.md` at repo root + `docs/adr/` for architectural decisions. See `docs/agents/domain.md`.


**修改 `src/` 文件后，必须同步更新以下内容（无需用户提醒）。**

### 代码文件 → 文档映射表

> 历史的 `07.architecture.md` 和 `08.implementation-reference.md` 已于 2026-05 下线（见 `docs/01.index.md` v1.1）。架构与实现细节相关条目重定向到 05/03 或源码自身的 docstring。

| 代码文件 | 必读文档 | 更新触发条件 |
|----------|----------|-------------|
| `src/api/main.py` | `docs/06.api-integration-guide.md`（第 6 节端点速查）| 新增/删除端点；修改请求/响应模型；修改 CORS/lifespan 行为 |
| `src/api/runner.py` | `docs/05.api-runtime-protocol.md`（§8.2 SDK Client 生命周期）、`docs/06.api-integration-guide.md` | CSIP 行为变化；资源注册逻辑变化；session 生命周期变化；client 池策略变化 |
| `src/api/inflight.py` / `src/api/routes/sessions.py` | `docs/06.api-integration-guide.md`（§7.5 并发请求行为） | per-session in-flight 注册表语义变化；/chat /continue 并发处理（attach / 409 conflict）变化 |
| `src/api/models.py` | `docs/06.api-integration-guide.md` | 新增/修改字段；字段语义变化 |
| `src/api/chat.py` | `docs/05.api-runtime-protocol.md`（_collect_response / clean_summary 逻辑） | chat 消息处理逻辑变化 |
| `src/api/csip.py` | `docs/02.csip-protocol.md`、`docs/05.api-runtime-protocol.md` | CSIP 工具注册；状态验证规则；status/gate 枚举变化 |
| `src/api/session.py` | `docs/05.api-runtime-protocol.md`（§8 Session 生命周期） | session 存储逻辑变化；TTL 策略变化 |
| `src/api/resource.py` | `docs/05.api-runtime-protocol.md`（§6 资源注册） | 资源路径解析；registry 持久化；media_type 逻辑变化 |
| `src/api/results.py` | `docs/05.api-runtime-protocol.md`（§12.2 清理策略） | RESULTS_DIR / REGISTRY_FILE 路径；清理策略 |
| `src/config.py` | `docs/03.skill-execution-protocol.md`（§7.1 白名单 / §4.2 模型解析） | 工具白名单变化；MCP server 挂载变化；模型解析优先级变化 |
| `src/constants.py` | 源码 docstring（路径安全策略不再单独成文） | 路径安全策略变化 |
| `src/security/guard.py` / `src/security/bash_policy.py` / `src/security/constants.py` / `src/security/sanitize.py` | `docs/03.skill-execution-protocol.md`（§7.1 工具白名单 + §7.2 hook 列表 + §7.3 失败语义） | 新增 hook；可执行白名单/黑名单变化；workspace 校验逻辑变化；sanitize 前缀变化 |
| `src/mcp_servers/*.py` | `docs/03.skill-execution-protocol.md`（§8.1 MCP 注册） | 新增 MCP server |
| `src/generate_projects.py` | `docs/03.skill-execution-protocol.md`（§3 / §4） | 项目生成逻辑变化；metadata.toml 解析变化 |
| `project_sources/metadata.toml` | `docs/04.skill-integration-guide.md` | 项目注册变化；extra_prompt 行为变化 |
| `skills/workflow/`、`skills/tools/`、`skills/platform/` | `docs/04.skill-integration-guide.md`、`docs/02.csip-protocol.md` | 新增 skill；stage/gate 结构变化 |

### 新增文档归属规则

| 新增类型 | 归属位置 |
|----------|----------|
| 面向 Skill 作者的规范/教程 | `docs/04.skill-integration-guide.md` 扩展 或 新建 `docs/04.skill-*.md` |
| 面向前端/客户端的 API 说明 | `docs/06.api-integration-guide.md` |
| 面向平台内部实现的机制说明 | `docs/05.api-runtime-protocol.md`（运行时协议） 或 `docs/03.skill-execution-protocol.md`（skill 加载/安全） |
| 协议规范（跨 Skill 的约定） | `docs/02.csip-protocol.md` |
| 关键设计决策溯源 | `docs/99.design-rationale.md`（追加新章节） |

**禁止在文档中写绝对路径**，使用相对路径或环境变量占位符（如 `$RESULTS_DIR`）。

### 文档更新优先级

修改代码后，按以下顺序检查相关文档是否需要同步：

1. **协议层**（02.csip-protocol.md）变更 → 同步 05.api-runtime-protocol.md → 06.api-integration-guide.md
2. **工具机制**（03.skill-execution-protocol.md）变更 → 同步 04.skill-integration-guide.md
3. **API 模型**（models.py / main.py 端点）变更 → 同步 06.api-integration-guide.md 第 6 节端点速查
4. **运行时机制 / 模块协作**（runner_adapter / chat / resource / pool）变更 → 同步 05.api-runtime-protocol.md
5. **关键设计决策**（generate_projects 流程、session 命名、状态存储等）变更 → 追加章节到 99.design-rationale.md，并 cross-link 到受影响的协议文档
