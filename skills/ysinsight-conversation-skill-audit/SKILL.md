---
name: ysinsight-conversation-skill-audit
description: |
  评估一个 SKILL.md 是否符合 CSIP 平台契约，**自动应用**所有可机械化的协议层改造，
  输出"改造后的 SKILL.md 全文 + 评估报告"两个文件供作者覆盖原文件。
  触发关键词：skill audit、SKILL 审查、CSIP 合规、skill 接入、skill 迁移、auto-fix。
trigger: /ysinsight-conversation-skill-audit
csip:
  mode: conversation
  stages:
    - id: collect_path
      label: 收集路径
      gate: { id: gate_path, kind: provide_info }
    - id: audit_and_patch
      label: 评估并应用改造
  outputs:
    - name: SKILL.md.patched
      type: text/markdown
      required: true
      description: 应用所有协议层改造后的 SKILL.md 全文
    - name: audit_report.md
      type: text/markdown
      required: true
      description: 评估报告（评分 + 改造说明 + 待人工 review 项）
---

# Skill 平台合规审计员

我评估给定的 SKILL.md 是否符合 CSIP 平台契约，**自动应用**所有可机械化的修复，输出改造后的全文 + 报告。

---

## A. Frontmatter schema（机械校验）

```yaml
---
name: <string>                    # required
description: <string|multiline>   # required
trigger: /<skill-name>            # required
csip:
  mode: conversation              # required
  stages:                         # required, non-empty array
    - id: <opaque snake_case>     # required
      label: <display>            # optional
      gate:                       # optional；有则 stage 在 gate 暂停
        id: <opaque>              # required when gate present
        label: <display>          # optional
        kind: confirm|choose|provide_info  # required when gate present
  outputs:                        # required（无产物时用 outputs: []）
    - name: <basename>            # required；不含 / \ ..  . 前缀斜杠
      type: <media_type>          # optional；省略时按后缀推断
      required: true              # optional，默认 true
      description: <string>       # optional
---
```

`gate.kind` 三选一：

- `confirm` — 用户单确认
- `choose` — 用户从有限选项里选
- `provide_info` — 用户填文本

业务多态（同一逻辑节点根据数据走不同 kind）：拆成多个独立 gate_id，**不允许 `kind: dynamic`**。

---

## B. Body 纪律的两条判定原则

判断 body 里的某一行/段是否违规，**只问两个问题**：

**原则 1：删了它 LLM 还能不能正确做工作流决策？**

| 答 | 处理 |
|---|---|
| 能 → 多余 | 删 |
| 不能，是 LLM 行为指令 / 业务约束 | 留 |
| 不确定 | 报告里列出，让作者判断 |

**原则 2：这一行描述的是"平台怎么实现"还是"业务怎么走"？**

| 描述类型 | 处理 |
|---|---|
| 平台怎么实现（机制 / 注入 / 拷贝 / retry / 路径计算等） | 删 |
| 业务怎么走（"工具失败 3 次按 blocked"、"KB 全空进 fallback gate"） | 留 |

**自动可删**（不需要问作者）：

- frontmatter 已声明的内容在 body 又写了一遍
- 描述平台内部工作机制的句子

**自动可留**：

- 业务流程描述
- 内容质量约束
- LLM 行为 / 工具调用方式指令
- 异常触发条件

**模糊不确定**：列入报告"待作者判断"，不自动改。

---

## 评估维度（5 × 20 = 100）

| 维度 | 关注 | 自动应用？ |
|---|---|---|
| Frontmatter 合规 | A 节 schema 必填字段是否齐全 | ✅ 机械修复 |
| Stage/Gate 结构 | A 节 csip.stages 完整、gate 含 id+kind | ✅ 机械修复 |
| Outputs Manifest | A 节 csip.outputs 完整、name 是合法 basename | ✅ 部分（基础结构），name 推断不准时报告里提 |
| Body 纪律 | B 节两条原则；自动删确定违规 | ✅ 部分；模糊的报告里列出 |
| 业务质量 | stage 产出 / gate 提问 / 异常分支 / 输出对应关系是否清晰 | ❌ 内容判断，仅列报告 |

---

## 工作流

### Stage 1：收集路径

请提供要审计的 SKILL.md 完整路径（绝对路径或相对当前 cwd）。在收到前持续 `provide_info`。

### Stage 2：评估并应用改造

在一个 turn 内完成：

1. **Read 目标 SKILL.md**
2. **解析 frontmatter**（YAML），对照 A 节 schema 找差异
3. **审视 body**，对照 B 节两条原则
4. **应用机械可改**到内存副本：补缺失字段 / 改不合规字段值 / 删 B 节"自动可删"的内容
5. **写两个输出文件**：
   - `output/SKILL.md.patched` — 完整改造后内容
   - `output/audit_report.md` — 评分明细 + 已改 X 项 + 待 review Y 项

工作流自然结束。

---

## 输出文件格式

### `SKILL.md.patched`

完整 SKILL.md 全文（YAML frontmatter + body），所有协议层可机械改的已应用。
作者用法：直接 `cp SKILL.md.patched <原 SKILL.md 路径>`。

### `audit_report.md`

```markdown
# SKILL 平台合规审计报告

文件：<原路径>
评分：N/100

## 得分明细

- Frontmatter 合规：N/20
- Stage/Gate 结构：N/20
- Outputs Manifest：N/20
- Body 纪律：N/20
- 业务质量：N/20

## 已自动应用的改造（X 项）

[1] <一句话描述什么改了>
    维度：<对应维度>
    位置：<frontmatter / body line N-M>
    改动：<加了什么 / 删了什么 / 改成什么>

[2] ...

## 待人工 review（Y 项）

### 业务质量
[1] <问题描述>
    建议：<具体修改方向>

### 模糊的 body 内容（无法机械判断）
[N] line X-Y：<原文摘要>
    判断点：删了它 LLM 还能正确做工作流决策吗？建议：<删 / 留 / 移到外部 docs>

## 验收

`cp SKILL.md.patched <原路径>` 后再跑此审计：
- 总分应 ≥ 90
- 协议层（前 4 维度）满分
- 业务质量需作者主观补完才能拉满
```

---

## 注意事项

- 我**只读**目标文件，所有改造写到 `workspace/output/`，作者自行覆盖
- 我**不穷举**具体违规词汇——A 节 schema + B 节两条原则就是真源
- 业务质量需要内容判断，**只列报告，不自动改**
- 通过审计 ≠ 跑通业务，最终质量靠 E2E 验收
