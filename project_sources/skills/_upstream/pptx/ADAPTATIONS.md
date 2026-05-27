# PPTX 平台适配清单（ADAPTATIONS）

upstream 原样快照在本目录（`_upstream/pptx/pptx-generator/`）；下面是**必须**在适配版（`workflow/pptx-generator/`）上始终保持的平台改造。每次重新拉 upstream 后逐条对照重应用。

> **真源**：适配后的 skill 在 `project_sources/skills/workflow/pptx-generator/`，平台运行时只读这里。本目录只存原样快照，**不被 `metadata.toml` 注册、不进 `projects/`、不被测试扫描**——改流程在 `workflow/` 改，不在这里改。

---

## 不变量清单（每次同步逐条核对）

### 1. 必带 `csip` 块（单 stage `generate`，无 gate）
- **为什么**：upstream 无 `csip` frontmatter。缺它平台不把它当 CSIP 工作流——stage / `[STATE:]` marker / `outputs` 采集全部失效。无 gate 是刻意的：让一个 turn 跑到 `completed`，契合一次性任务端点。
- **内容**：`mode: conversation`；1 个 stage `generate`；**无 gate**；`outputs` = `presentation.pptx`（`type: application/vnd.openxmlformats-officedocument.presentationml.presentation`，`required: true`）。
- **验证**：`SkillFrontmatter.model_validate(frontmatter)` 通过；无 gate；outputs 含 `presentation.pptx`。

### 2. 输出路径 = `output/presentation.pptx`
- **为什么**：平台只从 `workspace/output/<name>` 采集声明产物（系统 prompt anchor 强制）。upstream 默认写 `slides/output/presentation.pptx`，会采集不到。
- **改**：SKILL.md 生成步骤的 compile.js 写 `./output/presentation.pptx`；产物声明名与 `csip.outputs` 一致。
- **验证**：`grep -n "output/presentation.pptx" workflow/pptx-generator/SKILL.md` 命中；无残留 `slides/output`。

### 3. 不引入 soffice / pdftoppm / markitdown / Task 依赖（Phase 1 安全边界）
- **为什么**：这些在平台 bash 白名单 / allowed_tools 外（Phase 1 不放宽）。SKILL.md 不得指示模型调用它们，否则模型会反复撞策略拒绝。
- **改**：删视觉 QA 闭环、markitdown 读取、XML 编辑、子代理并发段。
- **验证**：`grep -niE "soffice|pdftoppm|markitdown|subagent|Task tool" workflow/pptx-generator/` 仅在「明确说明不可用」语境出现或全 0。

### 4. 无 persona 前缀（若 upstream 引入）
- 平台 prompt 规范要求 declarative，禁「你是 X」。upstream 当前无此问题，重新同步时核对。
