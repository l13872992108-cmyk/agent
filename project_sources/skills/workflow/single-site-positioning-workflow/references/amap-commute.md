# 高德通勤说明（canonical · 中文）

## 用途

Step 1 需要做基于地图的等时通勤圈时，读本文件。

## 坐标系（关键 · 全链都受影响）

- **所有输入坐标必须是 GCJ-02 坐标系**（高德底图坐标系），不是 WGS-84（GPS 原始坐标）。
- WGS-84 直接喂给高德路径规划 API：耗时和距离结果偏（~500 m 量级偏移）。
- WGS-84 直接喂给高德 JS 地图组件：marker / polygon 整体偏移 ~500 m，肉眼可见。
- 获取 GCJ-02 坐标推荐方式：
  1. 高德坐标拾取器 `https://lbs.amap.com/tools/picker`（最直接）
  2. 高德 POI 检索返回的坐标本身就是 GCJ-02
  3. 若手头是 WGS-84，需用标准 GCJ-02 转换公式（中国境内偏移）后再用
- 检测方法：把坐标放进高德地图 picker，标点位置和真实位置差 ~500 m 就是 WGS-84，差 < 50 m 就是 GCJ-02。

## 当前能力边界

- **通勤可达性是平台工具 `mcp__amap__commute_reachability`**：单 origin 对一组锚点（+ 径向采样点），按 driving / transit 返回每个目标的行程时长与所落的阈值档，是一张分模式可达表。**不要 shell 出去跑路径脚本。**
- 工具只测**现状路网**；规划路网（新地铁 / 新路）的影响是分析师在返回表之上叠加的判断层。
- 不要假设存在直接的公开"等时圈 API"，除非运行时重新核实确认。
- 推荐做法：
  - driving / transit 可达性由 `mcp__amap__commute_reachability` 一次性返回（高德 `transit` 已含地铁+公交，合并返回）
  - 用 12 方向 × 多环采样点的行程时长（同一工具返回）勾画等时圈多边形

## 推荐流程

1. 定义地块坐标（**GCJ-02**）与时间阈值：30、45、60 分钟。
2. 构建候选点集 / 锚点集 + 多环采样距离（如 4/8/12/16/20 km）。
3. 查询行程时长：自驾、公共交通（高德 `transit`，含地铁+公交合并）。
4. 各模式时长分开保留。
5. 按阈值分档归组。
6. 生成：
   - 可达性表（CSV）
   - 等时圈多边形（GeoJSON，每个时间档一个 polygon）
   - 自含 AMap JS 地图（HTML，可交互、可切换模式）

## 必需区分

- 现状路网 vs 规划路网
- 自驾 vs 公共交通
- 实测路径结果 vs 分析师判断
- 锚点校验 vs 全面采样近似

## 关于"地铁 vs 公交"的口径说明（重要）

- 方法层（`workflow.md` / `prompt-templates.md`）要求把**自驾 / 轨道(地铁) / 公交**三类分拆，因为轨道邻近度对住宅定位是独立价值信号。
- 但高德 `transit` 路径规划返回的是**公共交通合并结果（含轨道+地面公交）**，`mcp__amap__commute_reachability` 因此只给 `driving` + `transit` 两类。
- 所以落地口径是：工具给"自驾 + 公共交通(合并)"作为原始可达性；**轨道专属可达性**由 transit 路径的换乘明细（哪几段走轨道）或单独的轨道站点邻近度校验得出，再在报告里分列为第三类。不要因为工具只给两类就把方法降到两类。

## Step 1 最小交付物

- 地块坐标记录
- 锚点可达性表
- 各模式阈值分档
- 地图边界推导方式说明
- 若输出为锚点级而非全面采样，需加风险说明

## 用工具产出 Step 1 交付物

`mcp__amap__commute_reachability` 返回锚点 + 采样点的分模式可达表（GCJ-02 坐标）。拿到表后由模型把三类交付物写进 `output/`：

- 锚点可达性表（CSV）—— 每锚点 × 每模式时长 + 阈值档
- 等时圈多边形（GeoJSON，每模式每档一个闭合 polygon，由采样点耗时勾画）
- 自含 AMap JS 地图（HTML，自驾 / 公交可切换、3 档颜色 legend），直接浏览器打开

> 工具在平台进程内读高德 key、出网走平台白名单；skill 自身不跑脚本、不碰 key。所有坐标须 GCJ-02（见上文坐标系一节）。

该等时圈 HTML 作为 `external_html` 图登记进母版报告附录 C「图表清单」（figure-spec 用 `path` 指向）：

```json
{"id":"fig-3-1-isochrone","type":"external_html","title":"等时通勤圈（30/45/60 分钟）",
 "path":"output/step1-isochrone.html","data_layer":"fact",
 "source":"高德路径规划 driving + transit · 12 方向 × 5 环采样",
 "caption":"自驾 30 分钟覆盖 CBD 边缘，公交需 50+ 分钟，锚定自驾客群"}
```

`external_html` 类型详见 `report-figure-spec.zh-CN.md`。PPT 引用方式见 `ppt-step7-spec.zh-CN.md`。
