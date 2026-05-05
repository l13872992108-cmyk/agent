---
name: ysinsight-knowledge-qa
description: 悦数洞察知识库（YS知识库 / YS本地知识库 / ys知识库 / 悦数知识库）。当需要从本地知识库获取具体答案时使用。使用完整自然语言问题，勿用关键词或多个分散查询。
---

# 悦数洞察知识库

## ⚠️ Required Environment Variables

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
export YSINSIGHT_KNOWLEDGE_QA_URL=http://your-server:9000
export YSINSIGHT_KNOWLEDGE_QA_TOKEN=your-token
python3 scripts/knowledge_qa.py --question "Your complete question here"
```

> **Script location**: `scripts/knowledge_qa.py` (within this skill directory)

One question per call. If script unavailable, read `scripts/knowledge_qa.py` for inline implementation.

## Result Handling

- **Exit 0**: Success — output in stdout
- **Exit 2 / TimeoutError**: Retry with exact same question (cache hit is faster). If still times out, try a more specific question
- **Exit 1 / HTTPError**: Server unreachable or auth failed — check URL and token
- **Empty output**: No relevant answer — rephrase, do not retry with same wording

## NEVER

- Do NOT call without both env vars set
- Do NOT reduce timeout below 600s — knowledge base queries take 1–5 minutes; shorter timeout causes false failures
- Do NOT batch multiple questions into one call — send one complete question at a time

## Notes

- The knowledge base is slow by design (1–5 min). Just wait.
- MCP server must be started separately.