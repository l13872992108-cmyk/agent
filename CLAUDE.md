# CLAUDE.md

Agent Skill Platform 的行为准则 + 安全约束。详细说明见 `docs/`。

## 行为准则

详细版见 `.claude/behavior-guidelines.md`。核心原则：

1. **Think Before Coding** — 不假设，有歧义先问清楚再动手
2. **Simplicity First** — 最小代码解决问题，不做 speculative 抽象
3. **Surgical Changes** — 只改必须改的；自己产生的 orphan 自己清理
4. **Goal-Driven Execution** — 把任务翻译成可验证目标，多步任务列出 `step → verify` 计划

## Security（阻断，不询问）

- `disallowed_tools: [Write, Edit]` — 绝对黑名单
- `permission_mode=dontAsk` + `allowed_tools` — 白名单外工具静默拒绝
- `hook_protect_sensitive_files` — 阻止 Read 访问 `.env`、`~/.ssh/`、`/etc/` 等
- `hook_block_ssrf` — 阻止 WebFetch 访问内网地址
- `max_turns=50` — 防止无限循环

**仅告警（WARNING 日志，不中断）：** prompt 注入检测；全部工具调用写入 `agent_audit.log`

## Doc Maintenance

**修改 `src/` 文件后，必须同步更新以下内容（无需用户提醒）：**
- `CLAUDE.md` → Security 说明
- `docs/architecture.md` → Key Files 列表、命令列表
- `README.md` → 项目结构树

判断标准：文件新增/删除/职责变化 → 更新对应文档；行为准则优化经验 → 更新 `.claude/behavior-guidelines.md`。
