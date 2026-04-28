# 写给开发者的 Agent Skills 入门指南

你有没有过这种感觉：每次让 AI 帮你写代码，它都能做，但总觉得差点意思——它不了解你的项目、不懂你定下的规矩、不记得你们团队的习惯做法。

Agent Skills 就是来解决这个问题的。它让你把"这个项目怎么搞"的文档，直接喂给 AI，让 AI 在每次对话里都加载这些知识。

听起来很美好对吧？我们来看看它到底怎么工作的。

## 从一个例子开始

先跑一下这个例子，感受一下：

```bash
uv run src/run_conversation_skill.py
```

你看到了什么？Claude 加载了一个叫 `conversation-style` 的 skill，然后按照 skill 里的指令执行。

这就是整个系统的核心：**写好 SKILL.md，Claude 自动加载并遵守。**

## 两种方式找到你的 Skill

你的 skill 放在哪里，取决于你想让它在哪个范围生效：

```
项目级别: .claude/skills/<name>/SKILL.md
用户级别: ~/.claude/skills/<name>/SKILL.md
```

放在项目目录里，只有这个项目能用。放在用户目录里，所有项目都能用。

## 三个配置让 Skill 生效

```python
options = ClaudeAgentOptions(
    cwd=str(project_root),
    setting_sources=["project"],  # 告诉 SDK 去哪里找 skills
    allowed_tools=["Skill", "Read", "Bash", "WebSearch", "WebFetch"],
    permission_mode="acceptEdits",  # 自动授权
)
```

`setting_sources=["project"]` 这一行很关键。它决定了 Skill 的加载范围——项目、用户、还是两者都要。

`allowed_tools` 是最小权限原则的体现。你不需要给 Claude 开所有权限，按需开启就够了。

## 写一个自己的 Skill

Skill 的核心是一个 `SKILL.md` 文件。格式很简单：

```markdown
---
name: my-skill
description: Use when [什么时候该用这个 skill]
---

# 标题

内容...
```

注意这个 `description` 字段。它不是写给人看的，是给未来 Claude 看的——当它遇到问题时，它会读这个字段来判断要不要加载这个 skill。所以要写清楚"什么时候该用"，而不是"这个 skill 做什么"。

## 为什么要用 Skill 而不是 System Prompt

你可能想：我直接在 system prompt 里写规则不就行了？

当然可以。但 System Prompt 是"说一次管整个对话"，而 Skill 是"需要的时候才加载"。而且 Skill 可以复用——同一个 skill 可以被多个项目、多个场景调用，不用每次都复制粘贴一长串 prompt。

另一个好处是：Skill 文件是静态的，你可以用 Git 管理它们，看到历史变更，而 system prompt 往往是运行时动态生成的。

## 对话式 Skill 的特点

conversation-style 是一个"对话式完成"的 skill——它不是接收一段文字然后改写就结束，而是引导用户完成一篇文章。工作流程：

1. **澄清主题** — 问一个澄清问题（如果需要）
2. **写全文** — 按对话风格写完整文章
3. **问是否调整** — "需要调整哪里吗？"
4. **修改** — 只改用户说的部分
5. **完成** — 用户确认满意才结束

## Session 管理

ClaudeSDKClient 维护一个长连接的 CLI 子进程，全程保持同一个 session：

```python
async with ClaudeSDKClient(options=options) as client:
    await client.query("写一篇关于AI的文章")      # 第一轮
    await client.query("第三段再短一点")         # 第二轮，自动记得上下文
```

服务重启后，可以用 session_id 恢复：

```python
resume_options = ClaudeAgentOptions(
    resume=saved_session_id,  # 恢复历史
    ...
)
```

## 下一步

想深入？看看官方文档：https://code.claude.com/docs/en/agent-sdk/skills

或者直接改这个项目里的 `conversation-style` skill，改成你自己想要的行为，然后跑一遍 `run_conversation_skill.py` 看看效果。学习一个东西最好的方式就是动手改它。
