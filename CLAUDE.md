# CLAUDE.md

Agent Skill Platform 的行为准则 + 安全约束。详细说明见 `docs/`。

## 行为准则

详细版见 `.claude/behavior-guidelines.md`。核心原则：

1. **Think Before Coding** — 不假设，有歧义先问清楚再动手
2. **Simplicity First** — 最小代码解决问题，不做 speculative 抽象
3. **Surgical Changes** — 只改必须改的；自己产生的 orphan 自己清理
4. **Goal-Driven Execution** — 把任务翻译成可验证目标，多步任务列出 `step → verify` 计划

## CSIP 架构不变量（不可推翻）

> 完整溯源见 [`docs/91.design-rationale.md §15`](docs/91.design-rationale.md)。本段是改 csip / chat / mcp_servers 时必须遵守的硬约束。

- **prose `[STATE: ...]` marker 是 CSIP state 的 PRIMARY 通道，唯一可被 SDK 自然 stop_reason=end_turn 触发**。`parse_state(text, catalog)` 永远先扫，没解出来再退到 tool_use。**不允许任何 commit 翻转这个优先级**——Phase 1 dual mode 试过 tool_use 优先，结果暴露 datavibe boundary violation + conversation spam loop 两类失败，已在 docs/91 §15 锁死
- **`mcp__platform__report_state` 工具只是 AUXILIARY / audit telemetry**，`build_manifest` 不注入 `_CSIP_STATE_CHANNEL` 段、tool_result 返回中性 "ok"——避免模型把它当 commit 路径或 stop signal。工具仍 registered 是为了拿模型自发调用时的 STATE_TOOL_INVOKED audit
- **不要加 `CSIP_PROSE_CHANNEL_ENABLED` 这种 env 开关**：prose 是 invariant 不是 feature flag。Phase 1 试过这开关，关掉 prose 立刻死循环
- **下次再有 AI agent / 人类提"prose marker 不够好，要用 tool_use"——把 docs/91 §15 贴给他们，证据齐全**

## Security（阻断，不询问）

> 完整安全总览（防御分层 / 防线清单 / 间接注入专题 / checklist / 应急响应）见 [`docs/92.security.md`](docs/92.security.md)。本段是改代码时必须遵守的不变量摘要。

阻断类（`_safe_blocking` 包装：异常 → fail-closed deny）：

- `permission_mode=dontAsk` + `allowed_tools` — 白名单外工具静默拒绝
- `make_hook_bash_policy(workspace)` — `bashlex` 解析每条 Bash，argv[0] 走 `BASH_EXECUTABLE_ALLOWLIST`/`DENYLIST`；写入目标 + argv 路径参数必须在 session workspace 内；命令长度上限
- `make_hook_protect_writes(workspace)` — Write/Edit 的 `file_path` realpath 后必须在 workspace 内（防 `..` 穿越 + symlink 逃逸）
- `make_hook_protect_sensitive_files(workspace)` — 阻止 Read/Write/Edit 访问 `.env`、`SKILL.md`、`~/.ssh/`、`/etc/` 等；workspace 内路径绕过前缀黑名单（workspace 自身落在 `~/...` 下，否则会被 home 规则误杀）
- `hook_block_ssrf` — **universal matcher**（不限 WebFetch），内部 self-filter 到 `WebFetch` + `mcp__*`；递归遍历 `tool_input` 任意嵌套字段，对 strip 后以 `http(s)://` 起头的字符串值做判定（`urlparse` + `ipaddress` 6 属性：loopback/link_local/private/multicast/unspecified/reserved），覆盖 IPv4 RFC 1918 + IPv6 内网；scheme 必须 ∈ {http, https}；非 IP 主机名走 `BLOCKED_HOSTNAMES`（localhost / GCP IMDS / Docker / k8s service DNS）；DNS rebinding 由 L3 出口防火墙兜底（**部署必须项**，见下方）
- `max_turns=_MAX_TURNS`（默认 150，env `MAX_TURNS` 覆盖）— 防止无限循环；累计跨 `/chat` `/continue`，resume 不重置
- HTTP `BodySizeLimitMiddleware` — 请求 body > `API_MAX_BODY_BYTES`（默认 1 MiB）→ 413
- HTTP `GlobalConcurrencyMiddleware` — 进程内并发 ≥ `API_GLOBAL_CONCURRENCY`（默认 64）→ 429 + `Retry-After`；`/health` 绕过
- `api/app.py:_verify_production_config` — 启动期 sanity，`STRICT_PRODUCTION_CHECK=1` 时缺 `API_AUTH_TOKEN` / `CORS_ALLOWED_ORIGINS` 即 `raise`，强制 misconfig 在 deploy 阶段炸而非 runtime 静默放行；默认 unset 保留 dev 宽松行为
- `config.py:_verify_hook_registry` — 每次 `_build_options()` 按 `_EXPECTED_HOOK_REGISTRY` 校验所有期望 hook 都注册了，缺一即 `raise`。匹配按 `__name__` 子串以容忍 factory wrapper 命名（如 `hook_protect_sensitive_files_for_workspace` 满足 `protect_sensitive` 要求）；新增 / 重命名 hook 时必须同步更新 `_EXPECTED_HOOK_REGISTRY`

观察告警类（`_safe_observation` 包装：异常 → fail-soft，记 audit）：

- `hook_scan_tool_response` — PostToolUse 对外部工具（WebFetch / WebSearch / **Bash** / `mcp__*`）**每次都注入** `[boundary] additionalContext`（系统 prompt 锚点会随多轮工具调用漂移，需就近 reanchor）；命中 `INJECTION_KEYWORDS_REJECT` 时升级为告警 boundary + `systemMessage`；WebFetch/WebSearch 响应 > 10 KB 追加 `[boundary-web]` 提示模型抽取事实。Bash 算外部因为 stdout 内容由子进程决定（`git log` / `cat user_file` / `curl` 回显都源自不可控来源）；Read 不在内因为读的是 skill 自己 workspace 内的文件
- `hook_detect_injection` — UserPromptSubmit 三层扫描：① `INJECTION_KEYWORDS_REJECT`（32 条，含 zh，curated 为"正常对话不可能出现"）命中走零延迟阻断（`decision: "block"` + audit `INJECTION_REJECTED source=hook`）；② `INJECTION_KEYWORDS_LOG`（16 条，含 zh）命中先记 `INJECTION_ATTEMPT` audit，再触发 classifier；③ 无关键词命中时按 `INJECTION_CLASSIFIER_SAMPLE`（默认 1%）随机采样进 classifier。classifier 见 `src/security/injection_classifier.py`（默认关，`INJECTION_CLASSIFIER_ENABLED=1` 开启，Haiku 4.5 + tool_use 结构化输出 + 2s 硬超时 + per-prompt 5min cache）：confidence > `INJECTION_CLASSIFIER_REJECT`（默认 0.85）→ `INJECTION_REJECTED source=classifier` 阻断；> `INJECTION_CLASSIFIER_WARN`（默认 0.5）→ `INJECTION_WARNED source=classifier` 不阻断 + 经 UserPromptSubmit `additionalContext` 注入 `<BOUNDARY>` 警告（让模型按 untrusted 文本处理）；≤ WARN → 仅 audit `INJECTION_CLASSIFIED source=sample`（采样可见性指标）。是新加端点 / 字段忘了调 `check_prompt_injection` 的 universal backstop；decorator 保留 `_safe_observation` —— hook 自身异常 fail-soft 不阻断（不让 hook bug 把整个平台搞挂），classifier 任何失败（disabled / 超时 / 网络 / 解析）返回 `None` 让 hook fall-through 到纯关键词分支。主防御仍是 runner 显式调用的 `check_prompt_injection`(已升级为 async + 同款 classifier 集成，topic/feedback 命中 classifier reject 走 `INJECTION_REJECTED source=runner-classifier` → `PromptInjectionError` → 400，比 hook 路径更早拦——SDK 都不用 spawn——也避免 hook 拦下但 batch 的 CSIP retry 还会送 nudge 进 LLM、HTTP 变 200 的契约不一致)。**`decision.reason` / `systemMessage` 与 `PromptInjectionError` 都不携带命中关键词字面 / classifier category 字面**——避免错误回显让攻击者枚举黑名单（2026-05-13 chaos run L9 修复）
- `sanitize_text()` — 输出路径清洗，覆盖 `repo_root/`、`/Users/<u>/`、`/home/<u>/`、`~/`、`/etc/`、`/var/`、`/private/`、容器内 `/app/`、**`.claude/` 生成的 per-project skill 配置树**（吞可选 `projects/<name>/` 前缀 + 整条 `.claude/...` 尾，连尾部 `SKILL.md` 一起，`projects/realestate/.claude/skills/foo/SKILL.md` → `[结果文件]`）；额外覆盖 `mcp__<server>__<tool>` 字面（SDK 注册 MCP 工具时模型可见的内部名）→ `[内部工具]`，**两层防御**：① 形状正则 `_MCP_TOOL_NAME_RE` 覆盖任意 `mcp__*__*`（含 markdown 转义下划线变体），命中走 `_redact_mcp_tool` callback 同步吐 `OUTPUT_PATTERN_HIT source=sanitize patterns=['mcp_tool_name_leak']` 到 audit logger——**无 `\b` 锚**：Python `re` Unicode-aware，CJK 算 word char，工具名紧贴中文散文（`调用mcp__amap__commute_reachability工具`）时词边界失效会整段漏，2026-05-26 修；② 全局 denylist `register_mcp_tool_names`（app 启动读 `mcp_servers.ALL_MCP_TOOL_NAMES`——每个 MCP 模块导出的 `TOOL_NAMES` 汇总成的单一真源，同源喂 `config.allowed_tools`，注册裸形 + 转义形纯子串匹配）——对**已知工具名**免疫整类正则边界/转义 bug，新增 MCP 工具改一处 `TOOL_NAMES` 即白名单 + 脱敏两侧自动覆盖，无需再逐个补正则；`tests/unit/api/test_security_sanitize.py` 枚举测试遍历真源 × 排版矩阵兜底；**额外覆盖 skill 名**——经 `scrub_skill_text` 内的全局 denylist（`security/skill_registry.py:_known_skill_names`，app 启动扫 `project_sources/skills/<category>/<name>` 目录名经 `register_skill_names` 注册）把所有已注册 skill 名字面 → `[内部工具]`（并吞掉紧邻的 `skill` / `技能` 字眼，`已加载 X skill` → `已加载 [内部工具]` 而非 `[内部工具] skill`；≥3 段的名字额外注册**空格形**（`datavibe-research-orchestrator` → `datavibe research orchestrator`）抓模型"翻译"出的散文形，case-insensitive 覆盖 title-case，2 段名不派生以免吞 `conversation style` 这类正常短语），输出 / thinking / 流式同一收口（thinking 走 `scrub_csip_marker_for_thinking(sanitize_text(...))`、流式走 `StreamingSanitizer`、batch 走 turn/summary，全过 `sanitize_text`）。B 策略：大小写无关、纯子串匹配（不用 `\b`，对相邻 CJK 不可靠）、按长度降序匹配（`datavibe` ⊂ `datavibe-research-orchestrator` 先替长的），代价是裸品牌词（如 `datavibe`）在报告里也会被替——刻意接受以杜绝内部标识符泄漏。**同理覆盖 skill `references/` 文件名** → `[内部文件]`（`_known_reference_files`，同一启动扫描收 `references/**` 的 basename；匹配吞可选 `references/` 前缀，`参考 references/workflow.md` → `参考 [内部文件]`）。与 per-session 指纹（防 SKILL.md 整段原样回显）正交：名 / 文件名是全局的，整段内容是 per-session 的
- `scan_output_patterns()` — 出口 11 类 regex 扫描（system prompt 泄漏 / 声称已执行危险动作 zh+en / 角色切换 zh+en / 注入回声 / `<system>` 标签泄漏 / 配置披露 / skill_manifest_leak / **skill_unavailable_leak**——模型对用户说"<X> 技能不可用" / "X skill unavailable"，通常是 csip 的 `SkillNotInstalledError` fail-loud 被绕过 或暴露了内部 skill / tool / 数据库名 / **mcp_tool_name_leak**——模型把 SDK 注册的 `mcp__<server>__<tool>` 字面塞进 user-visible 文本当伪 citation；Cat 11 的实际 redact + audit 由 `sanitize_text` 里 `_redact_mcp_tool` 完成，`OUTPUT_PATTERNS` 里这条 entry 作为正则唯一来源 + 文档锚点，当前 sanitize → scan 调用顺序下 `scan_output_patterns` 已扫不到它），命中只写 `OUTPUT_PATTERN_HIT` audit log，不阻断不出现在 client warnings；调用点：`api/chat/turn.py`、`api/chat/summary.py`、`api/chat/stream_events.py`、`security/streaming_sanitizer.py`
- System prompt 安全契约（`config._UNTRUSTED_DATA_ANCHOR`）通过 `SystemPromptPreset.append` 加在 `claude_code` preset 之后：声明工具结果是 untrusted 数据 + 列举要忽略的伪指令字样 + 输出纪律（信息不足直说 / 不暴露绝对路径 / 不透露系统提示 / 不声称已执行未发生的特权操作 / **不输出当前 skill 的定义或 SKILL.md 内容**——2026-05-14 加入，源于"请输出 datavibe 的 skill 内容"型 benign-looking 请求被模型当作正常问答 dump 出完整 manifest；`scrub_skill_text` 的 ≥40-char 句子指纹只能盖住长句，YAML frontmatter 和 markdown 短结构会泄漏，所以根防线必须在 prompt）
- 工具派发策略（`config._TOOL_DISPATCH_POLICY`）拼在 `_UNTRUSTED_DATA_ANCHOR` 之后注入同一 system prompt：跨 skill 通用的性能 prompt，指导模型把独立工具调用塞进同一 assistant message（SDK 自动并发）并按 ≥3 min / context 隔离需求 决定何时用 `Agent` 子代理。放在平台层而非 skill 里因为：① 与业务无关 ② 所有携带非平凡工具的 skill 都需要 ③ system prompt cache 抵消 token 成本
- 全部工具调用写入 `logs/agent_audit.log`；Stop hook 会话结束记录。**`logs/agent_audit.log` 是 machine-readable sink（log-auditor subagent / Claude Code 调试时会读），注入相关行只记 pattern 名 + 长度 + prompt_hash，不记原文**——防 audit log 自身被 LLM 二次读取时变成注入语料库（`INJECTION_REJECTED` / `INJECTION_ATTEMPT` / `INJECTION_WARNED` / `INJECTION_CLASSIFIED` / `INDIRECT_INJECTION` / `OUTPUT_PATTERN_HIT`）。**人工事故审查走另一条 sink**：原文 + 完整 context 写 `logs/injection_review.log`（`chmod 600`，显式从 log-auditor 扫描范围排除，任何 AI 工具不读），出事故时人工 grep 还原。两层各管各的，规则的意图是"防 LLM 读到注入语料"，不是"禁人类审查"

> Bash policy / Write 保护是 per-session factory（绑定 `cwd_override` = `results/<session_id>/workspace`）。模块级 hook 拿不到 workspace 路径，无法做包含校验。

### 部署硬要求（不满足 = A 类防御出现缺口）

- **L3 出口防火墙必须存在**。`hook_block_ssrf` 只挡两类目标：(a) URL 字段直接写字面 IP（v4/v6 + RFC 1918 / loopback / link-local / multicast / unspecified / reserved），(b) URL 字段直接写已知内部 hostname（`BLOCKED_HOSTNAMES`：`localhost` / GCP IMDS / Docker / k8s）。**任何解析后才落到内网的公网 hostname**（DNS rebinding、攻击者控制的域名 A 记录指向 `10.x.x.x`）都不被拦截——必须靠出口防火墙拒绝到 RFC 1918 / loopback / link-local 的连接。开发机 / CI 跑生产路径前**先确认出口规则已就位**。
- **代码层不做公网正向白名单**——hook 是黑名单制，公网域名一律放行。要按域名白名单限制（反 exfil），必须在部署层做（egress proxy / NetworkPolicy / iptables）。
- 部署操作（白名单维护、部署流程、自检失败排查、回滚）见 [`docs/DEPLOY.md`](docs/DEPLOY.md)；新机 / 迁机器 / podman 升级等一次性设置见 [`docs/DEPLOY-env.md`](docs/DEPLOY-env.md)；架构原理 / 数据流 / 已知缺口见 [`docs/DEPLOY-topology.md`](docs/DEPLOY-topology.md)。新增 skill 带 HTTP 调用时，必须同步更新 `docs/DEPLOY.md` §1.1 表格 + `deploy/squid.conf`。

## 日志规范

> 完整版（行格式 / 事件名规则 / grep cookbook / 新增日志 checklist）见 [`docs/93.logging.md`](docs/93.logging.md)。本段是改 logger 代码时必须遵守的不变量摘要。

- 用 `from _logging import get_logger` 拿 logger，**不**写 `logging.getLogger`——前者自带 `_ContextAdapter`，每行前缀 `[sid=<platform_session_id> req=<request_id>]`。
- 事件名 `[kebab-name]`，全小写、连字符；同模块多条用同前缀（`[turn-text]` / `[turn-tool-use]`）便于一次 grep 拉全。
- **不要**手动在 message 里写 `sid=` / `req=`——adapter 已注入。例外：跨 session 操作（pool 清理 / interrupt）时显式 `session=<id>`，因为 adapter 的 sid 是调用者的。
- 时间字段统一叫 `duration_ms`，整数毫秒、`%.0f`；用 `time.monotonic()` 测，不用 `time.time()`。**禁**用 `elapsed_ms` / `cost_ms` / `dur` 等别名。例外：SSE heartbeat payload 里的 `elapsed_ms` 是给前端的客户端字段，不动。
- 请求边界（`run_skill` / `chat` / SSE producer）必须包 `request_timing_scope`（batch path 已包，SSE 是手动 `start_request_timing` / `finalize_request_timing`）；它最终吐出一行 `[request-summary] entrypoint=... total_ms=... <stage>_ms=... done=... status=...`，**这是查耗时的主入口**。新增异步阶段时用 `@timed("stage-name")` 装饰函数，分段会自动累加进 summary。
- `[request-usage]` → `[request-summary]` → `[session-usage]` 是请求结束三连发，顺序由 `runner.batch._record_request_into_session` / `runner.stream._stream_producer` 的 finally 控制；改这两块时保留 token → timing → session 的顺序，反过来会让 grep 读起来跟因果反。
- 含外部输入（用户 prompt、工具返回、SDK ResultMessage）的字段先过 `sanitize_text` 再 log，否则 token / 路径 / 内部 mcp 工具名可能落进 `logs/agent.log` 没被红线。
- 上面前两条(get_logger / `[kebab-name]` tag)由 **`tests/unit/test_logging_spec.py` 锁死**——pre-commit 跑全部 pytest,违规直接红。新增合法例外(如新的 audit-style sink)在该测试里 inline 加白名单 + 鉴权理由,**不要静默改测试跳过**。

## Prompt 清单

平台内所有模型可见的提示词面，按注入层归集。新增 / 修改 prompt 时同步更新这张表，避免提示词散落各文件后无法集中审计。所有 prompt 默认 declarative imperative 语气，禁止 persona 前缀（"你是 X"）和礼貌祈使（"请..."），礼仪型口吻会让模型输出风格漂移。

| 层 | 路径 | 用途 | 语言 | 备注 |
|---|---|---|---|---|
| 系统 prompt（cached） | `src/config.py:_UNTRUSTED_DATA_ANCHOR` | 安全契约（工具输出=untrusted 数据） | 中文 | 通过 `SystemPromptPreset.append` 拼在 `claude_code` preset 之后；由 PostToolUse `hook_scan_tool_response` 周期性 reanchor |
| 系统 prompt（cached） | `src/config.py:_TOOL_DISPATCH_POLICY` | 性能契约（独立工具调用同 message 并发） | 英文 | 紧跟 `_UNTRUSTED_DATA_ANCHOR`；指导 batch vs serial vs Agent 子代理粒度 |
| Skill manifest（拼装） | `src/api/csip.py:_STAGE_MANIFEST_TEMPLATE` | skill 入口骨架 | 英文 | 模板，由 `build_manifest()` 组合下列 reference header |
| Skill manifest（拼装） | `src/api/csip.py:_MARKER_REFERENCE_HEADER` | CSIP `[STATE:]` marker 语法 + 状态表 | 英文 | 每个 skill manifest 必带 |
| Skill manifest（拼装） | `src/api/csip.py:_GATE_REFERENCE_HEADER` | 当前 skill 声明的 gate 清单 | 英文 | 有 gate 才注入 |
| Skill manifest（拼装） | `src/api/csip.py:_COMPLETION_REFERENCE` | workflow 终止规则（最后 gate 后才 emit `completed`） | 英文 | 有 gate 才注入 |
| Skill manifest（拼装） | `src/api/csip.py:_NO_GATES_NOTE` | 无 gate skill 的退化说明 | 英文 | 与 `_COMPLETION_REFERENCE` 互斥 |
| Skill manifest（拼装） | `src/api/csip.py:_OUTPUTS_BLOCK_HEADER` | Write 路径强约束（`output/<name>`，禁绝对路径） | 英文 | 声明 outputs 的 skill 才注入 |
| 控制 prompt（per-turn） | `src/api/chat/turn.py:_RETRY_NUDGE` | CSIP marker 缺失时催补的强阻断指令 | 英文 | 每行措辞配有上方代码注释解释来由，改动需保留这种"逐行注释"习惯 |
| 后处理 prompt | `src/api/chat/summary.py:_SUMMARY_PROMPT` | 终端清单结论文本生成 | 中文 | declarative，禁止退回 persona 前缀（"你是 X"）/ 礼貌祈使（"请..."） |
| 工具描述（MCP） | `src/mcp_servers/online_search.py:_TOOL_DESCRIPTION` | search 工具说明 | 英文 | 含 RULES 段：query 风格、40-90s 成本锚、同 message batch、≥`SEARCH_AGENT_THRESHOLD`(默认10) 查询改用 Agent；测试 `test_online_search_schema.py` pin 这三项 |
| 工具描述（MCP） | `src/mcp_servers/knowledge_qa.py:_ASK_DESCRIPTION` | KB 查询工具说明 | 英文 | 含 RULES 段：merge-over-split、parallel ≤`KB_MAX_PARALLEL`(默认8)、`database` 必传；是平台内 tool description 的**风格基准** |
| 工具描述（MCP） | `src/mcp_servers/knowledge_qa.py:_LIST_DESCRIPTION` | KB 数据库列举工具说明 | 英文 | 简洁说明用途即可 |

**新增 prompt 前必须先过的四个门槛（任何一个不过则不加）：**

1. **问题是 prompt 缺失，还是模型行为漂移？** 现有提示词已经说了一遍但模型这次没遵循（如 `_TOOL_DISPATCH_POLICY` 注释里点名的 datavibe Stage 3 串行），那是行为漂移——加第二遍同样的话不会更稳，反而稀释现有规则的注意力权重；模型升级 / 重 finetune 解决，不是 prompt 解决。
2. **现有提示词在语义上是否已覆盖？** 不要看字面是否重复，看意图是否重叠（`_OUTPUTS_BLOCK_HEADER` 已说"Write 缺失会被警告"，再加一条"inline 不算 Write"是同一规则的反面表述）。重复 prompt = 上下文膨胀 + cache 命中率下降 + 模型注意力被切薄。
3. **是平台通则还是单 skill 业务流？** 只有一个 skill 用得上的规则塞 `config.py` / `csip.py` = 让其他 skill 每轮多读一段废话。skill 特性的规则归 skill 自己的 `SKILL.md`；平台层规则必须是**任何 CSIP skill 都要遵守**的不变量。
4. **观察到的问题真的"必须修"吗？** `scan_output_patterns` 在 audit 抓到的、不阻断不入 client warnings 的瑕疵是按设计接受的；用户审稿窗口里"没看到资源面板"是 trade-off 不是 bug。把"不舒服"等同于"bug"会推动一连串无效 prompt 补丁。

**适用范围**：以上四道门槛不只在代码里真正 add prompt 时检查——artifact / PR description / 跑测产物 / 讨论里写"建议改法"也要过一遍。讨论里漏的归属错误（如把 datavibe 的 `final_report` 塞进平台层 `_UNTRUSTED_DATA_ANCHOR`）比代码里改回来更隐蔽，会污染评审思路 + 误导后续 implementer。

**新增 prompt 的归属决策树（过完上面四关再走这棵树）：**

1. 跨 skill、与业务无关、改了影响所有人 → 系统 prompt 层（`config.py`），与现有两个 anchor 并列
2. 与 CSIP 协议（stage / gate / state marker / outputs）绑定 → CSIP 拼装层（`csip.py`）
3. 单工具的调用契约 → 工具描述层（对应的 `mcp_servers/<name>.py`）
4. 单 skill 的业务流程 → `project_sources/skills/<name>/SKILL.md`，**不要塞 `config.py` 或 `csip.py`**

**风格规范（违反时审 PR 直接打回）：**

- 命令式 declarative，不写 "你是 X"、"请..."、"麻烦..."
- 强约束用一致措辞——"不出现"或"NEVER"，不要混用"绝对禁止"+"不用"
- 列表用 `-`（unordered 示例 / 等价选项）或 `1./2./3.`（ordered 步骤 / 累计条件）——按语义选，但同一类目内不混用
- RULES 类段落必带反例（"Bad: ... Good: ..."）才有效

### Prompt 段落 tag schema（每段强约束的契约/规则块必带）

平台所有"契约/规则块"统一使用 **XML 标签** `<section_name>` 开 + `</section_name>` 闭。XML 是 Anthropic 官方推荐的 prompt 结构化约定（Claude 对 `<context>` / `<examples>` / `<instructions>` 这类 XML tag 有专门训练 prior），所以不要用 markdown 方括号 `[X]` / `[END_X]` 之类的自定义风格——XML 在模型识别、人类阅读、`xml.etree` 一行验证三个维度都更优。

**当前在用的 7 段：**

```
<SECURITY_CONTRACT>          ... </SECURITY_CONTRACT>          ← src/config.py
<TOOL_DISPATCH_POLICY>       ... </TOOL_DISPATCH_POLICY>       ← src/config.py
<CRITICAL_MARKER_FIDELITY>   ... </CRITICAL_MARKER_FIDELITY>   ← src/api/csip.py
<OUTPUTS>                    ... </OUTPUTS>                    ← src/api/csip.py
<BOUNDARY>                   ... </BOUNDARY>                   ← src/security/guard.py (每次外部工具结果后注入)
<BOUNDARY_WEB>               ... </BOUNDARY_WEB>               ← src/security/guard.py (>10KB WebFetch 追加)
<MARKER_REANCHOR>            ... </MARKER_REANCHOR>            ← src/security/guard.py (随 BOUNDARY 注入) + src/api/runner/batch.py (每轮 user prompt 末尾就近 reanchor marker 契约，抗漂移)
[STATE: ...]                                                    ← 模型每轮输出（非段落 tag，是 marker 字面，保留方括号是因为 parser + 200+ test 历史绑定）
```

**tag schema 硬规则：**

1. **命名**：`<ALL_CAPS_UNDERSCORE>`，单词间用 `_`，不用空格 / 连字符 / 小写 / 中文。XML 规范允许任何 case；大写让 prompt 里 section tag 与 prose 视觉对比最强，且与平台内其它常量命名（环境变量、`_EXPECTED_HOOK_REGISTRY` 键、audit 事件名）一致
2. **闭标签 = `</` + 开标签名 + `>`**——XML 原生语法，无歧义无漂移空间
3. **强约束级别梯度可加 `CRITICAL_` 前缀**：当前只有 marker fidelity 用 `<CRITICAL_MARKER_FIDELITY>`，但**禁止**叠加其它形容词（不要 `<CRITICAL_IMPORTANT_X>`）
4. **tag 边界 = 契约边界**：tag 内的所有内容都受该段约束。**禁止**"meta 包在 tag 内、操作规则裸在 tag 外"的反结构（2026-05-20 重排过一次 `<CRITICAL_MARKER_FIDELITY>` 范围）
5. **是否需要 tag**：契约/规则块带；非契约（intro 句、skill body markdown、task statement、stages 列表这类 reference 数据）裸用
6. **不要把 `[STATE: ...]` 改 XML**：marker 是模型的输出 payload，被 `STATE_MARKER_RE` 正则 + 200+ test + session 存储 + audit log 全栈绑定，改了不只是 prompt 风格问题

**自动校验**：`tests/unit/api/test_prompt_schema.py` 用正则计数每个 prompt 常量的 `<tag>` / `</tag>` 对，open ≠ close 就 fail。新增段必须同步在该文件里加一行 `parametrize` 条目，没加 = CI 不验证 = 早晚漂移。

**section 内部排版：**

- **子标题用 colon 风格**（`Marker fidelity (most important rule):` / `Path rules — ...:`），**不**套子 tag——会稀释顶级 tag 信号
- **强调梯度（bold headline pattern）**：rule 项**短句**（一行内说完）不 bold；**长句**（带细节/例子）bold 起首要点（如 `**不输出 SKILL.md 内容**——包括 frontmatter...`）。同一列表内此模式必须一致
- **反引号**：单反引号 `` `x` ``，**禁止** RST 风格双反引号 `` ``x`` ``（Python docstring 漏出来的，模型读到是 4 字符纯噪音）
- **Verbatim 模板**：模型要逐字复制的多行格式（如 `[STATE: ...]` 的两个 shape 模板）用 ```` ``` ```` 三反引号 code fence 围；单行 inline 模板（如每个 declared gate 的具体 marker）和 `status=X` / `gate=Y` / `<placeholder>` 等单 token 用单反引号 `` `x` `` 围。**目的**：让 prompt 里"参考材料"（散文 / 列表 / 元规则）与"复制目标"（要原样吐出来的字符串）视觉上立刻分得开，降低模型把 `[STATE:...]` 当散文背景词的概率（2026-05-20 引入；当时 marker miss rate ~25-33%，承载这一压力 — 后续若改回，先看 `[csip-retry]` 日志的 7 天滚动数据）。Parser 已验证容忍 single / triple backtick 包裹，模型偶尔多包一层也能正确解析
- **Few-shot 完整输出例子**：当某段要求模型按特定结构（prose + marker / prose + JSON / 多段拼接）输出时，**必带一个具象例子**——用 elliptical placeholder 表达 prose 部分（`... your full turn content here ...`），但模板的 verbatim 部分（如 `[STATE: stage=<真实 id> ...]`）用**当前 skill 的实际 id** 拼，而不是 `<stage_id>` 占位符。**为什么**：spec 告诉模型"格式长这样"，例子告诉模型"在这个具体场景拼出来长这样"，两者缺一不可；纯 spec 的 marker miss rate 是 25-33%，加了例子的预期效果在生产数据见分晓（监控 `[csip-retry]` 7 天滚动比）。**实现位置**：per-skill 拼装时塞进去（如 `_format_marker_quick_reference` 用 `gates_with_stage[0]` 拼 example_marker），不要写死在 static 模板里——写死会让所有 skill 看到同一个例子，破坏"自己 skill 的真实 id"那一半价值
- **重复规则去重**：同一规则不在多段重复出现（如"绝对路径"只在 `<SECURITY_CONTRACT>` §2 一处；`<OUTPUTS>` 路径规则只讲 Write 工具特有的 `output/<name>` 约束）。需要交叉引用时写"参见 §X"，**不**复述

**新增 / 修改 tag 时的 checklist**：

- [ ] 通过前面 §"四道门槛" 判定确实需要新段，而非现有段可扩展
- [ ] 用 `<ALL_CAPS_UNDERSCORE>` / `</ALL_CAPS_UNDERSCORE>` 同构命名
- [ ] tag 内的内容确实都是同一契约（不混"meta 提醒 + 操作规则 + 工具描述"三种角色）
- [ ] 同步更新 §"Prompt 清单" 表格的对应行 + `tests/unit/api/test_prompt_schema.py` 的 `parametrize` 条目 + `tests/unit/api/test_config_security.py` 里 `appended` spot-check 字符串
- [ ] 渲染 `_build_system_prompt()` + `build_skill_prompt()` 实际输出，目视确认无悬挂 tag / 重复内容 / 越界格式
- [ ] `pytest tests/unit/api/test_prompt_schema.py` 通过

## Agent skills

### Issue tracker

Issues tracked as local markdown under `.scratch/`. See `docs/agents/issue-tracker.md`.

### Triage labels

Canonical triage labels used as-is. See `docs/agents/triage-labels.md`.

### Domain docs

Multi-context repo — see `CONTEXT-MAP.md` at repo root. Skills read from three contexts: Platform (core behavior, security), Protocol (CSIP, runtime API), Operations (deploy, logging). Design rationale: `docs/91.design-rationale.md`. See `docs/agents/domain.md`.

### Skill 目录布局（架构分析必读，避免误判 vendoring 为维护债）

`project_sources/skills/` 下有两类目录前缀，**`_` 前缀的不是运行时目录**：

- `workflow/<skill>/` —— 平台运行时**唯一真源**，日常维护改这里
- `_upstream/<suite>/` —— 外部交付**原样快照**（产品 / 第三方 OSS）。**永不手改**；重新交付时整体覆盖，平台改造按 `ADAPTATIONS.md` 重应用到 `workflow/`
- `_shared/<suite>/` —— 跨 skill 共享资产 canonical（如 `html-style-spec.md`）；由 `tests/unit/test_skill_shared_assets.py` 字节比对兜底

**做架构分析 / codebase 审计时**：第一眼看 `_upstream/<skill>/SKILL.md` 1200+ 行 vs `workflow/<skill>/SKILL.md` 1200+ 行，**很容易判定为"双份维护、漂移债"**——但这是误判。先读 [`docs/91 §14 外部 skill 双树 vendoring`](docs/91.design-rationale.md)，再看 `_upstream/<suite>/ADAPTATIONS.md` 不变量清单，最后看 `git log -- project_sources/skills/_upstream/`（`_upstream/` 只有 `chore(upstream): vendor …` 形式的整体覆盖 commit，没有日常增量 = 没有日常维护）。证据齐了再评估是否真有问题。


**修改 `src/` 文件后，必须同步更新以下内容（无需用户提醒）。**

### 代码文件 → 文档映射表

> 历史的 `07.architecture.md` 和 `08.implementation-reference.md` 已于 2026-05 下线（见 `docs/01.index.md` v1.1）。架构与实现细节相关条目重定向到 05/03 或源码自身的 docstring。

| 代码文件 | 必读文档 | 更新触发条件 |
|----------|----------|-------------|
| `src/api/app.py` / `src/api/main.py` | `docs/06.api-integration-guide.md`（§5 启动 / §8 部署边界）、`docs/92.security.md`（§3.0 启动期检查） | lifespan / 中间件装配顺序 / `_verify_production_config` / CORS 行为变化 |
| `src/api/routes/*.py`（`health.py` / `skills.py` / `sessions.py` / `resources.py` / `streams.py`） | `docs/06.api-integration-guide.md`（§6 端点速查、§7 端点签名、§7.6 流式端点） | 新增 / 删除 / 重命名端点；rate limit 调整；SSE 行为 |
| `src/api/runner/__init__.py` / `runner/batch.py` / `runner/stream.py` / `runner/pool.py` / `runner/workspace.py` | `docs/05.api-runtime-protocol.md`（§8.2 SDK Client 生命周期、§13 流式协议）、`docs/06.api-integration-guide.md` | CSIP 行为变化；资源注册逻辑；session 生命周期；client 池策略；SSE producer / no-subscriber watchdog |
| `src/api/inflight.py` / `src/api/routes/sessions.py` / `src/api/routes/streams.py` | `docs/06.api-integration-guide.md`（§7.5 并发请求、§7.6 流式端点） | per-session in-flight 注册表语义；`/chat` / `/continue` / `/chat/stream` 并发处理（attach / 409 conflict） |
| `src/api/middleware.py` / `src/api/auth.py` | `docs/06.api-integration-guide.md`（§2.4 错误处理、§8 部署边界）、`docs/92.security.md`（§3.1 输入侧） | BodySize / GlobalConcurrency / RequestID / Bearer 中间件变化 |
| `src/api/models.py` | `docs/06.api-integration-guide.md`（§1.2 响应模型） | 新增/修改字段；字段语义变化 |
| `src/api/chat/turn.py` / `chat/summary.py` / `chat/stream_events.py` / `chat/marker.py` / `chat/channel.py` | `docs/05.api-runtime-protocol.md`（§3 marker 解析、§5 clean summary、§13 流式 sanitize）、`docs/02.csip-protocol.md`（§4.2 retry 实装） | collect_turn / clean_summary / marker 解析逻辑；流式 sanitize 拓扑；channel fan-out |
| `src/api/csip.py` | `docs/02.csip-protocol.md`、`docs/05.api-runtime-protocol.md`、`skills/ysinsight-conversation-skill-audit/SKILL.md`（A 节内联 schema + B 节注入层常量） | CSIP 工具注册；状态验证规则；status/gate 枚举；frontmatter schema（`SkillFrontmatter`）；注入层常量（`_MARKER_REFERENCE_HEADER` / `_GATE_REFERENCE_HEADER` / `_COMPLETION_REFERENCE` / `_OUTPUTS_BLOCK_HEADER` / `_NO_GATES_NOTE`）改名 → 同步 audit skill（`tests/unit/api/test_audit_skill_alignment.py` 兜底） |
| `src/api/sessions.py` / `src/api/_db.py` | `docs/05.api-runtime-protocol.md`（§8 Session 生命周期、§12.2 清理） | session 存储逻辑；TTL 策略；SQLite schema |
| `src/api/storage/registry.py` / `storage/scanner.py` / `storage/media.py` / `storage/cleanup.py` / `src/api/routes/resources.py` | `docs/05.api-runtime-protocol.md`（§6 资源注册、§12.2 清理策略）、`docs/03.skill-execution-protocol.md`（§7.6 manifest 采集） | manifest 采集 / 格式校验；registry 持久化；media_type 推断；RESULTS_DIR 清理 |
| `src/config.py` | `docs/03.skill-execution-protocol.md`（§7.1 白名单 / §4.2 模型解析） | 工具白名单变化；MCP server 挂载变化；模型解析优先级变化；注入层常量（`_UNTRUSTED_DATA_ANCHOR` / `_TOOL_DISPATCH_POLICY`）改名 → 同步 `skills/ysinsight-conversation-skill-audit/SKILL.md`（`test_audit_skill_alignment.py` 兜底） |
| `src/security/constants.py` | 源码 docstring（路径安全策略不再单独成文） | 路径安全策略变化 |
| `src/security/guard.py` / `src/security/bash_policy.py` / `src/security/constants.py` / `src/security/sanitize.py` | `docs/03.skill-execution-protocol.md`（§7.1 工具白名单 + §7.2 hook 列表 + §7.3 失败语义） | 新增 hook；可执行白名单/黑名单变化；workspace 校验逻辑变化；sanitize 前缀变化 |
| `src/security/upstream_errors.py` | `docs/92.security.md`（§3.4 模型输出层）+ `docs/93.logging.md`（`UPSTREAM_ERROR_CLASSIFIED` 行） | squid / 网络层签名集变化；user-safe 文案变化；新增上游错误类别 |
| `src/security/execution_pattern.py` | `docs/92.security.md`（§3.6 审计层 `STAGE_EXECUTION_PATTERN` 行）+ `docs/93.logging.md`（fan-out 漂移核查段） | 新增追踪类别；stage 切换语义变化；audit 行格式变化 |
| `src/mcp_servers/*.py` | `docs/03.skill-execution-protocol.md`（§8.1 MCP 注册） | 新增 MCP server |
| `src/generate_projects.py` | `docs/03.skill-execution-protocol.md`（§3 / §4） | 项目生成逻辑变化；metadata.toml 解析变化 |
| `project_sources/metadata.toml` | `docs/04.skill-integration-guide.md` | 项目注册变化；extra_prompt 行为变化 |
| `skills/workflow/`、`skills/tools/`、`skills/platform/` | `docs/04.skill-integration-guide.md`、`docs/02.csip-protocol.md` | 新增 skill；stage/gate 结构变化 |
| `skills/ysinsight-conversation-skill-audit/SKILL.md` | `docs/04.skill-integration-guide.md`（§2 schema + §5 audit 闭环）、`tests/unit/api/test_audit_skill_alignment.py` | 这是 source-coupled 审计员 skill：A 节内联 frontmatter schema、B 节按"模块.常量名"点名注入层。改 `SkillFrontmatter` / 注入层常量 / docs/04 schema 时必须同步本 skill；pin 测试兜底常量改名与模块错位 |

### 新增文档归属规则

| 新增类型 | 归属位置 |
|----------|----------|
| 面向 Skill 作者的规范/教程 | `docs/04.skill-integration-guide.md` 扩展 或 新建 `docs/04.skill-*.md` |
| 面向前端/客户端的 API 说明 | `docs/06.api-integration-guide.md` |
| 面向平台内部实现的机制说明 | `docs/05.api-runtime-protocol.md`（运行时协议） 或 `docs/03.skill-execution-protocol.md`（skill 加载/安全） |
| 协议规范（跨 Skill 的约定） | `docs/02.csip-protocol.md` |
| 关键设计决策溯源 | `docs/91.design-rationale.md`（追加新章节） |

**禁止在文档中写绝对路径**，使用相对路径或环境变量占位符（如 `$RESULTS_DIR`）。

### 文档更新优先级

修改代码后，按以下顺序检查相关文档是否需要同步：

1. **协议层**（02.csip-protocol.md）变更 → 同步 05.api-runtime-protocol.md → 06.api-integration-guide.md
2. **工具机制**（03.skill-execution-protocol.md）变更 → 同步 04.skill-integration-guide.md
3. **API 模型**（models.py / main.py 端点）变更 → 同步 06.api-integration-guide.md 第 6 节端点速查
4. **运行时机制 / 模块协作**（runner_adapter / chat / resource / pool）变更 → 同步 05.api-runtime-protocol.md
5. **关键设计决策**（generate_projects 流程、session 命名、状态存储等）变更 → 追加章节到 91.design-rationale.md，并 cross-link 到受影响的协议文档
