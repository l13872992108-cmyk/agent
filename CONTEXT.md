# Agent Skill Platform

HTTP runtime wrapping Claude Code CLI. Executes multi-turn, gate-paused Skill workflows on behalf of external clients without exposing skill implementation details.

## Language

**Skill**:
A workflow definition authored in SKILL.md. Contains stage/gate structure and operational instructions. Exposed to Claude Code; hidden from clients.
_Avoid_: workflow (too generic), agent (overloaded)

**Stage**:
Named workflow phase declared in SKILL.md frontmatter. Stage progression is entirely in SDK session context — Runtime is stateless and does not track current stage index.
_Avoid_: step, phase

**Gate**:
Confirmation point between two stages. Runtime pauses and reports `waiting_for_confirmation` until client sends confirmation feedback. Gate resolution is implicit — any non-rejecting feedback is treated as confirmation.
_Avoid_: checkpoint, milestone

**Session**:
Per-run execution context. Isolated workspace, session ID, conversation history. Persists across turns until TTL cleanup.
_Avoid_: conversation (overloaded — also used as API path segment)

**Workspace**:
Per-session copy of project files. Created by copying `projects/{name}/` at session start. Skill writes files here; not visible to clients until registered as Resources.
_Avoid_: working directory (implementation detail)

**Resource**:
File artifact produced by a Skill and registered to the Runtime. Exposed to clients via opaque `resource_id`, not file path.
_Avoid_: artifact (CSIP uses "artifact" differently), attachment

**project_meta**:
Private operator configuration directory. Contains per-project `metadata.toml` and `CLAUDE.md` overlays. Never exposed to clients.
_Avoid_: config (too generic)

**Naked mode**:
Free-form continuation after Skill workflow completes (`done=true`). Client sends `/chat` with no skill name — no CSIP, no stage machine.

**Stage machine resume**:
Continuation via `/chat` with `skill_name` present. Runtime re-initializes the stage machine for that skill in the existing session. Produces new results.

**CSIP**:
Conversation Skill Integration Protocol. Runtime-skill communication layer. Not authored by skill — declared in SKILL.md frontmatter, executed by Runtime.

## Relationships

- A **Session** belongs to one **project_name**
- A **Session** produces zero or more **Resources**
- **Naked mode** is a continuation of a **Session** after its **Skill** workflow completes
- **project_meta** is private to the operator; **Workspace** is its per-session derivative

## Flagged ambiguities

- "conversation" refers to both the `/conversations/{skill}/start` API path and the multi-turn interaction pattern — resolved: use "Skill mode" for the API path, "naked mode" for continuation
- "artifact" in CSIP means a Skill-declared file; in this platform it means a Runtime-registered Resource — resolved: use "artifact" only for CSIP layer, "Resource" for the API layer
- "session" used for both the SDK's internal session ID and the API session concept — these are the same thing

## Example dialogue

> **Dev:** "When a client calls `/conversations/{skill}/start`, does the Runtime block until `done=true`?"
> **Domain expert:** "No — it returns after one turn with `done=false` and `session_state` describing the current gate. The client polls `/chat` to advance."
> **Dev:** "What if the user wants to keep talking after `done=true`?"
> **Domain expert:** "Then the client sends `/chat` with no skill name — enters naked mode. No CSIP, just free-form Claude Code."
