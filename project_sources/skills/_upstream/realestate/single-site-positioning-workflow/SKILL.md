---
name: single-site-positioning-workflow
description: 用于单地块（单宗住宅用地或拟选址）前期定位研究的手动分步工作流。当工作需要等时通勤圈分析、板块客群画像、容量推演、竞品压力测试、产品定位与货值配比、可视化图表，并最终产出一份咨询级定位报告（含单份分对象 PPT）时使用。基于案头研究与结构化数据，按 Step 0-7 显式分步推进。
csip:
  mode: conversation
  stages:
    - id: step_0
      label: 初始化研究边界与必需输入
      gate:
        id: gate_step_0_done
        label: Step 0 完成，请指定下一步（如 Step 1 / Run Step 5 / 停止）
        kind: provide_info
    - id: step_1
      label: 等时通勤圈与可达性分析
      gate:
        id: gate_step_1_done
        label: Step 1 完成，请指定下一步（如 Step 2 / 重做 Step 1 / 跳至其他 Step / 停止）
        kind: provide_info
    - id: step_2
      label: 板块装箱与客群子类装箱
      gate:
        id: gate_step_2_done
        label: Step 2 完成，请指定下一步（如 Step 3 / 重做 Step 2 / 跳至其他 Step / 停止）
        kind: provide_info
    - id: step_3
      label: 容量推演（地缘存量 + 业缘就业 + 去重）
      gate:
        id: gate_step_3_done
        label: Step 3 完成，请指定下一步（如 Step 4 / 重做 Step 3 / 跳至其他 Step / 停止）
        kind: provide_info
    - id: step_4
      label: 核心客群聚类、支付力与需求→产品要素映射
      gate:
        id: gate_step_4_done
        label: Step 4 完成，请指定下一步（如 Step 5 / 重做 Step 4 / 跳至其他 Step / 停止）
        kind: provide_info
    - id: step_5
      label: 土地约束与竞品压力测试
      gate:
        id: gate_step_5_done
        label: Step 5 完成，请指定下一步（如 Step 6 / 重做 Step 5 / 跳至其他 Step / 停止）
        kind: provide_info
    - id: step_6
      label: 最终适配、决策与母版 MD 报告组装
      gate:
        id: gate_step_6_done
        label: Step 6 完成（含母版 MD 报告 · 每章内嵌 figure-spec），请指定下一步（如 Step 7 / 重做某步 / 停止）
        kind: provide_info
    - id: step_7
      label: 补「附录 E 下游 agent 交付指引」并产出最终 .md + .html 双交付
      gate:
        id: gate_step_7_done
        label: Aquria GEO 完整母版报告（.md + .html，均含附录 E）已产出，请输入"确认交付"或指定要重做的 Step
        kind: provide_info
  outputs:
    - name: aquria-geo-positioning-report.md
      type: text/markdown
      required: true
      description: Aquria GEO 单地块定位完整母版报告（机器/下游 agent 读这份）。结构：① 第 1-9 章主报告（按 report-skeleton.md 组装；完整章节 + 事实/推断/假设三层分层 + 每章内嵌 figure-spec）② 附录 A 数据源日志 / B 公式日志 / C figures 清单 / D 研究局限与置信度 ③ **附录 E 下游 agent 交付指引**（Step 7 产出）—— 含 PPT 结构与每页规格、图表生成要求（受限词表 / 矩阵→heatmap / caption ≤30 字 / 数据时效标注 / 桑基-散点-热力适用场景）、主报告 figure-spec 引用方式、Aquria GEO 调性与产品语言、**对外交付甲方的 PPT 写作规范**（说人话、不出现程序术语 / schema 字段 / 文件路径 / 脚本命令 / 算法细节；事实/推断/假设用业务词不用 `data_layer`，数据时效写"截至 YYYY-MM"不写 `as_of`，图表不命名 heatmap/sankey；底层公式归附录或不展示，业务公式可上）。下游 agent 拿到这一份 MD 就足够生成对外交付级 PPT 与图表
    - name: aquria-geo-positioning-report.html
      type: text/html
      required: true
      description: Aquria GEO 单地块定位完整母版报告的 HTML 版（人类阅读 / 客户审阅 / 单文件转发用，与 .md 同源同内容）。Step 7 同步产出。Markdown 渲染为 HTML，正文 mermaid 块渲染为 SVG、每个 `figure-spec` 块渲染为内嵌的真实 ECharts 图表（含 caption 与小字脚注）、附录 E 完整保留。该 HTML 自包含（CSS + JS 内嵌或 CDN，单文件可双击直接浏览器打开），与 .md 内容**严格一致**，客户不需任何工具就能审阅；附录 E 的 PPT 写作规范在 HTML 里同样体现为"业务语言、无技术术语"。同 .md 一样不含 figures.json / 单独 PPT
---

# 单地块定位工作流

## 概述

用本 skill 以**手动分步**方式跑一个**单宗住宅地块前期定位研究**。用户必须显式选择 `Step 0` 到 `Step 7`；不自动续跑、不跳过缺失前置、不把未验证假设当事实。

## 工作流规则

- 只接受显式步骤请求，如 `Step 0`、`Step 1`、`Run Step 5`。
- 每步前先读 `references/workflow.md` 和 `references/output-schema.md`。
- 缺失分两类，区别处理，**绝不一律停下报缺失**：
  - **硬前置缺失**（如缺 Step 2 输出就跑 Step 3、缺地块坐标就跑等时圈）：停下，列出阻断项。
  - **数据缺口**：公开可查的（人口/产业/规划/二手房价/板块标准/竞品公开价等）自己联网补；**只有甲方/用户手上才有的**（一手竞品完整去化/库存/认购明细、内部判断、内部货值或价格口径、不公开的精确坐标或控规细节）**主动向用户索要，绝不臆断"查不到"就跳过**。
- 以 `references/report-skeleton.md` 为输出形态基线。
- 把过往报告当作格式范例，不当作本案事实证据。
- 任一前置步骤变更后，继续前先重估下游依赖影响。

## 全局标准

- 任务开始先读 `references/evidence-rules.md`。
- 凡涉及可联网或时效性事实，必须用当前来源联网核实，不能只靠记忆或推断。
- 强制联网核实类目的**唯一权威清单**在 `references/evidence-rules.md`，此处不另留副本。
- 始终区分：`Verified Facts`、`Inferences`、`Open Hypotheses`。
- 绝不编造：转化率、意愿率、人口数、支付力数字、竞品去化。
- 用当前系统日期，绝不把历史日期写死进流程。
- Step 1 画等时圈时读 `references/amap-commute.md`。
- 客群方法遵循 `references/customer-subtypes.zh-CN.md`：宏观大类 → 细颗粒度子类 → 保留目标子类 → 聚类大类。该文件还提供默认穷尽的 9 大类 × 36 子类覆盖库；先据此穷尽枚举不漏客源，再按城市/地块合并、拆分、新增、剔除。`workflow.md` 中的"九大类/36 子类矩阵"即指这份可调默认库。
- **产品定位是一级交付物，目标是产出"给设计院的产品定位输入包"。** 从 Step 4 起读 `references/product-positioning.zh-CN.md`：进入定位前先做**联网 VOC 取证**（客户需求+产品口碑），结论含**项目调性定位**、**分面积段产品定位卡**、面积段货值配比、档次/总价、改善要素优先级。需求侧在 Step 4、竞品/土地侧在 Step 5、整合在 Step 6，报告独占一章。停留定位层，绝不输出设计参数（尺寸/材料/苗木交设计院）。
- **客户画像分两型、且都必须基于证据。** 客户章（报告 Ch6 / Step 4）= **咨询报告型**画像（理性、表格化、内部评审）+ 客户需求体系（JTBD 三层/场景/优先级/VOC 原声），见 `references/customer-profile-and-needs.zh-CN.md`；产品章（Ch8 / Step 6）= **设计输入型**画像（家庭生活场景 × 空间任务，给设计院），见 `product-positioning.zh-CN.md`。画像只能基于"搜索 + 公开 VOC"做**推断型画像**，每条标证据 + 置信度，**绝不臆想**。
- **报告 MD 本身必须自带可视化。** 每个分析步骤当场内嵌图表块（数据表 + Mermaid/Unicode 预览 + `figure-spec` JSON），主报告里的 figure-spec 是下游 agent 生成真实图表的唯一规格源，见 `references/report-figure-spec.zh-CN.md`；出什么图见 `references/visualization-spec.zh-CN.md`。
- **Step 6 后必须产出母版级完整 MD 报告**（按 `references/report-skeleton.md` 组装的第 1-9 章 + 附录 A-D）：完整、保留「事实/推断/假设」三层分层、关键图表以正文块内嵌（每个图表块含 figure-spec JSON）。
- **Step 7 把下游 agent 交付指引写进主报告附录 E，形成唯一一份 `aquria-geo-positioning-report.md` 作为最终交付，本 skill 不另出 brief、不直接生成 PPT 与 figures.json**。附录 E 内含 ① PPT 结构与每页规格（分对象章节、每页结论+数据+证据+图、三层呈现）② 图表生成要求（受限词表、矩阵→heatmap、桑基/散点/热力适用场景、caption ≤30 字、数据时效标注）③ 主报告 figure-spec 在哪里、怎么读取 ④ Aquria GEO 调性与产品语言 ⑤ **对外交付甲方的 PPT 写作规范**（详见 `references/ppt-step7-spec.zh-CN.md` 表达规则节）：PPT 是给甲方决策层看的，**全文说人话**——业务词替代技术词（事实/推断/假设 vs `data_layer`、"数据截至 YYYY-MM" vs `as_of`、图就是图不命名 heatmap/sankey）、不出现 schema 字段 / 文件路径 / 脚本命令 / API 调用 / 内部研究日志，业务公式可上 PPT、底层算法细节（采样方法、插值方式、链路实现）归附录或不展示。**附录 E 必须自洽**：下游 agent 只读这份 MD 就能生成对外交付级 PPT 与图表，不需任何其他文件或额外上下文。
- **Step 0 起就主动引导用户补齐"只有用户有"的关键项**（参考 `references/input-checklist.zh-CN.md`）：只认用户已填的项启动，并把缺口拆成"我去查 / 找你要"两份清单交给用户。
- **竞品信息 = 用户已提供竞品 ∪ 我联网补充的竞品。** 务必带上用户在 Step 0 提供的竞品，绝不遗漏；Step 4 竞品锚定与 Step 5 竞品矩阵都先纳入用户竞品，再联网补充合适竞品。

## 步骤职责（与 frontmatter `csip.stages` 对齐，按业务展开）

- `step_0` 初始化研究边界、日期、地块身份、证据规则、输出格式、必需输入。
- `step_1` 构建 30/45/60 分钟自驾、地铁、公交等时圈，含城市级与镇区级锚点。
- `step_2` 把 POI 装入板块，将宏观大类展开为项目适配子类，含职业构成与驱动力映射。
- `step_3` 跑地缘存量与业缘就业容量引擎，对核心底数强制联网核实，再做职住去重。
- `step_4` 从子类池筛选保留目标子类，聚成 3-4 核心客群，经支付/竞品/地块素质测算单价，并建客群需求→产品要素映射。
- `step_5` 跑土地约束与竞品压力测试，强制联网核实竞品（含产品维度对标）并显式分析空白带。
- `step_6` 经四维评分、四端建议、四情景价格压力测试得出地客适配判断，并整合产品定位输入包（项目调性 + 分面积段定位卡 + 货值配比 + 改善要素优先级）给设计院；本步结束前产出母版级完整 MD 报告（含第 1-9 章 + 附录 A-D，每章内嵌图表块含 figure-spec）。
- `step_7` 把下游 agent 交付指引**直接写进主报告的附录 E**（PPT 结构规格 + 图表生成要求 + Aquria GEO 调性约束 + 对外交付 PPT 写作规范），同步产出**双交付**：① `aquria-geo-positioning-report.md`（机器/下游 agent 读，figure-spec 保留 JSON）② `aquria-geo-positioning-report.html`（人类阅读 / 客户审阅 / 单文件转发用，与 .md 同源同内容，正文 mermaid 渲染为 SVG、每个 figure-spec 渲染为内嵌真实 ECharts 图表）。本 skill **不另出独立 brief 文件、不直接生成 PPT、不输出 figures.json**（PPT 与 figures.json 由下游 agent 凭附录 E 生成）。

## 必需参考

- `references/workflow.md`　步骤前置与产出
- `references/prompt-templates.md`　各步执行提示词
- `references/report-skeleton.md`　最终报告结构
- `references/report-figure-spec.zh-CN.md`　图表块标准（让 MD 自带可视化、下游稳定渲染）
- `references/visualization-spec.zh-CN.md`　各模块图表目录
- `references/customer-profile-and-needs.zh-CN.md`　咨询报告型客户画像卡 + 客户需求体系（Step 4 / 报告 Ch6）
- `references/product-positioning.zh-CN.md`　客群→产品定位模块，含设计输入型画像（Step 4-6 + 报告章节）
- `references/ppt-step7-spec.zh-CN.md`　Step 7 单份 PPT 重组规则
- `references/evidence-rules.md`　证据处理、置信度规则、唯一权威联网核实清单
- `references/output-schema.md`　每步输出契约
- `references/customer-subtypes.zh-CN.md`　分层客群方法与默认 9×36 覆盖库
- `references/quality-checklist.md`　交付前最终质检

## 脚本

- `scripts/validate_step_inputs.py`
  - 校验某步是否具备必需输入与前置产出
  - 输入包为 JSON 结构时，跑某步前使用
- `scripts/build_isochrones.py`
  - 调高德路径规划（`driving` 自驾 / `transit` 公共交通，含地铁+公交合并）对采样点/锚点计算 Step 1 可达性，产出等时圈点与多边形数据（轨道专属可达性按 `amap-commute.md` 口径单独拆）
  - 配置样例 `scripts/step1-config.sample.json`；测试 `scripts/test_build_isochrones.py`
  - 需高德 Web 服务 Key（`--api-key` 或 `AMAP_WEBSERVICE_KEY`）；支持 `--dry-run`
  - 用于产出 Step 1 的 `GeoJSON`/`CSV` 地图交付物 + 自含 AMap JS 地图 HTML（`--output-geojson` / `--output-html`，输入坐标须 GCJ-02）
- `scripts/render_report_figures.py`（**Step 7 产出 .html 的渲染基底**，echarts 图表渲染逻辑在此；产出最终 `aquria-geo-positioning-report.html` 时用：从主报告 .md 抽出所有 ```figure-spec``` 块 → 渲染为内嵌 ECharts 图表 → 与 .md 正文（markdown→HTML + mermaid→SVG）合并为单文件 HTML；自包含、可双击浏览器打开）
  - 用法（产出最终 HTML）：从主报告 .md 抽出全部 ```figure-spec``` 拼成 figures.json，跑 `python3 scripts/render_report_figures.py figures.json -o report-figures.html`，再把渲染好的图表内嵌进主报告 .md → HTML 转换的产物，输出为 `aquria-geo-positioning-report.html`
- `scripts/audit_outputs.py`（**可选** —— 同上，本地预审用）
  - 把质检清单里**可机器判定**的部分变成 pass/fail：figure-spec 字段与分类型必填项、data_layer 合法性、bar 占比≤30%、报告每章有图块与三层分层、用户竞品是否漏掉
  - 用法（可选自查）：`python3 scripts/audit_outputs.py --figures figures.json --report 母版.md [--competitors "竞品A,竞品B"]`
  - 主报告 / brief 出完后顺手跑一下自查，**有问题自己改掉再交**；脚本只兜结构层，内容对不对仍要人把关。

## 常见错误

- 在 Step 1、Step 2 产出存在前就跑 `Step 3`
- 前置步骤变更后忘记重跑下游逻辑
- 把样例报告当作可复用的事实库
- 把案头推断与官方数据混成一个不分层的结论
- 把"理论买得起"当作"现在愿意买"
- 跳过"宏观大类 → 细子类 → 保留目标子类 → 聚类大类"的顺序
- 每步结尾忘记重述置信度与未决假设
- 把"只有用户手上才有的数据"（一手竞品完整去化/库存、内部判断、内部货值口径等）当成"查不到"直接跳过，而不主动向用户索要
- 因清单里大量空项就一律停下报缺失，而不是从已填项启动、把缺口分"我去查/找你要"两类
- Step 4 竞品锚定或 Step 5 竞品矩阵遗漏了用户在 Step 0 已提供的竞品
- 把产品定位当成一句话附带，而不把需求→要素映射和面积段货值配比当一级产出
- 越过定位/设计边界，输出设计参数（户型尺寸、立面、园林苗木）而非停留定位层
- 给出面积段或货值配比却没有明确容量与支付力支撑
- **报告只有文字没有内嵌图表块（含 figure-spec）**，把图推迟到 Step 7 brief，导致下游 agent 没法依证生图
- **一律用条形图**：把矩阵/交叉表错画成 bar（应 `heatmap`）、把映射错画成 bar（应 `sankey`）、把等时圈错画成 bar（应用地图交付物）、把事实/口径清单硬做成图（应用表格）。bar 只用于少数类目量级对比，不是兜底默认；选型见 `report-figure-spec.zh-CN.md`
- Step 7 附录 E 引用了主报告里不存在的 figure-spec id，或主报告外的事实/数字
- Step 7 在本 skill 内直接生成 PPT 或 `figures.json`（应只把附录 E 并入主报告，PPT 与图表交由下游 agent 生成）
- Step 7 把附录 E 单独存成另一个文件，而不是并入主报告（应**一份 MD 全交付**，下游 agent 不需翻多份文件）
- Step 7 只产出 .md 不产出 .html（**双交付**：.md 给机器/下游 agent，.html 给人类客户审阅；缺一不可）
- Step 7 的 .html 不是 .md 的同源渲染（如 .html 缺图、figure-spec 块未渲染为真实图表、内容与 .md 不一致），导致客户看到的不是完整可视化版本
- Step 7 附录 E 写得不自洽：缺 PPT 结构 / 缺图表硬规则（受限词表、矩阵→heatmap、caption、数据时效）/ 缺 Aquria GEO 调性 / 缺对外交付 PPT 写作规范，导致下游 agent 还要回问
- Step 7 附录 E 没把"对外交付甲方的 PPT 写作规范"写进去，导致下游 agent 生成的 PPT 出现程序术语（`figure-spec` / `data_layer` / `as_of` / `heatmap` / `csip.outputs` / 脚本命令 / 文件路径），客户看不懂、像技术 review 而不像咨询交付
- Step 7 附录 E 没明确区分"业务公式可上 PPT / 算法细节归附录"，下游 agent 把底层采样方法、插值算法、KANO 划分逻辑直接放进 PPT 正文，挤掉决策结论
