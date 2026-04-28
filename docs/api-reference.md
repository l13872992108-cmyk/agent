# REST API 参考

## 基础信息

- **Base URL**: `http://localhost:8000`
- **文档**: 启动后访问 `http://localhost:8000/docs`（Swagger UI）
- **启动服务**: `uv run src/api/main.py`

---

## 接口总览

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/health` | 健康检查 |
| POST | `/api/v1/projects/{project_name}/conversations/{skill_name}/start` | 对话式启动 |
| POST | `/api/v1/projects/{project_name}/tasks/{skill_name}/run` | 任务式执行 |
| POST | `/api/v1/sessions/{session_id}/chat` | 继续对话 |
| GET | `/api/v1/sessions/{session_id}/result` | 获取结果 |
| GET | `/api/v1/sessions/{session_id}` | 会话元数据 |
| GET | `/api/v1/sessions` | 列出活跃会话 |
| DELETE | `/api/v1/sessions/{session_id}` | 结束会话 |

---

## 两种模式

### 对话式（Conversation）

适合需要多轮交互、用户确认的 skill（如 `conversation-style`）。

- **启动** 后返回首轮响应
- 如果 `done=false`，用 `/chat` 继续发送反馈
- 当 skill 输出 `[SKILL_DONE]` 时 `done=true`，结果自动保存到 `results/{session_id}/output.md`

### 任务式（Task）

适合一次 prompt 就能完成的 skill。

- **启动** 后执行一轮即返回
- 同样复用 session 机制，有 `session_id`
- 如果一轮内 `done=true`，结果自动保存

> 两种模式底层都调用同一个 `run_skill()`，区别仅在语义。任务式 skill 应在 SKILL.md 里设计成单轮完成。

---

## 接口详情

### 健康检查

```bash
GET /health
```

**响应:**
```json
{"status": "ok"}
```

---

### 对话式启动

```bash
POST /api/v1/projects/{project_name}/conversations/{skill_name}/start
Content-Type: application/json
```

**Body:**
```json
{
  "topic": "string, 必填"
}
```

**示例:**
```bash
curl -X POST http://localhost:8000/api/v1/projects/agent-skill-demo/conversations/conversation-style/start \
  -H "Content-Type: application/json" \
  -d '{"topic": "写一篇关于AI的文章"}'
```

**响应:**
```json
{
  "session_id": "uuid-string",
  "response": "AI 的首轮回复内容",
  "skill_loaded": true,
  "done": false,
  "duration_ms": 12500,
  "cost_usd": 0.0034
}
```

- `done=true` 表示 skill 已完成（输出了 `[SKILL_DONE]`），结果已自动保存
- `done=false` 表示需要继续对话，使用下面的 `/chat` 接口

---

### 任务式执行

```bash
POST /api/v1/projects/{project_name}/tasks/{skill_name}/run
Content-Type: application/json
```

**Body:** 同对话式（只有 `topic`）

**示例:**
```bash
curl -X POST http://localhost:8000/api/v1/projects/agent-skill-demo/tasks/conversation-style/run \
  -H "Content-Type: application/json" \
  -d '{"topic": "生成一份周报模板"}'
```

**响应:** 同对话式

---

### 继续对话

```bash
POST /api/v1/sessions/{session_id}/chat
Content-Type: application/json
```

**Body:**
```json
{
  "feedback": "string, 必填"
}
```

**示例:**
```bash
curl -X POST http://localhost:8000/api/v1/sessions/{session_id}/chat \
  -H "Content-Type: application/json" \
  -d '{"feedback": "第三段再短一点"}'
```

**响应:**
```json
{
  "response": "AI 的回复内容",
  "done": true,
  "duration_ms": 8300,
  "cost_usd": 0.0021
}
```

- 当某一轮返回 `done=true` 时，最终产物自动保存到 `results/{session_id}/output.md`

---

### 获取结果

```bash
GET /api/v1/sessions/{session_id}/result
```

**示例:**
```bash
curl http://localhost:8000/api/v1/sessions/{session_id}/result
```

**响应:**
```json
{
  "session_id": "uuid-string",
  "result": "保存的最终产物内容（Markdown）"
}
```

- 结果文件路径: `results/{session_id}/output.md`
- 404 表示该 session 尚未完成或没有保存结果

---

### 获取会话元数据

```bash
GET /api/v1/sessions/{session_id}
```

**响应:**
```json
{
  "session_id": "uuid-string",
  "skill_name": "conversation-style",
  "project_name": "agent-skill-demo",
  "model": "claude-sonnet-4-6",
  "created_at": "2026-04-28T12:00:00",
  "last_active_at": "2026-04-28T12:05:00",
  "status": "active"
}
```

`status` 取值: `active` | `completed` | `closed`

---

### 列出活跃会话

```bash
GET /api/v1/sessions
```

**响应:**
```json
{
  "sessions": [
    {
      "session_id": "uuid-1",
      "skill_name": "conversation-style",
      "project_name": "agent-skill-demo",
      "model": "claude-sonnet-4-6",
      "created_at": "2026-04-28T12:00:00",
      "last_active_at": "2026-04-28T12:05:00",
      "status": "active"
    }
  ]
}
```

> 注意：API 重启后内存中的 sessions 会丢失，但 SDK 内部的历史记录仍在 `~/.claude/projects/` 中，可通过 `resume` 恢复。

---

### 结束会话

```bash
DELETE /api/v1/sessions/{session_id}
```

**响应:**
```json
{
  "message": "Session closed",
  "session_id": "uuid-string"
}
```

---

## 完整调用流程示例

### 对话式

```bash
# 1. 启动会话
RESPONSE=$(curl -s -X POST http://localhost:8000/api/v1/projects/agent-skill-demo/conversations/conversation-style/start \
  -H "Content-Type: application/json" \
  -d '{"topic": "写一篇关于AI的文章"}')
SESSION_ID=$(echo $RESPONSE | jq -r '.session_id')
echo "Session: $SESSION_ID"

# 2. 继续对话（如果 done=false）
curl -X POST "http://localhost:8000/api/v1/sessions/$SESSION_ID/chat" \
  -H "Content-Type: application/json" \
  -d '{"feedback": "第三段再短一点"}'

# 3. 获取最终结果（当 done=true 后）
curl "http://localhost:8000/api/v1/sessions/$SESSION_ID/result"
```

### 任务式

```bash
# 1. 执行任务
RESPONSE=$(curl -s -X POST http://localhost:8000/api/v1/projects/agent-skill-demo/tasks/conversation-style/run \
  -H "Content-Type: application/json" \
  -d '{"topic": "生成一份周报模板"}')
SESSION_ID=$(echo $RESPONSE | jq -r '.session_id')

# 2. 获取结果
curl "http://localhost:8000/api/v1/sessions/$SESSION_ID/result"
```

---

## 状态码

| 状态码 | 场景 |
|--------|------|
| 200 | 成功 |
| 202 | 已接受（目前未使用） |
| 400 | 参数错误（如项目目录不存在） |
| 404 | Session 不存在 / 结果未找到 |
| 500 | 内部错误 |
