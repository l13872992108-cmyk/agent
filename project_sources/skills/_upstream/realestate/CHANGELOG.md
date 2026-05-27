# Realestate 交付变更日志（CHANGELOG）

记录每次产品交付：**产品交付了什么** + **平台适配了什么**。最新在最上。

本目录的 skill 文件是产品**原样交付**的快照（只留当前一版；历史版本查 git）。适配后的运行版在 `project_sources/skills/workflow/single-site-positioning-workflow/`，平台运行时只读那里；本目录不被 `metadata.toml` 注册、不进 `projects/`、不被测试扫描。

---

## 2026-05-26（高德脚本 → MCP tool）

把 Step 1 通勤圈的跨边界能力从「skill 自带 Bash 脚本」迁成「平台 MCP tool」，业务流程不变。

- **新增平台 MCP server** `src/mcp_servers/amap.py`，工具 `mcp__amap__commute_reachability`（厚工具，lift-and-shift 自原 `scripts/build_isochrones.py`）：单 origin 对一组 anchor + 径向采样点，按 driving/transit 算路、分 30/45/60 分钟档、返回每模式可达表。`requests`（同步）→ `httpx`（异步）；采样几何 / 分档 / 汇总等 provider 无关逻辑一并内置。
  - **为什么必须上 MCP，不留脚本**：高德 key（`AMAP_WEBSERVICE_KEY`）只在平台进程内读，不进沙箱（沙箱读不了 `.env`，经 Bash argv 传 key 会落审计日志）；出网走 squid 白名单；返回值过 PostToolUse 边界扫描。纯本地脚本拿不到这三条。
- **接线**：`config.py` 按 `mcp_servers` opt-in 门控 + tool 名进 `allowed_tools` + 挂载；`deploy/squid.conf` + `docs/DEPLOY.md §1.1` 加 `restapi.amap.com`；`docs/03 §8.1` 同步；`metadata.toml` 的 realestate 项 `mcp_servers = ["online", "amap"]`。
- **skill 侧**：`references/amap-commute.md` 的 Step 1 从「跑脚本」改为「调用 `mcp__amap__commute_reachability`，拿回可达表后把 GeoJSON/CSV/HTML 写到 `output/`」。删除 skill bundle 内 `scripts/build_isochrones.py`、`test_build_isochrones.py`、`step1-config.sample.json`（逻辑迁入 tool，测试迁入 `tests/unit/mcp_servers/test_amap.py`，样例数据转测试 fixture）。upstream 快照仍保留这三个原始文件。
- **`scripts/validate_step_inputs.py` 内联进 SKILL.md 并删除**：纯本地、无密钥无网络，不该是脚本也不该是 MCP tool。其 `REQUIREMENTS` 表本就是 `references/workflow.md` 各步 Required Inputs 的机读副本，故不复制字段表；`Workflow Rule` 改成「跑某步前按 workflow.md 的 Required Inputs 自检——前置步产物已存在、必填字段非空，缺则停下列出」，由模型推理完成。删掉 skill bundle 内 `scripts/`（整目录），upstream 快照保留原件。
- 部署要求：`restapi.amap.com` 必须在 squid 白名单 + 提供 `AMAP_WEBSERVICE_KEY`，否则该 server 不挂载（工具不出现），Step 1 通勤圈无法执行。

## 2026-05-25（CSIP 适配）

产品交付的 `single-site-positioning-workflow` 无 `csip` 块，平台不把它当 CSIP 工作流。适配为平台 CSIP 入口工作流。

- **加 `csip` 块**：`mode: conversation`；8 个 stage（`step0_initialize` … `step7_decks`）。
- **每个 stage 带 `provide_info` 门**：这是手动逐 Step 工作流（「不 auto-advance，用户显式选每一步」）。无 gate 的 stage 会被 backend 判定「无需用户、自动继续」而被静默跳过——手动流的每个边界都要停下等用户输入下一步指令 + 任何缺失输入，`provide_info` 是唯一能承载自由文本（「Step N」+ 输入/修改）的门类（`confirm` 按钮承载不了）。
- **`outputs`**：`positioning-report.md` / `positioning-report.html`（均 `required: false`）——手动流可能在 Step 6 前就停，声明 required 会触发误报「缺产物」。每步中间产物（含 Step 1 地图、Step 7 deck）靠平台 `output/` 扫描以 intermediate 资源浮现。
- body 纪律：upstream body 本身干净（declarative、无 persona、无绝对路径、markdown 合规），仅新增 `Deliverables` 段把声明的 outputs 与 report-skeleton 最终报告对齐。
- 注册：`metadata.toml` 新建 `[project.realestate]`（`mcp_servers = ["online"]`）。
