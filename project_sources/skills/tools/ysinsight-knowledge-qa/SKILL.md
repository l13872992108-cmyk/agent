---
name: ysinsight-knowledge-qa
description: 悦数洞察知识库（YS知识库 / YS本地知识库 / ys知识库 / 悦数知识库）。当需要从本地知识库获取具体答案时使用。使用完整自然语言问题，勿用关键词或多个分散查询。
---

# YS Knowledge Base

## When to Invoke

Trigger only on a **complete, self-contained question** — not keywords, not vague intent. Confirm: full sentence? only pending question (or are related ones coming)? KB likely has the answer? If any "no" → rephrase or wait.

```
❌ "API" / "deployment error" / "k8s restart"
✅ "How does authentication work in this service?"
✅ "What environment variables are required for the worker?"
```

### Merge over split (default)

KB queries are slow (1–5 min). **Merging is default; splitting needs justification.**

❌ **Hypothesis × Angle fan-out** — never split candidate hypotheses or angles on the same topic (e.g. 3 hypotheses × 4 angles = 12 calls). Merge into 1.

**Style A (preferred) — natural-language integration:**
```
❌ "API auth" + "token validation" + "timeout config"  → 3 calls
✅ "How does this service authenticate, how are tokens validated, and how is timeout configured?"  → 1 call
```

**Style B — multi-line `--question`, numbered sub-questions:**
```bash
python3 .claude/skills/ysinsight-knowledge-qa/scripts/knowledge_qa.py --question "$(cat <<'EOF'
Regarding worker service deployment:
1. What env vars are required?
2. Default port and health-check path?
3. How is the restart policy configured?
EOF
)" --database "通用社媒库"
```

**Split only when** topics are genuinely unrelated, or a later question depends on an earlier answer:
- **Sequential** for causal chains.
- **Parallel ≤3** for truly independent topics — issue parallel Bash tool calls in one message. Server allows up to 10 concurrent (Semaphore + 600s timeout); excess queues and may time out.
- **Never parallelize same-topic variants** — if all sub-questions touch the same topic, merge.

## Invocation

Both `YSINSIGHT_KNOWLEDGE_QA_URL` and `YSINSIGHT_KNOWLEDGE_QA_TOKEN` must be set.

Script path: `.claude/skills/ysinsight-knowledge-qa/scripts/knowledge_qa.py` (relative to the current skill).

```bash
export YSINSIGHT_KNOWLEDGE_QA_URL=http://your-server
export YSINSIGHT_KNOWLEDGE_QA_TOKEN=your-token

python3 .claude/skills/ysinsight-knowledge-qa/scripts/knowledge_qa.py --question "..." --database "通用社媒库"
python3 .claude/skills/ysinsight-knowledge-qa/scripts/knowledge_qa.py --list-databases
```

`--database` is **required** — without it the script exits with code 1 and prints "无法判断应查询哪个知识库". Use `--list-databases` if unsure which database to pass.

Options: `--poll-interval` (default 20s), `--max-poll-time` (default 0 = unlimited), `--show-usage` (print token usage after result).

## How It Works

`POST /api/v1/qa/async` → `job_id` → poll `GET /api/v1/jobs/{job_id}` every 20s → print `result` when `status=completed`.

## Exit Codes

- **0** — Success, output on stdout
- **2** — TimeoutError; retry with same question
- **1** — HTTPError / job failed; check URL, token, payload

## NEVER

- Skip env vars or reduce timeout below 600s
- Fan out hypothesis × angle queries — merge instead
- Parallelize >3 calls or non-independent topics
- Search for the script path with `find` / `glob` / `ls` — it's fixed at `.claude/skills/ysinsight-knowledge-qa/scripts/knowledge_qa.py`
- Send keywords or sentence fragments
