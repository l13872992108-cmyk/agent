# Datavibe HTML 风格规范（锁定 · 唯一来源）

> **唯一真源（canonical）：`project_sources/skills/_shared/datavibe/html-style-spec.md`。**
> 本规范在每个 datavibe skill 的 `references/` 下都有一份**生成副本**，供各 skill 独立运行时自包含使用（平台按整目录 symlink skill，副本必须各自物理存在）。
> **只改 canonical；改后跑 `_shared/datavibe/sync-style-spec.sh` 把它覆盖到所有副本。任何副本一律以 canonical 为准，不单独改。**
> `tests/unit/test_skill_shared_assets.py` 校验所有副本与 canonical 字节一致，漂移即 CI 失败。

本 suite 所有 HTML 交付物**必须**套用本规范，输出才能每次一致。适用范围：

- orchestrator Stage 6 的洞察报告 HTML
- 5 个工坊的赋能章节可视化 + 落地可视化模块
- Stage 7 合并交付的最终合并报告 HTML

**用法（强制）：**

1. 生成任何 HTML 前，先读本文件。
2. 把下方「字体加载」`<link>` + 「锁定 `<style>` 令牌」**原样内联**到 HTML `<head>`，不改令牌值、不新增配色、不换字体。
3. 结构用下方组件类（`.ds-*`）搭建，不自造一套 class 体系。
4. 工坊赋能章节、落地可视化模块、合并报告——**全部复用同一套令牌与组件**，不另起割裂视觉系统。

**风格定位：** 暖色人文研究报告——米白暖底 + 墨绿主色 + 赤陶强调，衬线标题 + 无衬线正文，留白充足，柔和、人文、贴近消费者洞察。对标专业咨询报告的克制，但比经典咨询蓝更暖、更有人味。

---

## 颜色语义对照表（凡正文提到颜色，一律按此语义，不按字面色名）

| 语义角色 | 令牌 | 色值 | 用在哪 |
|---|---|---|---|
| 信息 / 主色 / 正向 / 证据强 / 高价值机会 | `--primary` 墨绿 | `#355C4A` | 主标题强调、主洞察、高价值机会、正向情绪、证据强徽章、立即行动 |
| 主色浅底 | `--primary-soft` | `#E4EDE6` | 表头底、强徽章底、待验证机会浅色 |
| 风险 / 警示 / 负向 / 注意 / 陷阱 | `--accent` 赤陶 | `#B85C38` | 风险区、不确定性、负向情绪、卡点、陷阱区、关键标记 |
| 风险浅底 | `--accent-soft` | `#F3E2D7` | 风险区背景、原话引用块底 |
| 中等 / 次级强调 | `--gold` 赭金 | `#B0843A` | 证据中等徽章、中期布局、占位图框边 |
| 辅助 / 中性 / 弱 / 暂缓 / 矛盾 | `--muted` 暖灰 | `#9B9185` | 辅助信息、弱证据、暂缓项、矛盾情绪、长期验证 |
| 暖底 / 卡面 / 暖панель | `--bg`/`--surface`/`--panel` | `#F7F1E8`/`#FFFCF6`/`#F0E7D8` | 页面底 / 卡片面 / 暖色面板 |
| 文字 | `--ink`/`--ink-soft`/`--ink-faint` | `#2E2A24`/`#6A6157`/`#9B9185` | 正文 / 次要 / 注释 |

旧文案里的「蓝色系=信息」「琥珀=风险」「强=绿中=蓝弱=灰」等描述，**一律以本表为准**：信息/主→墨绿，风险/警示→赤陶，中等→赭金，辅助/弱→暖灰。

---

## 字体加载（必含，放在 `<style>` 之前）

报告字体锁定为 **Noto Serif SC（标题）+ Noto Sans SC（正文）**，经 Google Fonts 加载，跨机器一致。
把以下 `<link>` 原样放进 `<head>`；若运行环境无外网，浏览器自动回退到 `<style>` 字体栈里的系统字体（Songti SC / PingFang SC 等），不影响排版结构。

```html
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Noto+Sans+SC:wght@400;500;700&family=Noto+Serif+SC:wght@500;600;700&display=swap" rel="stylesheet">
```

---

## 锁定 `<style>` 令牌（原样内联，勿改）

```html
<style>
:root{
  /* 暖色人文 · 设计令牌（锁定，勿改） */
  --bg:#F7F1E8; --surface:#FFFCF6; --panel:#F0E7D8;
  --ink:#2E2A24; --ink-soft:#6A6157; --ink-faint:#9B9185;
  --line:#E3D9C8;
  --primary:#355C4A; --primary-soft:#E4EDE6;   /* 墨绿 · 信息/主/正向/证据强 */
  --accent:#B85C38;  --accent-soft:#F3E2D7;     /* 赤陶 · 风险/警示/负向/注意 */
  --gold:#B0843A;    --gold-soft:#F1E6CF;       /* 赭金 · 中等/次级强调 */
  --muted:#9B9185;                              /* 暖灰 · 辅助/中性/弱 */
  --font-serif:"Noto Serif SC","Source Han Serif SC","Songti SC",Georgia,"Times New Roman",serif;
  --font-sans:"Noto Sans SC","PingFang SC","Source Han Sans SC","Microsoft YaHei",-apple-system,BlinkMacSystemFont,"Helvetica Neue",Arial,sans-serif;
  --sp-1:8px; --sp-2:16px; --sp-3:24px; --sp-4:40px; --sp-5:64px;
  --radius:10px; --maxw:880px;
}
*{box-sizing:border-box;}
body{margin:0;background:var(--bg);color:var(--ink);font-family:var(--font-sans);font-size:16px;line-height:1.75;-webkit-font-smoothing:antialiased;}
.ds-report{max-width:var(--maxw);margin:0 auto;padding:var(--sp-5) var(--sp-3);}
h1,h2,h3{font-family:var(--font-serif);color:var(--ink);font-weight:600;line-height:1.3;}
h1{font-size:2.4rem;margin:0 0 var(--sp-2);}
h2{font-size:1.6rem;margin:var(--sp-4) 0 var(--sp-2);}
h3{font-size:1.2rem;margin:var(--sp-3) 0 var(--sp-1);}
p{margin:0 0 var(--sp-2);}
a{color:var(--primary);}
.ds-kicker{font-size:.8rem;letter-spacing:.12em;text-transform:uppercase;color:var(--ink-faint);margin-bottom:var(--sp-1);}
/* 封面 + 执行摘要 */
.ds-cover{border-bottom:2px solid var(--primary);padding-bottom:var(--sp-3);margin-bottom:var(--sp-4);}
.ds-summary{font-family:var(--font-serif);font-size:1.3rem;line-height:1.6;color:var(--primary);}
.ds-meta{font-size:.85rem;color:var(--ink-soft);}
/* 部分分隔：第一部分洞察 / 第二部分赋能 */
.ds-part{margin:var(--sp-5) 0 var(--sp-3);padding:var(--sp-2) 0;border-top:3px solid var(--primary);}
.ds-part__no{font-size:.8rem;letter-spacing:.12em;color:var(--accent);text-transform:uppercase;}
.ds-part__title{font-family:var(--font-serif);font-size:1.8rem;margin:.2em 0 0;}
/* 卡片 */
.ds-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:var(--sp-2);}
.ds-card{background:var(--surface);border:1px solid var(--line);border-radius:var(--radius);padding:var(--sp-3);}
.ds-card--lead{border-left:4px solid var(--primary);}
.ds-card__title{font-family:var(--font-serif);font-size:1.15rem;margin:0 0 var(--sp-1);}
/* 用户原话引用块（必须与分析文字视觉区分）*/
.ds-quote{border-left:3px solid var(--accent);background:var(--panel);padding:var(--sp-1) var(--sp-2);margin:var(--sp-2) 0;font-style:italic;color:var(--ink-soft);border-radius:0 6px 6px 0;}
/* 证据强度徽章 */
.ds-badge{display:inline-block;font-size:.72rem;font-weight:600;padding:2px 10px;border-radius:999px;}
.ds-badge--strong{background:var(--primary-soft);color:var(--primary);}
.ds-badge--mid{background:var(--gold-soft);color:var(--gold);}
.ds-badge--weak{background:#ECE6DB;color:var(--muted);}
/* 人群 / 标签 pill */
.ds-tag{display:inline-block;font-size:.78rem;padding:2px 10px;border:1px solid var(--line);border-radius:999px;color:var(--ink-soft);margin:0 4px 4px 0;}
/* 表格 / 矩阵 */
.ds-table{width:100%;border-collapse:collapse;font-size:.9rem;margin:var(--sp-2) 0;}
.ds-table th,.ds-table td{border:1px solid var(--line);padding:8px 12px;text-align:left;vertical-align:top;}
.ds-table th{background:var(--primary-soft);color:var(--primary);font-weight:600;}
/* 风险 / 不确定性区（暖色面板 + 斜体，与主内容区分）*/
.ds-zone--risk{background:var(--accent-soft);border:1px solid #E6C9B6;border-radius:var(--radius);padding:var(--sp-3);font-style:italic;color:var(--accent);}
/* 专家辩论分栏（不让读者默认选一边）*/
.ds-debate{display:grid;grid-template-columns:1fr 1fr;gap:var(--sp-2);}
.ds-debate__col{background:var(--surface);border:1px solid var(--line);border-radius:var(--radius);padding:var(--sp-2);}
.ds-debate__col--a{border-left:4px solid var(--primary);}
.ds-debate__col--b{border-left:4px solid var(--accent);}
/* 落地可视化：出图意向卡 + 占位图框 */
.ds-intent{background:var(--surface);border:1px solid var(--line);border-radius:var(--radius);padding:var(--sp-2);}
.ds-frame{border:2px dashed var(--gold);border-radius:8px;background:var(--gold-soft);min-height:160px;display:flex;align-items:center;justify-content:center;text-align:center;color:var(--ink-soft);font-size:.85rem;padding:var(--sp-2);}
/* 行动路线图（分阶段，不并列）*/
.ds-roadmap{display:grid;gap:var(--sp-2);}
.ds-phase{border-left:4px solid var(--muted);padding-left:var(--sp-2);}
.ds-phase--now{border-color:var(--primary);}
.ds-phase--mid{border-color:var(--gold);}
.ds-phase--long{border-color:var(--muted);}
.ds-note{font-size:.8rem;color:var(--ink-faint);border-top:1px solid var(--line);margin-top:var(--sp-4);padding-top:var(--sp-2);}
@media(max-width:600px){.ds-debate{grid-template-columns:1fr;}.ds-report{padding:var(--sp-4) var(--sp-2);}}
</style>
```

---

## 组件类速查（用哪个 class 搭哪块）

| 报告模块 | 组件类 |
|---|---|
| 整页容器 | `.ds-report` |
| 封面 / 执行摘要 | `.ds-cover` + `.ds-summary` + `.ds-meta` |
| 第一部分洞察 / 第二部分赋能 分隔 | `.ds-part`（含 `.ds-part__no` + `.ds-part__title`）|
| 核心洞察卡片组 | `.ds-grid` > `.ds-card`（主洞察加 `.ds-card--lead`）|
| 用户原话引用 | `.ds-quote`（必须用此样式，与分析文字区分）|
| 证据强度标注 | `.ds-badge--strong / --mid / --weak` |
| 人群 / 维度标签 | `.ds-tag` |
| 矩阵 / 人群×发现表 | `.ds-table` |
| 风险与不确定性区 | `.ds-zone--risk` |
| 专家辩论区 | `.ds-debate` > `.ds-debate__col--a / --b` |
| 落地可视化·出图意向 | `.ds-intent` + `.ds-frame`（占位图框，框内写出图提示词）|
| 行动路线图 | `.ds-roadmap` > `.ds-phase--now / --mid / --long` |
| 页脚标注 | `.ds-note`（如"基于内容信号推断，非精确社会学测量"）|

---

## NEVER

- NEVER 改令牌值、新增配色、换字体——风格锁定，一致性优先
- NEVER 工坊赋能章节另起一套割裂的视觉系统——复用同一套令牌与组件
- NEVER 用户原话和分析文字同样式混排——原话一律 `.ds-quote`
- NEVER 所有发现同等视觉重量——主洞察用 `.ds-card--lead`，次要不加
- NEVER 省略风险区视觉区分——必须用 `.ds-zone--risk`
- NEVER 做成数据仪表盘（满屏图表数字）——这是人文洞察报告，留白充足、结论前置
