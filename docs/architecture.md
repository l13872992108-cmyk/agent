# 项目架构

## 数据流

```
HTTP Request → main.py → runner_adapter.py → ClaudeSDKClient → Claude Code CLI
```

1. **入口** (`main.py`)：FastAPI 路由，区分对话式 (`/conversations/.../start`) 和任务式 (`/tasks/.../run`)
2. **适配** (`runner_adapter.py`)：构建 `ClaudeAgentOptions`，调用 SDK，收集流式响应，保存结果
3. **SDK** (`claude_agent_sdk`)：spawn CLI 子进程，JSON-over-stdin/stdout 协议通信
4. **持久** (`results/{session_id}/output.md`)：检测到 `[SKILL_DONE]` 后自动落盘

## 设计原则

- **复用安全策略** — API 层和 CLI 层共用同一套 `ClaudeAgentOptions` 和 security hooks（`src/config.py` + `src/security.py`）
- **项目驱动** — `skills_lib/metadata.toml` 定义每个项目的 model、skills、CLAUDE 文件，启动时自动软链到 `projects/`
- **双模式** — 对话式（多轮 `/chat`）和任务式（单轮 `/tasks/.../run`）共用 `run_skill()`，区别仅在语义
- **结果持久** — 不自行保存对话历史（SDK 内部处理），只在 `done=true` 时把最终产物写入 `results/{session_id}/output.md`
- **软链同步** — `projects/` 完全由脚本生成，skill 升级后删除重建即可，无需手动维护

## 项目生成

```bash
uv run src/generate_projects.py          # 生成/更新 projects/
uv run src/generate_projects.py --clean  # 删除后重建
```

生成逻辑：读取 `skills_lib/metadata.toml` → 创建 `projects/{name}/.claude/` → 软链 CLAUDE.md 和 skills。

API 服务启动时自动执行 `--clean` 重建，确保软链始终指向最新 skill 源文件。

## Key Files

| 文件 | 职责 |
|------|------|
| `src/api/main.py` | FastAPI 路由与 lifespan（启动时重建 projects） |
| `src/api/runner_adapter.py` | SDK 调用、session 内存管理、结果保存/读取 |
| `src/config.py` | 共享 `build_agent_options()`，自动从 metadata.toml 读取 model |
| `src/security.py` | Hook 函数：敏感文件保护、SSRF 阻断、注入检测、审计日志 |
| `src/generate_projects.py` | projects/ 目录生成脚本 |
| `skills_lib/metadata.toml` | 项目元数据：model、skills、CLAUDE 文件路径 |

## REST API

详细接口文档见 [`api-reference.md`](api-reference.md)。
