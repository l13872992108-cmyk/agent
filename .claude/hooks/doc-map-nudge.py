#!/usr/bin/env python3
"""PostToolUse hook: remind to sync paired docs when a mapped src file is edited.

Mirrors the "代码文件 → 文档映射表" in CLAUDE.md (§ near line 121). When that
table changes, update the DOC_MAP constant below — they intentionally duplicate
because the hook runs without parsing CLAUDE.md at runtime.

Exit codes:
  0 — silent pass (path not in the map)
  2 — reminder emitted on stderr (non-blocking; feedback shown to Claude)
"""
from __future__ import annotations

import fnmatch
import json
import sys
from pathlib import Path

# (patterns, docs_to_sync, trigger_phrase, extra_note)
# Pattern semantics:
#   - ending in "/" → directory prefix match (any file under that path)
#   - otherwise    → fnmatch glob against the repo-relative path
DOC_MAP: list[tuple[list[str], list[str], str, str]] = [
    (
        ["src/api/app.py", "src/api/main.py"],
        ["docs/06.api-integration-guide.md", "docs/92.security.md"],
        "lifespan / 中间件装配顺序 / _verify_production_config / CORS 行为变化",
        "",
    ),
    (
        ["src/api/routes/*.py"],
        ["docs/06.api-integration-guide.md"],
        "新增 / 删除 / 重命名端点；rate limit 调整；SSE 行为",
        "",
    ),
    (
        ["src/api/runner/*.py"],
        ["docs/05.api-runtime-protocol.md", "docs/06.api-integration-guide.md"],
        "CSIP 行为变化；资源注册逻辑；session 生命周期；client 池策略；SSE producer / no-subscriber watchdog",
        "",
    ),
    (
        ["src/api/inflight.py", "src/api/routes/sessions.py", "src/api/routes/streams.py"],
        ["docs/06.api-integration-guide.md"],
        "per-session in-flight 注册表语义；/chat / /continue / /chat/stream 并发处理（attach / 409 conflict）",
        "",
    ),
    (
        ["src/api/middleware.py", "src/api/auth.py"],
        ["docs/06.api-integration-guide.md", "docs/92.security.md"],
        "BodySize / GlobalConcurrency / RequestID / Bearer 中间件变化",
        "",
    ),
    (
        ["src/api/models.py"],
        ["docs/06.api-integration-guide.md"],
        "新增/修改字段；字段语义变化",
        "",
    ),
    (
        ["src/api/chat/*.py"],
        ["docs/05.api-runtime-protocol.md", "docs/02.csip-protocol.md"],
        "collect_turn / clean_summary / marker 解析逻辑；流式 sanitize 拓扑；channel fan-out",
        "",
    ),
    (
        ["src/api/csip.py"],
        ["docs/02.csip-protocol.md", "docs/05.api-runtime-protocol.md"],
        "CSIP 工具注册；状态验证规则；status/gate 枚举；frontmatter schema",
        "",
    ),
    (
        ["src/api/sessions.py", "src/api/_db.py"],
        ["docs/05.api-runtime-protocol.md"],
        "session 存储逻辑；TTL 策略；SQLite schema",
        "",
    ),
    (
        ["src/api/storage/*.py", "src/api/routes/resources.py"],
        ["docs/05.api-runtime-protocol.md", "docs/03.skill-execution-protocol.md"],
        "manifest 采集 / 格式校验；registry 持久化；media_type 推断；RESULTS_DIR 清理",
        "",
    ),
    (
        ["src/config.py"],
        ["docs/03.skill-execution-protocol.md"],
        "工具白名单变化；MCP server 挂载变化；模型解析优先级变化",
        "若 hook 列表变动，同步检查 _EXPECTED_HOOK_REGISTRY",
    ),
    (
        ["src/security/upstream_errors.py"],
        ["docs/92.security.md", "docs/93.logging.md"],
        "squid / 网络层签名集变化；user-safe 文案变化；新增上游错误类别",
        "",
    ),
    (
        [
            "src/security/guard.py",
            "src/security/bash_policy.py",
            "src/security/constants.py",
            "src/security/sanitize.py",
        ],
        ["docs/03.skill-execution-protocol.md"],
        "新增 hook；可执行白名单/黑名单变化；workspace 校验逻辑变化；sanitize 前缀变化",
        "若新增/重命名 hook_* 函数，必须同步更新 src/config.py 的 _EXPECTED_HOOK_REGISTRY",
    ),
    (
        ["src/security/execution_pattern.py"],
        ["docs/92.security.md", "docs/93.logging.md"],
        "新增追踪类别；stage 切换语义变化；audit 行格式变化",
        "",
    ),
    (
        ["src/mcp_servers/*.py"],
        ["docs/03.skill-execution-protocol.md"],
        "新增 MCP server",
        "",
    ),
    (
        ["src/generate_projects.py"],
        ["docs/03.skill-execution-protocol.md"],
        "项目生成逻辑变化；metadata.toml 解析变化",
        "",
    ),
    (
        ["project_sources/metadata.toml"],
        ["docs/04.skill-integration-guide.md"],
        "项目注册变化；extra_prompt 行为变化",
        "",
    ),
    (
        ["project_sources/skills/workflow/"],
        ["docs/04.skill-integration-guide.md", "docs/02.csip-protocol.md"],
        "新增 skill；stage/gate 结构变化",
        "",
    ),
    (
        ["skills/ysinsight-conversation-skill-audit/SKILL.md"],
        ["docs/04.skill-integration-guide.md", "tests/unit/api/test_audit_skill_alignment.py"],
        "source-coupled 审计员 skill：A 节内联 frontmatter schema / B 节按模块.常量名注入层",
        "改 SkillFrontmatter / 注入层常量 / docs/04 schema 时必须同步本 skill（test_audit_skill_alignment.py 兜底）",
    ),
]


def _matches(rel_path: str, pattern: str) -> bool:
    if pattern.endswith("/"):
        return rel_path.startswith(pattern)
    return fnmatch.fnmatchcase(rel_path, pattern)


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0

    if payload.get("tool_name") not in {"Edit", "Write", "MultiEdit"}:
        return 0

    raw_path = (payload.get("tool_input") or {}).get("file_path") or ""
    if not raw_path:
        return 0

    repo_root = Path(__file__).resolve().parents[2]
    try:
        rel = str(Path(raw_path).resolve().relative_to(repo_root))
    except (OSError, ValueError):
        return 0

    matched: list[tuple[list[str], str, str]] = []
    for patterns, docs, trigger, extra in DOC_MAP:
        if any(_matches(rel, p) for p in patterns):
            matched.append((docs, trigger, extra))

    if not matched:
        return 0

    print(f"[doc-map-nudge] edited {rel}. Per CLAUDE.md doc-map:", file=sys.stderr)
    for docs, trigger, extra in matched:
        joined = ", ".join(docs)
        print(f"  if change touches: {trigger}", file=sys.stderr)
        print(f"  sync: {joined}", file=sys.stderr)
        if extra:
            print(f"  also: {extra}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
