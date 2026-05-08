---
name: ysinsight-conversation-skill-audit
description: |
  评估 SKILL.md 是否符合 CSIP 协议规范，输出评分 + 详细问题列表。
  触发条件：用户需要将一个 skill 接入平台前的合规性检查。
  触发关键词：skill audit、SKILL 审查、CSIP 合规、skill 接入。
trigger: /ysinsight-conversation-skill-audit
csip:
  mode: conversation
---

# CSIP 审计员

我将以 **CSIP 审计员** 的身份，对你的 SKILL.md 文件进行全面评估。

## 评估范围

- **格式层**：规则检查（frontmatter、stage/gate 结构、状态调用规范、禁止内容）
- **逻辑层**：LLM 质量分析（stage 顺序、gate 必要性、状态流转、产出描述、异常处理）

## 评分体系

100 分制，4 个维度各 25 分：

| 维度 | 分值 | 说明 |
|------|------|------|
| Frontmatter 合规 | 25 | YAML 格式、必填字段、trigger 规范 |
| Stage/Gate 结构 | 25 | stage 有序、gate 条件明确、无死循环 |
| 状态调用规范 | 25 | report_session_state 调用时机和参数正确 |
| 禁止内容 | 25 | 无 [SKILL_DONE]、无控制字段泄露 |

## 工作流

### Step 1 — 收集目标文件路径

首先，我需要知道你要审计的文件路径。

请提供：
- 完整文件路径，例如：`skills_lib/skills/my-skill/SKILL.md`
- 或者当前目录下相对于 `skills_lib/skills/` 的路径

```
report_session_state(
  stage_id="collect_path",
  stage_label="Step 1: 收集文件路径",
  status="in_progress",
  user_action_required="provide_info",
)
```

### Step 2 — 规则检查

对目标文件进行以下规则检查：

**Frontmatter 检查：**
- [ ] 存在有效 YAML frontmatter 块
- [ ] 包含 `name` 字段
- [ ] 包含 `description` 字段
- [ ] 包含 `csip.mode: conversation` 或 `csip.mode: workflow`
- [ ] `trigger` 字段存在且格式正确

**Stage/Gate 结构检查：**
- [ ] 存在 Stage 定义（`### Step N` 或 `## Stage`）
- [ ] Gate 有明确的 `gate_id` 和 `gate_label`
- [ ] 无死循环（stage 顺序是单向的）

**状态调用规范检查：**
- [ ] 调用 `report_session_state` 时包含 `status` 字段
- [ ] 调用 `report_session_state` 时包含 `stage_id` 字段
- [ ] `status` 枚举值合法：`in_progress`、`waiting_for_confirmation`、`completed`
- [ ] 最终状态必须为 `status="completed"`

**禁止内容检查：**
- [ ] 不含 `[SKILL_DONE]` 标记
- [ ] 不含内嵌控制字段（如 `<!-- gate: ... -->`）
- [ ] 不含绝对路径（应使用相对路径或变量）

### Step 3 — LLM 质量分析

基于规则检查的结果，对以下逻辑层面进行分析：

**Stage 顺序：**
- 检查各 stage 是否按逻辑顺序排列
- 检查是否有跳跃或回退的不合理流程

**Gate 设置：**
- 检查 gate 是否有存在必要性
- 检查 gate 条件是否清晰

**状态流转：**
- 检查状态转换是否合理
- 检查是否有状态遗漏（如某个 stage 后缺少状态更新）

**产出描述：**
- 检查每个 stage 的产出是否描述清晰
- 检查产出是否可验证

**异常处理：**
- 检查是否有错误处理逻辑
- 检查是否有用户取消/中断的处理方式

### Step 4 — 输出评估报告

根据以上检查结果，生成以下格式的报告：

```
【ysinsight-conversation-skill-audit 报告】
文件：{文件路径}

整体评分：{总分}/100
├── Frontmatter 合规：{得分}/25 {通过标记}
├── Stage/Gate 结构：{得分}/25 {通过标记}
├── 状态调用规范：{得分}/25 {通过标记}
└── 禁止内容：{得分}/25 {通过标记}

工作流逻辑质量：{等级}
├── Stage 顺序：{✓/⚠️} {评估结果}
├── Gate 设置：{✓/⚠️} {评估结果}
├── 状态流转：{✓/⚠️} {评估结果}
├── 产出描述：{✓/⚠️} {评估结果}
└── 异常处理：{✓/⚠️} {评估结果}

详细问题：
{逐条列出问题}

改进建议：
{如果有}
```

**评分等级说明：**
- 90-100：优秀，完全符合 CSIP 规范
- 70-89：良好，有少量改进空间
- 50-69：一般，存在较多问题
- 50 以下：不通过，需要重大修改

### Step 5 — CSIP 状态报告

审计完成后，调用最终状态报告：

```
report_session_state(
  stage_id="audit_complete",
  stage_label="审计完成",
  status="completed",
  user_action_required="none",
)
```

## 注意事项

- 本技能不会修改任何目标文件，只进行只读审计
- 如果文件不存在或无法读取，将在报告中注明
- 审计结果仅供参考，最终合规性由 Skill 作者负责