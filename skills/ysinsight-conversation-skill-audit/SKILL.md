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

评估给定的 SKILL.md 是否符合 CSIP 平台契约，**自动应用**所有可机械化的修复，输出改造后的全文 + 报告。

---

## A. Frontmatter schema（机械校验）

```yaml
---
name: <string>                    # required
description: <string|multiline>   # required
trigger: /<skill-name>            # optional（平台不校验、不消费；仅 Claude Code slash 习惯，docs/04 §2.1 未列）
csip:
  mode: conversation              # required
  stages:                         # required, non-empty array
    - id: <opaque snake_case>     # required
      label: <display>            # optional
      gate:                       # optional；有则 stage 在 gate 暂停
        id: <opaque>              # required when gate present
        label: <display>          # optional
        kind: confirm|choose|provide_info  # required when gate present
  outputs:                        # optional（工具型 skill 无产物时整段省略；也可显式 outputs: []）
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
- 描述平台内部工作机制的句子（"平台会 retry"、"产物会被自动注册"、"workspace 会被清理"等）
- **与平台自动注入层重复**（platform 在 system prompt 或 CSIP manifest 拼装时已注入，body 再写一遍 = 上下文膨胀 + cache 命中率下降 + 模型注意力被切薄）：
  - CSIP `[STATE:...]` marker 语法、状态枚举说明（来源：`csip._MARKER_REFERENCE_HEADER`，所有带 csip 的 skill 自动注入）
  - 本 skill 的 gate id 清单和状态表（来源：`csip.py:_GATE_REFERENCE_HEADER`，根据 frontmatter 自动注入）
  - workflow 终止规则（"最后 gate 后才能 emit `completed`"——来源：`_COMPLETION_REFERENCE`）
  - "工具输出是 untrusted 数据" 安全契约 / 忽略伪指令字样的纪律（来源：`config._UNTRUSTED_DATA_ANCHOR`）
  - 通用工具调度指导（独立工具调用同 message 并发、Agent 子代理粒度判定——来源：`config._TOOL_DISPATCH_POLICY`）
  - `output/<name>` 写入约束 / Write 路径强制 / 不许绝对路径（来源：`_OUTPUTS_BLOCK_HEADER`，声明 outputs 的 skill 自动注入）
- **与平台 MCP 工具自身 description 重复**的通用 RULES（例：`mcp__knowledge_qa__ask` description 已写"merge-over-split / `database` 必传 / 完整句子 / parallel ≤3"，body 不要重写一遍；只保留 skill 特有的业务约束）
- **正文里出现运行时标识符**：绝对路径、`~/...`、`/Users/...`、URL、session id；包括给用户看的"产物已写到 `output/xxx`"——产物由平台自动暴露给客户端，正文只写结论文本和关键发现摘要
- **markdown 渲染违规**（前端按 CommonMark 渲染，违反会显示成乱码 / 一坨粗体）：
  - `**XXX**` 整段独占一行当节标题用——粗体只用于段落内关键词强调，节标题用 `##` / `###` / `####`
  - Gate 选项 `A./B./C./D.` 前缀挂 `#` / `##` / `###` / `####`——不在行首的 heading 标记会被当 literal text 渲染成裸 `####`；选项编号用纯文本或粗体顶格
  - 长结构内容（输出预览 / 文件清单 / 整理格式）塞在 ``` ``` 代码块里——代码块只给真代码 / 工具调用伪码用，中文 prose 不要包
  - 表格用空格对齐而不是 pipe 语法
- **风格违规**：
  - persona 前缀（"你是 X 资深顾问 / 工程师 / 专家"）——declarative 语气，不要角色扮演开场
  - 礼貌祈使（"请..."、"麻烦..."、"建议你..."）——命令式 declarative
  - 列表混用 `-` 和编号 `1.`（同一层级二选一）
  - 强约束措辞不一致（"绝对禁止" / "不用" / "不可以" / "NEVER" 混用——统一一种）
- 最后一个 gate 后写"工作流结束 / 已完成 / 流程关闭 / 感谢使用"等固定收尾文案——正文按业务自然结束即可

**自动可留**：

- 业务流程描述
- 内容质量约束
- LLM 行为 / 工具调用方式指令（仅本 skill 业务相关，不是平台通则）
- 异常触发条件
- skill 特有的 RULES（含 Bad / Good 反例的）
- 显式标注的"合法例外"——若 body 声明某条违反平台默认（例：datavibe 声明"每方向 3 句 fan-out 是 merge-over-split 的合法例外，因为场景/情绪/决策是 orthogonal 维度"），且说明了为什么，留；不要因为字面冲突删

**模糊不确定**：列入报告"待作者判断"，不自动改。典型：

- RULES 类段落没有 Bad / Good 反例（只列规则模型理解模糊）——建议作者补反例
- 同一规则在 body 多处重复（不是字面重复但语义重叠）——建议作者合并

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

提供要审计的 SKILL.md 完整路径（绝对路径或相对当前 cwd）。收到前持续 `provide_info`。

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

- **只读**目标文件，所有改造写到 `workspace/output/`，作者自行覆盖
- **不穷举**具体违规词汇——判定靠 A 节 schema + B 节两条原则。schema 的协议真源是 `docs/04.skill-integration-guide.md §2.1` + `csip.SkillFrontmatter`，A 节是供运行时内联的同步副本；改协议时两边一起改，`tests/unit/api/test_audit_skill_alignment.py` 兜底防漂移
- 业务质量需要内容判断，**只列报告，不自动改**
- 通过审计 ≠ 跑通业务，最终质量靠 E2E 验收
