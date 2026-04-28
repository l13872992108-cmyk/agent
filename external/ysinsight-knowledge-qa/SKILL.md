---
name: ysinsight-knowledge-qa
description: 悦数洞察知识库（YS知识库 / YS本地知识库 / ys知识库 / 悦数知识库）。当用户提到这些关键词或提出可以从本地知识库回答的问题时调用，使用提供的脚本访问 REST API 端点。
---

# 悦数洞察知识库

## ⚠️ Required Environment Variable

**`YSINSIGHT_KNOWLEDGE_QA_TOKEN`** must be set before invoking — requests without it will fail with `401 Unauthorized`.

## When to Invoke

Trigger when the user asks questions that can be answered from a local knowledge base:
- Domain-specific queries about data stored in the knowledge base
- Questions phrased as "what is...", "which...", "how many...", etc.

## Invocation

### Step 1: Try the provided script first

The script is at `scripts/knowledge_qa.py` within this skill's directory:

```bash
python3 scripts/knowledge_qa.py --question "user question"
```

### Step 2: If the script fails, read it for reference

If the script is unavailable, read `scripts/knowledge_qa.py` for the exact HTTP request format and implement the same logic inline. The REST endpoint is a single POST to `/api/v1/qa`.

## Environment Variables

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `YSINSIGHT_KNOWLEDGE_QA_URL` | No | `http://localhost:9000` | Server base URL |
| `YSINSIGHT_KNOWLEDGE_QA_TOKEN` | **Yes** | *(none)* | Bearer token, must match server's `MCP_AUTH_TOKEN` |
| `YSINSIGHT_KNOWLEDGE_QA_TIMEOUT` | No | `600` | Timeout in seconds |

## Result Handling

- **Exit with output** — Success.
- **TimeoutError / Exit 2** — Query took longer than `YSINSIGHT_KNOWLEDGE_QA_TIMEOUT`. Retry with the **exact same question** — the knowledge base has a result cache; identical requests are much faster on retry. If still timing out, try a more specific question.
- **HTTPError / Exit 1** — Server unreachable or auth failed. Common cause: `YSINSIGHT_KNOWLEDGE_QA_TOKEN` is missing or incorrect. Check `YSINSIGHT_KNOWLEDGE_QA_URL` and `YSINSIGHT_KNOWLEDGE_QA_TOKEN`.
- **Empty output** — Knowledge base found nothing relevant. Suggest rephrasing.

## NEVER

- Do NOT reduce `YSINSIGHT_KNOWLEDGE_QA_TIMEOUT` below 600s
- Do NOT call without `YSINSIGHT_KNOWLEDGE_QA_TOKEN` set — every request requires Bearer authentication

## Important Notes

- The knowledge base is slow by design (1–5 minutes for complex queries). Just wait.
- The MCP server must be started separately before use.
