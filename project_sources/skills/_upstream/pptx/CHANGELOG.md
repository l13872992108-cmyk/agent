# PPTX 套件变更日志（CHANGELOG）

记录 upstream 来源 + 每次适配/重新同步：**upstream 改了什么** + **平台适配了什么**。最新在最上。

本目录的 skill 文件是**第三方 OSS 原样快照**（只留当前一版；历史版本查 git）。适配后的运行版在 `project_sources/skills/workflow/pptx-generator/`，平台运行时只读那里；本目录不被 `metadata.toml` 注册、不进 `projects/`、不被测试扫描。

> **与 datavibe / realestate 的区别**：那两个是 YS 自家产品周期性重交付；本套件是**第三方开源 vendored**。重新同步 = 重新拉 upstream 覆盖本快照，再按 `ADAPTATIONS.md` 逐条重应用平台改造。

---

## 2026-05-27（首次 vendored，Phase 1）

- **upstream 来源**：`github.com/MiniMax-AI/skills` 的 `skills/pptx-generator`，license **MIT**。拉取日期 2026-05-27（经 `~/programming/github/ppt-tools/` 中转）。
- **范围**：单 skill `pptx-generator`（create-from-scratch + edit + read 三能力的设计指导 + PptxGenJS 生成契约）。
- **平台适配（应用到 `workflow/`，见 ADAPTATIONS.md 不变量）**：
  1. 加 `csip` 块：单 stage `generate`、**无 gate**、`outputs = presentation.pptx`（→ 一个 turn 跑到 `completed`，契合 `/tasks/.../run` 一次性任务）。
  2. compile 输出路径 `slides/output/` → 平台约定 `output/presentation.pptx`。
  3. 删除平台上跑不了/用不上的段：markitdown 读取（`-m` 被 bash 策略挡）、XML 编辑现有模板、Step 7 视觉 QA 闭环（soffice/pdftoppm/子代理）、Step 5 子代理并发生成多页（Task 不可用）。
  4. references：删 `editing.md`；裁剪 `pitfalls.md`（去渲染 QA，保留 PptxGenJS 坑 + 非渲染内容自查）；保留 `design-system.md` / `slide-types.md` / `pptxgenjs.md`。
- **Phase 2（未做，备忘）**：视觉 QA 闭环，见 `docs/99.future-optimizations.md`。
- **验收**：`SkillFrontmatter` 校验通过；本地 E2E `/tasks/pptx/pptx-generator/run` 产出可打开的 .pptx。
