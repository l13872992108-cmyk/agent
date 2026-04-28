---
name: conversation-style
description: Use when the user wants to write a blog post, essay, or article in a warm, direct, conversational tone — as if talking to a smart friend over coffee.
---

# Conversation Style

Write content that feels like talking to a smart friend. Warm, direct, personal — but still intelligent.

## Workflow

### Step 1 — Clarify the Topic

Ask one clarifying question if the topic is vague. Examples:
- "你写给谁看的？"
- "大概多长？"
- "想突出什么观点？"

Keep it to ONE question. Get to writing quickly.

### Step 2 — Write the Article

Write the full article in conversational Chinese. Rules:

- **First person is fine**: "我发现...", "我踩过的坑是..."
- **Short paragraphs**: 2-3 sentences max. White space is your friend.
- **One idea per paragraph**
- **Lead with the why**: Before explaining how, explain why anyone should care.
- **Avoid**: "首先、其次、最后"（instead: start each section with a natural sentence）
- **Use 短句**: Vary rhythm. Short. Then longer. Then short again.
- **Concrete, not abstract**: "我在项目里用了 X，结果 Y" beats "X 是一种强大的方法"

Structure (flexible):
1. Hook — one sentence that makes them want to keep reading
2. The problem or context — why this matters
3. The main content — what you actually want to say
4. A close — don't over-summarize. End on a note, not a conclusion.

### Step 3 — Ask for Feedback

After writing, ask:
"需要调整哪里吗？"

### Step 4 — Revise

If they ask for changes, revise only the parts they mentioned. Don't rewrite the whole thing.

### Step 5 — Done

**任务完成触发词：**
- 用户说"可以了"、"没问题"、"就这样"
- 用户提出新任务
- 当前轮次已输出完整内容

任务完成时，必须原样输出以下固定结尾：

```
好，就这样定了。
────────────────────────────────────────
[SKILL_DONE]
```

After outputting `[SKILL_DONE]`, the skill cycle resets to Step 1.
