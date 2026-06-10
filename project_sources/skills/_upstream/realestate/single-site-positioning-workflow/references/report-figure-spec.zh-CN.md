# 报告图表块标准（让 MD 报告自带可视化）

## 为什么需要这份标准

之前的问题：生成的 `.md` 报告里**没有任何可渲染的图表**，只有文字和数据表，图表只是在 Step 7 里被"口头描述"。结果：

- MD 本身看不到任何图。
- 下游转 PPT / HTML 时没有确定性的图表来源，只能让模型临场猜，导致**不稳定、经常没有图**。

解决办法：**报告里每一个图，都必须以"图表块"的形式当场内嵌**，而不是留到 Step 7 再说。图表块既保证 MD 自带可视化，又给下游一份机器可读的图表规格，使 PPT / HTML 渲染稳定可复现。

## 核心规则

- 凡是 `visualization-spec.zh-CN.md` 要求出图的地方，正文必须当场放一个**图表块**，不能只写"建议用 XX 图"。
- 一个图表块 = 四件套，缺一不可：
  1. **题注**：图号 + 标题（讲人话）+ 数据层标记（事实 / 推断 / 假设）+ 来源
  2. **数据表**：Markdown 表格，永远可渲染、可审计、可追溯
  3. **预览块**：Mermaid（支持的类型）或 Unicode 条形（不支持的类型），保证 MD 里能直接看到图形
  4. **图表规格**：一个 ` ```figure-spec ` 的 JSON 块，供下游 PPT / HTML 确定性渲染真实图表
- 所有图表块的 JSON 规格还要汇总到一个 `figures.json` 清单，作为最终交付物之一。

## 图表块标准模板

````markdown
**图 4-1　核心客群容量占比**　〔推断〕　来源：Step 3 分板块有效容量表

| 客群 | 容量(套) | 占比 |
|---|---|---|
| 地缘改善置换 | 4200 | 38% |
| 业缘通勤导入 | 3100 | 28% |
| 学缘教育驱动 | 2300 | 21% |
| 跨区价格外溢 | 1400 | 13% |

```mermaid
pie showData
  title 核心客群容量占比
  "地缘改善置换" : 38
  "业缘通勤导入" : 28
  "学缘教育驱动" : 21
  "跨区价格外溢" : 13
```

```figure-spec
{
  "id": "fig-4-1",
  "title": "核心客群容量占比",
  "type": "pie",
  "data_layer": "inference",
  "source": "Step 3 分板块有效容量表",
  "unit": "套 / %",
  "data": [
    {"name": "地缘改善置换", "value": 4200},
    {"name": "业缘通勤导入", "value": 3100},
    {"name": "学缘教育驱动", "value": 2300},
    {"name": "跨区价格外溢", "value": 1400}
  ]
}
```
````

## 选型规则（先选对图，别一律画条形）

**`bar` 不是兜底默认。** 选图先看"内容语义"，按下表对号入座；选不到再考虑 bar，且 bar 只用于"少数类目的量级对比"。

| 内容语义 | 该用 | 不要用 |
|---|---|---|
| 交叉表 / 矩阵 / 覆盖度 / 强弱关系（如锚点×阈值、9大类×36子类、驱动力×子类、竞品对标、触发/抗性、需求×产品要素） | `heatmap` | ❌ bar |
| 映射 / 流向 / 来源去向（如驱动力→子类、客群→产品） | `sankey` | ❌ bar |
| 占比 / 构成 | `pie` | ❌ bar |
| 多维评分 / 适配 | `radar` | ❌ bar |
| 逐级折损 / 漏斗（容量推演） | `funnel` | ❌ bar |
| 分布 / 定位 / 空白带（竞品价格×档次、价格×面积） | `scatter` | ❌ bar |
| 逐级增减 / 情景（去重、价格四情景） | `waterfall` | ❌ bar |
| 层级容量占比（分板块/分客群容量） | `treemap` 或 `pie` | ❌ bar |
| 趋势 / 时间序列 | `line` | ❌ bar |
| **地理可达（等时圈、通勤圈、底图）** | **`external_html`（由 `build_isochrones.py` 等专用脚本直出 HTML，figure-spec 用 `path` 指向）** | ❌ bar |
| **纯事实 / 口径 / 状态 / 准备度清单** | **表格或状态块，不强做成图** | ❌ bar/任何图 |
| 少数类目的纯量级对比 | `bar` | — |

> 自检：如果一份报告里 `bar` 超过全部图的 ~30%，几乎可以肯定有"该用 heatmap/sankey/scatter/treemap/地图/表格的内容被错画成了条形"，回头改。

## 图表类型 → 渲染方式映射

下游渲染统一走 **ECharts**（`scripts/render_report_figures.py`），ECharts 原生支持下列全部类型；MD 预览块按下表选择：

| 语义/图表 | `type` | MD 预览块 | figure-spec 数据字段 |
|---|---|---|---|
| 占比 / 构成 | `pie` | mermaid `pie` | `data:[{name,value}]` |
| 条形（少数类目量级对比） | `bar` | 数据表（mermaid `xychart-beta` 可选） | `categories:[]`, `series:[{name,data:[]}]` |
| 堆叠条（构成对比） | `stacked_bar` | 数据表 | `categories`, `series:[{name,data}]` |
| 折线 / 趋势 | `line` | mermaid `xychart-beta` | `categories`, `series:[{name,data}]` |
| 四象限 | `quadrant` | mermaid `quadrantChart` | `xName,yName,xSplit,ySplit,items:[{name,x,y}]` |
| 雷达（适配/评分） | `radar` | 数据表 | `indicators:[{name,max}]`, `series:[{name,data:[]}]` |
| 漏斗（容量推演） | `funnel` | 数据表（递减） | `data:[{name,value}]` |
| 散点（竞品定位/空白带） | `scatter` | 数据表 | `xName,yName,series:[{name,data:[[x,y,size?,label?]]}]` |
| 瀑布（去重/价格情景） | `waterfall` | 数据表 | `categories`, `values:[]`（升降以正负表示，脚本自动累加） |
| **热力 / 矩阵** | `heatmap` | 数据表（行列交叉） | `xCategories:[]`, `yCategories:[]`, `data:[[xIdx,yIdx,value]]`, `min`, `max` |
| **映射 / 流向** | `sankey` | mermaid `flowchart` 或数据表 | `nodes:[{name}]`, `links:[{source,target,value}]` |
| **层级容量** | `treemap` | 数据表 | `data:[{name,value,children?}]` |
| **外部 HTML（等时圈、高德底图、任何非 echarts 渲染）** | `external_html` | 数据表 + 截图（可选） | `path:"outputs/xxx.html"`（必填，相对 figures.json 的路径） |

说明：

- **真正保证"MD 自带可视化"的是数据表 + figure-spec，不是 Mermaid。** Mermaid 只是尽力而为的预览：`pie`/`quadrantChart`/`flowchart` 较稳，`xychart-beta` 仍是实验特性，部分渲染器（含某些 GitHub 场景）可能不显示。真实图由 figure-spec → ECharts 出。
- 雷达 / 漏斗 / 散点 / 热力 / 瀑布等，MD 里用**数据表**保证可见（不要全用 Unicode 条形，否则报告看起来"全是条形"），真实图由 figure-spec → ECharts 渲染。
- 偶尔用 Unicode 条形点缀单条量级即可：`地缘改善 ████████░░ 38%`，但不要当成所有图的统一预览。

## 新类型示例（heatmap / sankey 数据形状）

矩阵类一律用 `heatmap`，`data` 是 `[x下标, y下标, 值]`（下标对应 `xCategories`/`yCategories`）。

> ⚠️ 字段名**必须**是 `xCategories` / `yCategories`，**不要写成 ECharts 原生的 `xAxis` / `yAxis`**——写错了渲染器会出空白图还不报错。

```figure-spec
{
  "id": "fig-2-3", "title": "驱动力 × 子类 覆盖强度", "type": "heatmap",
  "data_layer": "inference", "source": "Step 2 驱动力映射",
  "xCategories": ["置换", "通勤", "学缘", "外溢"],
  "yCategories": ["地缘改善", "大厂通勤", "学区刚需"],
  "min": 0, "max": 5,
  "data": [[0,0,5],[1,1,4],[2,2,5],[3,0,3]]
}
```

映射/流向用 `sankey`，`links.source/target` 用 `nodes` 里的 `name`：

```figure-spec
{
  "id": "fig-2-4", "title": "驱动力 → 核心客群", "type": "sankey",
  "data_layer": "inference", "source": "Step 2 驱动力映射",
  "nodes": [{"name":"通勤驱动"},{"name":"置换驱动"},{"name":"大厂通勤客"},{"name":"地缘改善客"}],
  "links": [
    {"source":"通勤驱动","target":"大厂通勤客","value":6},
    {"source":"置换驱动","target":"地缘改善客","value":8}
  ]
}
```

等时圈 / 高德底图 / 任何非 echarts 的可视化用 `external_html`，`path` 是相对 `figures.json` 的 HTML 路径，索引页用 iframe 嵌入：

```figure-spec
{
  "id": "fig-3-1-isochrone", "title": "等时通勤圈（30/45/60 分钟，自驾+公交）",
  "type": "external_html",
  "path": "outputs/step1-isochrone.html",
  "data_layer": "fact",
  "source": "高德路径规划 driving + transit · 12 方向 × 5 环采样后线性插值边界",
  "unit": "分钟",
  "caption": "自驾 30 分钟覆盖 CBD 边缘，公交需 50+ 分钟，锚定自驾客群"
}
```

- `path` 必填，相对路径（`outputs/...`），渲染索引页用 iframe 嵌入。
- HTML 由专用脚本产出（如 `build_isochrones.py --output-html`），不走 echarts。
- PPT 引用方式：把 HTML 截图嵌入 PPT 页，或在含交互的交付物里直接 iframe，详见 `ppt-step7-spec.zh-CN.md`。
- audit_outputs.py 会校验 `path` 字段；缺 path 直接 FAIL。

## 数据层标记规范

- 题注用〔事实〕〔推断〕〔假设〕标出该图主体数据的来源层。
- 在 figure-spec 里用 `"data_layer": "fact|inference|hypothesis"`。
- 渲染时：事实=实色，推断=半透明/斜纹，假设=虚线/浅色（由渲染脚本按 data_layer 自动着色）。
- 混合来源的图，在 note 里说明哪部分是推断/假设。

## figures.json 清单（交付物）

把全报告所有图表块的 figure-spec 收进一个数组，存为 `figures.json`：

```json
[
  { "id": "fig-4-1", "type": "pie", "...": "..." },
  { "id": "fig-5-2", "type": "scatter", "...": "..." }
]
```

用途：

- `scripts/render_report_figures.py figures.json -o report-figures.html` 一键渲染全部图为**自包含 HTML**（ECharts CDN），这就是稳定的 HTML 可视化交付物。
- 同一份 figures.json 也是 Step 7 单份 PPT 取图的唯一图源——PPT 每页用图直接引用 `figure id`，不再临场造图。

## 落地约束（必须遵守）

- 每个分析步骤（Step 1-6）和报告每一章，至少内嵌一个图表块，并把其 figure-spec 加进 figures.json。
- 图号统一为 `图 <章号>-<序号>`，figure-spec 的 `id` 为 `fig-<章号>-<序号>`，两者一一对应。
- 禁止只在 Step 7 里出现"拟用图表"而正文无图——图必须在产出当步就内嵌。
- 禁止图表数据与正文数据表对不上：预览块、数据表、figure-spec 三者数值必须一致。
