# Test Studio Integration Design

**Date:** 2026-06-27
**Scope:** Test Studio page, Create Agent live preview, Traces page, browser test call recording

---

## Goal

Integrate the Test Studio screen and Traces page with real backend data. Save every browser test call to the database with full transcript turns and automatically run post-call analysis.

---

## Architecture (Option A — API-led lifecycle)

```
Frontend → POST /agents/{id}/browser-test-start → API creates call record → returns call_id
Frontend → ws://bot:8001/ws/browser-test?agent_id=...&call_id=...&token=...
Bot server → saves call_turns rows as transcript flows
Frontend → POST /calls/{id}/end (on WebSocket close)
API → end_call_record() + enqueue Celery analysis task
```

---

## Section 1 — Backend

### 1.1 New endpoint: `POST /api/v1/agents/{agent_id}/browser-test-start`

- Auth: `require_admin`
- Validates agent exists in org
- Calls `create_call_record(org_id, agent_id, transport="browser", direction="outbound")`
- Returns `{ "call_id": "<uuid>" }`
- Added to `backend/api/routers/agents.py`

### 1.2 Bot server: `browser_handler.py` changes

**WebSocket URL** gains optional `call_id` query param:
```
ws://bot:8001/ws/browser-test?agent_id=...&call_id=...&token=...
```

**On session start** (after config message read):
- If `call_id` provided: store it in scope for turn saving
- If not provided: run without recording (backward-compat)

**Per transcript turn** (in `_UserCapture` and `_BotCapture`):
- Write row to `call_turns` table:
  ```python
  INSERT INTO call_turns (call_id, turn_index, speaker, text, timestamp)
  VALUES (%s, %s, %s, %s, NOW())
  ```
- `speaker` = `"user"` or `"agent"`
- `turn_index` = incrementing counter per session

**On session end** (in `finally` block):
- If `call_id` present: call `end_call_record(org_id, call_id)` (sets status="ended", calculates duration)
- Enqueue Celery analysis: `post_call_analysis.delay(call_id, org_id)`

### 1.3 Calls router additions (`backend/api/routers/calls.py`)

No new routes needed — all required endpoints already exist:
- `GET /calls` — list calls
- `GET /calls/{id}` — call detail
- `GET /calls/{id}/transcript` — turns
- `GET /calls/{id}/analysis` — analysis result
- `POST /calls/{id}/end` — end call

### 1.4 `api.ts` additions (`smax_frontend/lib/api.ts`)

New `calls` namespace:
```typescript
calls: {
  list: () => request<CallResponse[]>("/calls"),
  get: (id: string) => request<CallResponse>(`/calls/${id}`),
  getTranscript: (id: string) => request<CallTurnResponse[]>(`/calls/${id}/transcript`),
  getAnalysis: (id: string) => request<CallAnalysisResponse>(`/calls/${id}/analysis`),
  end: (id: string) => request<{ detail: string }>(`/calls/${id}/end`, { method: "POST" }),
  browserTestStart: (agentId: string) =>
    request<{ call_id: string }>(`/agents/${agentId}/browser-test-start`, { method: "POST" }),
}
```

New interfaces: `CallResponse`, `CallTurnResponse`, `CallAnalysisResponse`

---

## Section 2 — Test Studio page (`/dashboard/test`)

**Replaces all dummy data.** Matches existing dark theme (`#0A0A0F` bg, `#111118` panels).

### Layout: three columns

**Left column — Agent picker (280px)**
- Load agents via `api.agents.list()`
- Each agent row: name, engine mode badge, click to select
- Selected agent shows config summary: STT / LLM / TTS / voice
- "Start Test" button (disabled until agent selected)

**Center column — Live session (flex-1)**
- Idle: centered "Select an agent and click Start Test"
- Active: transcript bubbles + "Listening…" indicator + End Call button
- Ended: transcript stays, analysis loading state → shows summary + sentiment badge
- "View in Traces →" link to `/dashboard/traces?call_id={id}`

**Right column — Metrics + History (380px, tabbed)**

*Live metrics tab* (during/after call):
- Timer, turn count, status
- Per-turn latency table: speaker | text snippet | STT ms | LLM ms | TTS ms
- Populated from `CallTurnResponse.stt_latency_ms / llm_latency_ms / tts_latency_ms`

*History tab* (always):
- `api.calls.list()` filtered by selected agent
- Columns: date, duration, turns, sentiment badge
- Click row → inline expansion showing transcript + analysis summary

### Call flow

1. Click "Start Test" → `api.calls.browserTestStart(agentId)` → get `call_id`
2. Open WebSocket: `ws://127.0.0.1:8001/ws/browser-test?agent_id=...&call_id=...&token=...`
3. On `{"type": "end"}`: call `api.calls.end(call_id)` → poll `api.calls.getAnalysis(call_id)` every 3s until ready

---

## Section 3 — Create Agent live preview enhancements

**`handleStartTest()` change:**
1. Call `api.calls.browserTestStart(agentId)` to get `call_id`
2. Pass `call_id` in WebSocket URL query param
3. Store `call_id` in state

**After call ends (`testState === "ended"`):**
- Show "View call record →" link below End Test button
- Links to `/dashboard/test?call_id={id}` (test studio opens on that call)

No other changes to existing live preview UI.

---

## Section 4 — Traces page (`/dashboard/traces`)

**Replaces dummy data.**

- Load calls via `api.calls.list()` (all calls, sorted by created_at DESC)
- Each `TraceCard`: agent name, date, duration, status badge, sentiment badge
- Click → `TraceDetailModal`:
  - Header: call ID, status, agent name, date, duration
  - STT/LLM/TTS latency bar chart per turn (from `CallTurnResponse` latency fields)
  - Full transcript
  - Analysis: summary, sentiment, intent_tags, key_topics
- Loading states while analysis is pending (`status="processing"`)

---

## Files Changed

**Backend:**
- `backend/api/routers/agents.py` — add `browser-test-start` endpoint
- `backend/bot/browser_handler.py` — accept `call_id`, save turns, end call on finish

**Frontend:**
- `smax_frontend/lib/api.ts` — add `calls` namespace + interfaces
- `smax_frontend/app/dashboard/test/page.tsx` — full rewrite with real data
- `smax_frontend/app/dashboard/assistants/new/page.tsx` — call_id in WebSocket + "View record" link
- `smax_frontend/app/dashboard/traces/page.tsx` — full rewrite with real data

---

## Out of Scope

- Recording playback (audio player)
- Real-time latency tracking per turn during active call (pipeline mode only, complex)
- Call filtering/search beyond agent filter
- Export transcript to CSV
