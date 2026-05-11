⏺ 把整个跑法压成一个可复用的 prompt。直接贴给其它 AI 即可。

  # 任务：用 playwright-cli + Chrome CDP 9223 跑 datavibe 全流程 E2E，期间自动修 bug

  ## 你是谁

  你是一个有终端 + 文件编辑能力的 AI 助手。本次任务要把"用户输入研究主题 → 平台跑 datavibe 多阶段工作流 →
  出最终报告"整条链路打通，期间发现任何后端 / 前端 / 平台的 bug 或不合理设计就**直接修**，不要只是报告。

  ## 系统架构（三层）

  ```
  用户 ←→ Browser(localhost:3000) ←→ datavibe-frontend (Vite+React, port 3000)
                                        ↓ HTTP + SSE
                                    datavibe-backend (FastAPI, port 8001)
                                        ↓ HTTP (/execute /continue /sessions/{id})
                                    agent-skill-platform (FastAPI + Claude Agent SDK, port 8000)
  ```

  仓库路径（按你环境修改）：

  - 平台：`/Users/<u>/programming/miao2016/agent-skill-platform`
  - 后端：`/Users/<u>/programming/miao2016/datavibe/datavibe-backend`
  - 前端：`/Users/<u>/programming/miao2016/datavibe/datavibe-frontend`

  权威文档：

  - `agent-skill-platform/docs/01.index.md` — 文档索引
  - `agent-skill-platform/docs/06.api-integration-guide.md` — 业务方接入契约（端点、响应模型、轮询节奏）
  - `agent-skill-platform/docs/02.csip-protocol.md` — CSIP 协议（stage / gate / status / user_action）

  读这两份文档就能理解：平台跑的是 CSIP 协议——LLM 每轮在末尾追加 `[STATE: stage=... status=...
  user_action=... gate=...]` marker，平台解析后把 `session_state` 暴露给业务方。datavibe skill 有 6 个
  stage（requirement_clarification / research_outline / web_hypothesis_research / knowledge_query (3.5) /
  social_deep_dive / evidence_report / final_report），其中 4 个有 gate（gate_summary / gate_outline /
  gate_hypothesis / gate_knowledge_fallback / gate_report）。最后一个 gate 确认后会写出
  `output/final_report.md` 和 `output/report.html`。

  ## 启动三服务

  每条单独终端窗口（或全部 `&` 后台 + tee 到 log）。

  ```bash
  # Platform (8000)
  cd /Users/<u>/programming/miao2016/agent-skill-platform && \
    uv run uvicorn src.api.main:app --host 0.0.0.0 --port 8000 --reload

  # Backend (8001)
  cd /Users/<u>/programming/miao2016/datavibe/datavibe-backend && \
    uv run python -m src.main > /tmp/datavibe-backend.log 2>&1 &

  # Frontend (3000)
  cd /Users/<u>/programming/miao2016/datavibe/datavibe-frontend && \
    npm run dev > /tmp/datavibe-frontend.log 2>&1 &
  ```

  健康检查（三条都要 200）：

  ```bash
  curl -s http://localhost:8000/health
  curl -s http://localhost:8001/health
  curl -s -o /dev/null -w "%{http_code}\n" http://localhost:3000
  ```

  ## Chrome CDP 9223 — 必须有可见窗口

  **坑提示**：Chrome 用 `--user-data-dir=...` + `--remote-debugging-port=9223` 启动时，如果没指定初始
  URL，可能不创建可见窗口（System Events 看不到任何 window）。这种 Chrome 你看不到，但 Playwright 能
  attach 操作。**务必带 `--new-window <URL>` 启动**，确保窗口可见。

  ```bash
  # 如果 9223 已被占且对应 Chrome 无可见窗口，先关掉再重启：
  playwright-cli close 2>/dev/null
  PID_9223=$(lsof -nP -iTCP:9223 -sTCP:LISTEN 2>/dev/null | awk 'NR==2{print $2}')
  [ -n "$PID_9223" ] && kill "$PID_9223" && sleep 1

  # 启动可见 Chrome（保留独立 user-data-dir 避免污染主 Chrome）
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' \
    --remote-debugging-port=9223 \
    --user-data-dir=/Users/<u>/.chrome-labali-no-proxy \
    --no-proxy-server \
    --new-window http://localhost:3000 \
    > /tmp/chrome-9223.log 2>&1 &
  sleep 2

  # Playwright attach
  playwright-cli attach --cdp=http://localhost:9223
  ```

  ## 驱动工作流的命令模式

  ```bash
  # 列出标签
  playwright-cli tab-list
  # 切到 localhost:3000 标签
  playwright-cli tab-select <index>
  # 拍快照（YAML 形式列出可交互元素 + ref id）
  playwright-cli snapshot
  # 用 ref 引用元素操作
  playwright-cli fill <ref> "<text>"
  playwright-cli click <ref>
  playwright-cli eval "() => location.href"  # 跑任意 JS
  # 读 console（snapshot 输出会指向最新 console log 文件）
  cat .playwright-cli/console-*.log
  ```

  每次 `snapshot` 之后从 YAML 里找 ref（如 `[ref=e93]`），下一步操作引用这个 ref。

  ## 跑流程

  1. **打开主页**：`playwright-cli goto http://localhost:3000`，snapshot
  2. **新会话**：找 "新会话" 按钮 ref，click
  3. **填 topic**：找 textbox ref（"输入研究主题——研究对象、决策目的、时间窗口…"），fill
  一个完整问题，例如：
     ```
     深圳南山区科技园周边二手房 2024-2025 年价格走势与买入时机判断
     ```
  4. **点发送**，等 SSE 通道开起来（console 里出现 `SSE open`）
  5. **走每个 gate**：等到 snapshot 显示 "确认，继续" 按钮就 click。datavibe 顺序：
     - Stage 1 gate_summary（kind=confirm）— 如果 LLM
  反问"判断对象是什么"等问题，可一次性补足背景，让它直接出 gate_summary
     - Stage 2 gate_outline（kind=confirm）
     - Stage 3 gate_hypothesis（kind=confirm，~3-5 min 网搜）
     - Stage 3.5 gate_knowledge_fallback（kind=choose，多方向 KB 查询，~5-8 min）
     - Stage 4-5 无 gate，自动推进
     - Stage 6 gate_report（kind=confirm）— 这之前会生成 `workspace/output/final_report.md` 和
  `report.html`
  6. **完成**：UI 显示资源下载链接 + 工作流 done。

  ## 监控（边跑边盯）

  三个观察点：

  ```bash
  # 1. 平台的 audit log（最权威，每个工具调用都有）
  tail -f /Users/<u>/programming/miao2016/agent-skill-platform/logs/agent_audit.log

  # 2. 后端 SSE relay log
  tail -f /tmp/datavibe-backend.log

  # 3. 前端 console
  cat /Users/<u>/programming/miao2016/agent-skill-platform/.playwright-cli/console-<latest>.log
  ```

  或起一个 Monitor（如果你的工具支持）只输出关键事件：

  ```bash
  tail -F /Users/<u>/programming/miao2016/agent-skill-platform/logs/agent_audit.log | \
    grep -E --line-buffered \
    "tool=mcp__csip|tool=Write.*final_report|tool=Write.*report\.html|tool=mcp__knowledge_qa__ask|MANIFEST_RETR
  Y|MANIFEST_DEGRADED|INJECTION|OUTPUT_PATTERN_HIT|ERROR|Traceback"
  ```

  直接查平台某个 session 的状态：

  ```bash
  curl -s http://localhost:8000/api/v1/sessions/<run_id> | python3 -m json.tool
  ```

  ## 判断"卡住"还是"还在跑"

  - 平台 audit log 30s 内还有 `tool=` 行 → LLM 在干活
  - backend log 显示 `poll #N status=running` 持续递增 → 平台还在跑
  - 都没动静且 status=error → 真挂了，看 audit log 最后几行 + `curl /sessions/{id}`

  ## 已知历史 bug — 跑之前先 grep 看是否已修

  任何一条还没修就**先修再跑**，否则流程跑不通。

  ### 1. Backend `_run_poller` done 事件早发

  文件：`datavibe-backend/src/main.py`，函数 `_run_poller`

  **症状**：Stage 1 第一轮 turn 结束时 SSE 立刻发 `done: true`，前端关掉 SSE，工作流走不下去。

  **根因**：把 platform 的 `async_status="done"`（一轮 turn 结束）误当作工作流结束。Platform 每轮 turn
  都会经历 queued → running → done，但 workflow 完成是 `result["done"] == True`。

  **正确判断**：`workflow_done = bool(result.get("done"))`。turn 结束但 workflow 未完则发 `waiting`（携带
  `user_action_required`，可能是 "none"），让前端决定下一步。

  ### 2. Frontend 消息 stage 徽标 regex fallback

  文件：`datavibe-frontend/App.tsx` SSE `message` 事件处理；`services/datavibeFormat.ts` 的
  `parseDatavibeEnvelope` + `FALLBACK_STAGE_PATTERNS = [/Stage\s+([1-7])/i]`

  **症状**：Stage 1 的 LLM 回复正文里提到 "Stage 3 中评估..."，前端把这条消息标成 "Stage 3"。

  **根因**：append 消息时没把当前 `session.sessionState` snapshot 进 message，徽标解析就 fallback 到 regex
   扫正文。

  **修复**：append message 时带上 `sessionState: session.sessionState ?? null`。

  ### 3. Frontend `session_state` 事件早停 loading

  文件：`datavibe-frontend/App.tsx` SSE `session_state` 事件处理

  **症状**：用户点"确认，继续"后，"已运行 N.Ns" 计时器立刻消失，但下一阶段还在跑。

  **根因**：backend `api_stream` SSE 重连时**第一帧总是回放上次的 session_state**（last known state，从 DB
   读）。前端原代码看到 `user_action_required != "none"` 就 `stopLoadingUi()`——但这一帧是 OLD 状态，不是新
   turn 结束。

  **修复**：去掉 session_state 事件里的早停。`waiting` / `done` 事件才是真的 turn 结束信号。

  ## 边跑边修 bug 的方法论

  1. **现象先精确描述**：UI 上看到什么、console 报什么、backend log 报什么、audit log 报什么——四层都看
  2. **定位到一层后再定位文件 + 行号**：grep 关键字符串、看符号定义
  3. **想清楚根因再动手改**：把症状链路写出来"X 触发 → Y 误判 → Z 误行为"，确认 fix 在 Y 那一层，不要在 Z
  层贴补丁
  4. **改完不要立即重跑全流程**：先 grep / curl 验证 fix 单点正确（例如 backend 改了就 `tail -f
  /tmp/datavibe-backend.log` 看下一轮 poll 行为）
  5. **HMR vs 重启**：
     - 前端 Vite 有 HMR，直接保存生效
     - 后端 `python -m src.main` 没开 reload，改完要 `pkill -TERM -f src.main && uv run python -m src.main
   &`
     - 平台 uvicorn 用了 `--reload`，自动重启
  6. **数据连续性**：修后端不会丢 session（DB 持久化）；platform 重启会清掉内存里的 SDK client 池，但
  session 元数据落 SQLite 仍可 resume

  ## 验收标准

  跑到最后必须满足：

  - 前端 UI 显示 "工作流已完成" / 资源链接可点
  - `curl http://localhost:8000/api/v1/sessions/<run_id>/resources` 返回 ≥ 2 个 resource，至少包含
  `final_report.md`（media_type=text/markdown）和 `report.html`（media_type=text/html）
  - 下载 `final_report.md` 内容 ≥ 200 字，包含与 topic 相关的关键词
  - 整个 chat 消息流里**没有**绝对路径泄漏（不出现 `/Users/`、`results/`、`resource://...`）
  - audit log 里**没有** `MANIFEST_DEGRADED`（即必填产物没真正缺失）
  - audit log 里**没有** `INJECTION_REJECTED` 或 `INJECTION_ATTEMPT`（输入侧）
  - 前端三个 bug 都不复现（loading 计时持续到下一轮 turn 真结束、徽标和 session_state 一致、整轮 SSE
  不在中途断）

  ## 起手第一步

  读 `agent-skill-platform/docs/06.api-integration-guide.md` 第 1 节和第 2 节，理解 `session_state`
  的字段语义和前端路由决策树（done / user_action_required → UI 模式映射）。再开始跑。

  要点：
  - Chrome 9223 必须用 --new-window <URL> 启动，否则窗口隐形
  - 三层 log 同时盯（audit/backend/console），定位 bug 时四层一起看（UI/console/backend/audit）
  - 改完别立即重跑，先 grep / curl 验证 fix 单点
  - 三个已知 bug 列出来让 AI 先验证是否已修，免得重新踩
