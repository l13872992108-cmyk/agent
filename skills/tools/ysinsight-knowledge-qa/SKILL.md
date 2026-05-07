---
name: ysinsight-knowledge-qa
description: 悦数洞察知识库（YS知识库 / YS本地知识库 / ys知识库 / 悦数知识库）。当需要从本地知识库获取具体答案时使用。使用完整自然语言问题，勿用关键词或多个分散查询。
---

# YS Knowledge Base

## Required Environment Variables

**`YSINSIGHT_KNOWLEDGE_QA_URL`** and **`YSINSIGHT_KNOWLEDGE_QA_TOKEN`** must both be set before invoking.

## When to Invoke

Trigger only when the user asks a **complete, self-contained question** — not keywords, not vague intent.

**Think first:**
- Is this a full sentence (not just keywords)?
- Is this the only question pending, or are there related ones coming?
- Am I confident the knowledge base has this?

If any answer is "no", rephrase or wait first.

### Good vs Bad

```
❌ "API" / "deployment error" / "k8s restart"
❌ "what about auth? and token? and timeout?"
✅ "How does authentication work in this service?"
✅ "What environment variables are required for the worker?"
```

### Multiple related questions → merge into one

```
❌ "API" + "auth" + "token"  →  3 calls
✅ "What auth methods are supported and how are tokens validated?"
```

### Multiple unrelated questions → invoke in sequence, wait for each answer first

## Invocation

```bash
export YSINSIGHT_KNOWLEDGE_QA_URL=http://your-server
export YSINSIGHT_KNOWLEDGE_QA_TOKEN=your-token

# Async polling (auto routing, real-time progress)
python3 scripts/knowledge_qa.py --question "Your complete question here"

# Specify knowledge base by description (strongly recommended)
python3 scripts/knowledge_qa.py --question "..." --database "通用社媒原始数据"

# List all available knowledge bases
python3 scripts/knowledge_qa.py --list-databases
```

> **Always prefer `--database`**: queries without it rely on fuzzy routing and may fail when multiple knowledge bases match. Use `--list-databases` to see available names first.

> **Script location**: `scripts/knowledge_qa.py` (within this skill directory)

One question per call. If script unavailable, read `scripts/knowledge_qa.py` for inline implementation.

## How It Works

1. `POST /api/v1/qa/async` → returns `job_id` immediately
2. Poll `GET /api/v1/jobs/{job_id}` every 20s (default) until `status=completed`
3. Print `result` field content

Poll interval adjustable via `--poll-interval 10` (seconds). Max total polling time via `--max-poll-time 1800` (seconds, 0=unlimited).

## Result Handling

- **Exit 0**: Success — output on stdout
- **Exit 2 / TimeoutError**: Retry with exact same question
- **Exit 3 / VerificationError**: Answer failed source-faithfulness check. Retry **once** with same question. If still fails, rephrase question
- **Exit 1 / HTTPError / job failed**: Check URL, token, payload

## NEVER

- Do NOT call without both env vars set
- Do NOT reduce timeout below 600s — KB queries take 1–5 minutes
- Do NOT batch multiple questions into one call — send one complete question at a time

## Notes

- KB queries are slow (1–5 min). Script polls with real-time progress, you won't be left hanging
- MCP server must be started separately