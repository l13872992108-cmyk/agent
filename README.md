# Agent Skill Platform

AI Agent Skill 服务端运行时平台，支持 Skill 的执行、管理与规范验证。

## 项目定位

本项目是 **Agent Skill 的运行时底座**，核心能力包括：

1. **Skill 执行** — 基于 Claude Agent SDK 实现多轮对话式 Skill 运行
2. **Skill 管理** — 通过 `skills_lib/` 元数据驱动，统一管理 Skill 与 CLAUDE 文件
3. **规范验证** — 后续支持 Skill 质量检查（静态规则 + AI 审查）

当前阶段：
- **CLI Runner** — 本地交互式 skill 运行（`run_conversation_skill.py`）
- **API 服务** — FastAPI 服务端接口（`src/api/main.py`），支持远程调用

## 项目结构

```
agent-skill-platform/
├── external/                      # 外部依赖 skill（跨项目共享）
│   └── ysinsight-knowledge-qa/    # 悦数洞察知识库查询 skill
│       ├── SKILL.md
│       └── scripts/
│           └── knowledge_qa.py
├── skills_lib/                   # 可复用 skills 和 CLAUDE 文件源库
│   ├── metadata.toml              # 项目元数据
│   ├── skills/
│   │   └── conversation-style/   # 对话式写作 skill（示例）
│   │       └── SKILL.md
│   └── claude/                   # 场景化 CLAUDE 文件
│       └── conversation.md       # 对话式通用行为约束
├── projects/                     # 自动生成（不 git 管理）
│   └── <project-name>/
│       └── .claude/              # 软链到 skills_lib/
├── src/
│   ├── api/                      # FastAPI 服务层
│   │   ├── main.py               # API 入口
│   │   ├── models.py             # Pydantic 请求/响应模型
│   │   └── runner_adapter.py     # CLI runner → API 适配器
│   ├── mcp_servers/              # In-process MCP server 代理
│   │   └── qwen_search.py        # 阿里云百炼搜索代理（替代原生 WebSearch）
│   ├── run_conversation_skill.py # CLI 主入口：agent options、会话循环
│   ├── security.py               # 安全层：hook 函数、常量、审计日志（logs/agent_audit.log）
│   ├── display.py                # 终端渲染：print_msg、input_with_prefill
│   ├── generate_projects.py      # projects/ 生成脚本
│   ├── config.py                 # 共享配置：ClaudeAgentOptions 构建器
│   └── constants.py              # 共享常量：SKILL_DONE_MARKER 等
└── pyproject.toml
```

## 快速开始

### 安装依赖

```bash
uv sync
```

### 设置环境变量

```bash
cp .env.example .env
# 编辑 .env，填入你的 API Key
```

### CLI 方式运行

```bash
# 运行对话式 skill
uv run src/run_conversation_skill.py

# 指定其他 skill
uv run src/run_conversation_skill.py --skill hello-world
```

### API 方式运行

```bash
# 启动服务
uv run src/api/main.py

# 或使用 uvicorn 直接启动
uv run uvicorn src.api.main:app --host 0.0.0.0 --port 8000 --reload
```

服务启动后访问 http://localhost:8000/docs 查看交互式 API 文档。

**API 文档:** 详见 [`docs/api-reference.md`](docs/api-reference.md)

快速示例：

```bash
# 对话式启动
curl -X POST http://localhost:8000/api/v1/projects/agent-skill-demo/conversations/conversation-style/start \
  -d '{"topic": "写一篇关于AI的文章"}'

# 任务式执行
curl -X POST http://localhost:8000/api/v1/projects/agent-skill-demo/tasks/conversation-style/run \
  -d '{"topic": "生成一份周报模板"}'

# 获取结果资源列表
curl http://localhost:8000/api/v1/sessions/{session_id}/result

# 通过资源 ID 流式获取文件（result_id 是 16 位 hex hash）
curl http://localhost:8000/api/v1/resources/{result_id}
```

## 环境变量

```bash
# Official Anthropic API
ANTHROPIC_API_KEY=sk-ant-...

# 或 MiniMax 兼容 API
ANTHROPIC_AUTH_TOKEN=your-token
ANTHROPIC_BASE_URL=https://api.minimaxi.com/anthropic/

# Aliyun Bailian Web Search（使用第三方 API 时替换原生 WebSearch）
# 基于 qwen3.6-plus Responses API web_search tool，in-process SDK MCP server 代理
DASHSCOPE_API_KEY=your-dashscope-api-key
# QWEN_SEARCH_TOOL_NAME=mcp__qwen_search__web_search  # 可选，覆盖默认工具名
# QWEN_SEARCH_DEBUG=1  # 可选，开启请求/响应详细日志

# YS基础知识库 MCP 服务认证 Token（由 external/ysinsight-knowledge-qa 脚本内部使用）
YSINSIGHT_KNOWLEDGE_QA_TOKEN=your-mcp-token
```

## 技术要点

- **ClaudeSDKClient** — SDK 原生多轮对话支持
- **Session 管理** — 同一 client 实例内自动保持上下文
- **Resume** — 服务重启后用 session_id 恢复对话
- **Skill 触发** — prompt 匹配 description，自动加载 SKILL.md
- **安全层** — Bash 经 `bashlex` 解析后走可执行白名单（`curl/wget/git/pip/python -c` 等高危命令拒），重定向目标必须在 session workspace 内；Write/Edit 经 hook 限制在 workspace 内（防 `..` 穿越 + symlink 逃逸）；Read 阻断敏感文件；WebFetch 阻断 SSRF；所有工具调用写入 `logs/agent_audit.log`；输出路径清洗（`sanitize_text`）防止 results/ 路径泄露
- **qwen-search 替换原生 WebSearch** — 当配置了 `DASHSCOPE_API_KEY` 时，自动禁用原生 WebSearch/WebFetch，挂载阿里云百炼 in-process MCP 搜索代理

## Skills 库与项目生成

本项目使用 `skills_lib/` 管理可复用 skills，通过 `metadata.toml` 元数据自动生成 `projects/` 目录。

### 目录结构说明

- `skills_lib/` — 权威 skills 和 CLAUDE 文件源库，人工维护
- `projects/` — 由脚本自动生成，删除后重新运行即可重建
- `src/generate_projects.py` — 项目生成脚本

### 快速开始

```bash
# 1. 编辑元数据（定义项目）
vim skills_lib/metadata.toml

# 2. 生成项目目录
python src/generate_projects.py

# 3. 从生成的项目运行 skill
uv run src/run_conversation_skill.py --project agent-skill-demo --skill conversation-style
```

### 添加新 Skill

**本项目自定义 skill**（放在 skills_lib）：
1. 在 `skills_lib/skills/<skill-name>/` 下创建 `SKILL.md`
2. 在 `skills_lib/metadata.toml` 的对应项目 `skills` 数组中添加 `"skills/<skill-name>"`
3. 重新运行 `uv run src/generate_projects.py`

**外部依赖 skill**（放在 external）：
1. 将 skill 拷贝到项目根目录 `external/<skill-name>/`
2. 在 `skills_lib/metadata.toml` 的对应项目 `skills` 数组中添加 `"external/<skill-name>"`
3. 重新运行 `uv run src/generate_projects.py`

### 添加新 CLAUDE 文件

1. 在 `skills_lib/claude/<name>.md` 下创建 CLAUDE 文件
2. 在 `skills_lib/metadata.toml` 的对应项目 `claude` 字段指定路径
3. 重新运行 `python src/generate_projects.py`
