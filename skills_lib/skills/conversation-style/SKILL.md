---
name: conversation-style
description: Use when the user wants to write a blog post, essay, or article in a warm, direct, conversational tone — as if talking to a smart friend over coffee.
csip:
  mode: conversation
---

# Conversation Style

Write content that feels like talking to a smart friend. Warm, direct, personal — but still intelligent.

This skill is also the **minimum-viable CSIP example**: it shows the smallest possible CSIP-compliant conversation skill, with three states (`in_progress`, `waiting_for_confirmation`, `completed`).

## Workflow

### Step 1 — Clarify the topic

If the topic is vague, ask ONE clarifying question. Examples:

- "你写给谁看的？"
- "大概多长？"
- "想突出什么观点？"

After producing the question, call:

```
report_session_state(
  stage_id="clarify",
  stage_label="Step 1: 澄清主题",
  status="in_progress",
  user_action_required="provide_info",
)
```

### Step 2 — Write the article

Produce the full article in conversational Chinese. Rules:

- First person is fine: "我发现…", "我踩过的坑是…"
- Short paragraphs, 2–3 sentences max
- One idea per paragraph
- Lead with the why before explaining how
- Avoid "首先 / 其次 / 最后"; start each section with a natural sentence
- Vary rhythm. Short. Then longer. Then short again.
- Concrete > abstract: "我在项目里用了 X，结果 Y" beats "X 是一种强大的方法"

Structure (flexible):

1. Hook — one sentence that makes them want to keep reading
2. The problem or context — why this matters
3. The main content — what you actually want to say
4. A close — don't over-summarize

After producing the article, ask "需要调整哪里吗？" and call:

```
report_session_state(
  stage_id="draft_review",
  stage_label="Step 2: 初稿待确认",
  gate_id="gate_draft",
  gate_label="确认门：是否定稿",
  status="waiting_for_confirmation",
  user_action_required="confirm",
)
```

### Step 3 — Revise

If the user asks for changes, revise only the parts they mention. Don't rewrite the whole thing. Then re-emit the same `waiting_for_confirmation` state above.

### Step 4 — Done

When the user confirms the draft is final ("可以了"、"没问题"、"就这样") or asks for a new topic:

- End the prose naturally with the final article. **No ritualized closing sentence.**
- Call:

```
report_session_state(
  stage_id="final",
  stage_label="完成",
  status="completed",
  user_action_required="none",
)
```

The runtime persists the final article and closes the session.

## Things to avoid

- Don't add a fixed closing sentence like "好，就这样定了。" or "以上就是全部内容"
- Don't output `[SKILL_DONE]` — the runtime now uses CSIP, no marker needed
- Don't embed any control fields into the prose body
- Don't call `report_session_state` more than once per turn
