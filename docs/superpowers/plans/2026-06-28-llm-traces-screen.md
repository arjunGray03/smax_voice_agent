# LLM Traces Screen + Transcripts Rename Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rename the current `/dashboard/traces` route to `/dashboard/transcripts`, then build a new `/dashboard/traces` LLM observability screen that shows per-call STT→LLM→TTS latency timelines, token usage bars, and the full LLM message thread for every pipeline turn.

**Architecture:** Four-layer change — DB migration adds `llm_model` and `llm_messages` to `call_turns`; the bot's session logger writes the LLM message thread per turn; new backend service/router endpoints expose aggregated trace data; the frontend gets a renamed transcripts route, updated sidebar links, new api.ts types, and a completely new LLM traces page matching the mockup.

**Tech Stack:** PostgreSQL (Supabase), Python/FastAPI/psycopg2, pipecat, Next.js 15, Tailwind CSS, TypeScript

---

## ElevenLabs Color Reference
- Background: `#000000`, Surface: `#111111`, Card: `#1A1A1A`
- Border: `rgba(255,255,255,0.08)`, Strong border: `rgba(255,255,255,0.12)`
- Purple accent: `#C47DE5`, Teal/success: `#1DB884`, Warning: `#EF9F27`, Danger: `#E24B4A`
- Blue (LLM): `#378ADD`, Text: `#FFFFFF`, Secondary: `#A0A0A0`, Muted: `#767676`, Hint: `#525252`

---

## Trace Status Logic
- **Success**: avg turn latency < 500 ms AND no errors in turns
- **Slow**: avg turn latency ≥ 500 ms AND < 1200 ms
- **Error**: any turn has null text (LLM error) OR avg latency ≥ 1200 ms

---

## File Map

| File | Action | Responsibility |
|---|---|---|
| `backend/migrations/006_call_turns_llm_fields.sql` | Create | Add `llm_model TEXT`, `llm_messages JSONB` to `call_turns` |
| `backend/bot/processors/session_logger.py` | Modify | Store `llm_model` and messages (system/user/assistant) per agent turn |
| `backend/api/services/calls_service.py` | Modify | Add `list_traces()` and `get_llm_trace()` service functions |
| `backend/shared/schemas/calls.py` | Modify | Add `LlmTraceRow`, `LlmTraceDetail`, `TurnSpan` schemas |
| `backend/api/routers/calls.py` | Modify | Add `GET /calls/traces` and `GET /calls/{id}/llm-trace` endpoints |
| `smax_frontend/app/dashboard/traces/page.tsx` | **Move → transcripts** | Rename directory: traces → transcripts |
| `smax_frontend/app/dashboard/transcripts/page.tsx` | Create (moved file) | Existing transcripts UI at new URL |
| `smax_frontend/app/dashboard/traces/page.tsx` | Create (new) | New LLM traces screen matching mockup |
| `smax_frontend/components/layout/Sidebar.tsx` | Modify | Update hrefs: Transcripts→`/transcripts`, LLM traces→`/traces` |
| `smax_frontend/lib/api.ts` | Modify | Add `LlmTraceRow`, `LlmTraceDetail` interfaces and `api.traces.*` methods |

---

## Task 1: DB Migration — llm_model + llm_messages on call_turns

**Files:**
- Create: `backend/migrations/006_call_turns_llm_fields.sql`

- [ ] **Step 1: Create the migration file**

```sql
-- 006_call_turns_llm_fields.sql
ALTER TABLE call_turns
  ADD COLUMN IF NOT EXISTS llm_model    TEXT,
  ADD COLUMN IF NOT EXISTS llm_messages JSONB;
```

- [ ] **Step 2: Run via psycopg2**

```python
# Python executable: C:\Users\USER\anaconda3\envs\backend\python.exe
import psycopg2
conn = psycopg2.connect('postgresql://postgres.rtowrzumasbghelqoqez:Mtank%40030501@aws-1-ap-northeast-2.pooler.supabase.com:5432/postgres')
conn.autocommit = True
cur = conn.cursor()
with open('C:/Users/USER/Desktop/VIT_PROJECT/smax/backend/migrations/006_call_turns_llm_fields.sql') as f:
    cur.execute(f.read())
print('Migration 006 complete')
cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name='call_turns' AND table_schema='public' ORDER BY ordinal_position")
print([r[0] for r in cur.fetchall()])
conn.close()
```

Expected output: `Migration 006 complete` then a list including `llm_model` and `llm_messages`.

- [ ] **Step 3: Commit**

```bash
cd backend && git add migrations/006_call_turns_llm_fields.sql && git commit -m "feat: add llm_model and llm_messages columns to call_turns"
```

---

## Task 2: Bot — Store LLM Model + Message Thread per Turn

**Files:**
- Modify: `backend/bot/processors/session_logger.py`
- Modify: `backend/bot/session_manager.py`

The `SessionLoggerProcessor` already captures agent turns. We need to also store:
1. The LLM model name (from agent config passed into the session)
2. The LLM message thread: system prompt + user message + assistant response

- [ ] **Step 1: Read both files**

Read `backend/bot/session_manager.py` and `backend/bot/processors/session_logger.py`.

- [ ] **Step 2: Add llm_model and llm_messages to Turn dataclass in session_manager.py**

Find `Turn` dataclass. Add two fields after `completion_tokens`:

```python
@dataclass
class Turn:
    speaker: str
    text: str
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    stt_latency_ms: int | None = None
    llm_latency_ms: int | None = None
    tts_latency_ms: int | None = None
    tokens_used: int | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    llm_model: str | None = None
    llm_messages: list[dict] | None = None  # [{"role": "system"|"user"|"assistant", "content": "..."}]
```

Update `get_turns_as_dicts` to include the new fields:

```python
{
    "call_id": self.call_id,
    "turn_index": i,
    "speaker": t.speaker,
    "text": t.text,
    "stt_latency_ms": t.stt_latency_ms,
    "llm_latency_ms": t.llm_latency_ms,
    "tts_latency_ms": t.tts_latency_ms,
    "tokens_used": t.tokens_used,
    "prompt_tokens": t.prompt_tokens,
    "completion_tokens": t.completion_tokens,
    "llm_model": t.llm_model,
    "llm_messages": t.llm_messages,
    "timestamp": t.timestamp.isoformat(),
}
```

- [ ] **Step 3: Add llm_model and llm_messages to SessionLoggerProcessor**

`SessionLoggerProcessor.__init__` takes `session: CallSession`. Add an optional `llm_model` parameter:

```python
def __init__(self, session: CallSession, llm_model: str | None = None):
    super().__init__()
    self._session = session
    self._llm_model = llm_model
    self._stt_start: float | None = None
    self._llm_start: float | None = None
    self._tts_start: float | None = None
    self._current_agent_text: str = ""
    self._llm_started = False
    self._pending_prompt_tokens: int | None = None
    self._pending_completion_tokens: int | None = None
    self._pending_messages: list[dict] | None = None   # NEW
```

- [ ] **Step 4: Capture LLMMessagesFrame to extract message thread**

In `process_frame`, add a handler for `LLMMessagesFrame` (the frame pipecat uses to update LLM context). Import it:

```python
try:
    from pipecat.frames.frames import LLMMessagesFrame as _LLMMessagesFrame
    LLMMessagesFrame = _LLMMessagesFrame
except ImportError:
    LLMMessagesFrame = None
```

Add an `elif` BEFORE the TTSStoppedFrame handler:

```python
elif LLMMessagesFrame is not None and isinstance(frame, LLMMessagesFrame):
    # Capture the message thread for this turn
    if hasattr(frame, "messages") and frame.messages:
        self._pending_messages = [
            {"role": m.get("role", ""), "content": str(m.get("content", ""))[:2000]}
            for m in frame.messages
        ]
```

- [ ] **Step 5: Attach model + messages to Turn in the TTSStoppedFrame block**

Find the section that builds the `Turn` object. Update it to include `llm_model` and `llm_messages`:

```python
prompt_tok = self._pending_prompt_tokens
completion_tok = self._pending_completion_tokens
turn = Turn(
    speaker="agent",
    text=self._current_agent_text,
    llm_latency_ms=llm_latency,
    tts_latency_ms=tts_latency,
    prompt_tokens=prompt_tok,
    completion_tokens=completion_tok,
    tokens_used=(
        (prompt_tok or 0) + (completion_tok or 0)
        if prompt_tok is not None else None
    ),
    llm_model=self._llm_model,
    llm_messages=self._pending_messages,
)
```

Reset pending state after building the turn:

```python
self._pending_prompt_tokens = None
self._pending_completion_tokens = None
self._pending_messages = None
```

- [ ] **Step 6: Update `_flush_turns_to_db` in bot/main.py to include new fields**

Find `_flush_turns_to_db` in `backend/bot/main.py`. Update the INSERT to include `llm_model` and `llm_messages`:

```python
cur.executemany(
    """
    INSERT INTO call_turns
      (call_id, turn_index, speaker, text,
       stt_latency_ms, llm_latency_ms, tts_latency_ms,
       tokens_used, prompt_tokens, completion_tokens,
       llm_model, llm_messages, timestamp)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    ON CONFLICT DO NOTHING
    """,
    [
        (
            t["call_id"], t["turn_index"], t["speaker"], t["text"],
            t["stt_latency_ms"], t["llm_latency_ms"],
            t["tts_latency_ms"], t["tokens_used"],
            t.get("prompt_tokens"), t.get("completion_tokens"),
            t.get("llm_model"),
            psycopg2.extras.Json(t["llm_messages"]) if t.get("llm_messages") else None,
            t["timestamp"],
        )
        for t in turns
    ],
)
```

- [ ] **Step 7: Pass llm_model to SessionLoggerProcessor in pipeline_factory.py and browser_handler.py**

In `backend/bot/pipeline_factory.py`, find where `SessionLoggerProcessor` is instantiated. Pass `llm_model`:

```python
session_logger = SessionLoggerProcessor(session=session, llm_model=llm_model)
```

Where `llm_model` is the agent's `llm_model` field from the agent config dict.

In `backend/bot/browser_handler.py`, find where `SessionLoggerProcessor` is used (if at all — in pipeline mode it may be in pipeline_factory). If it's also in browser_handler, update it similarly.

- [ ] **Step 8: Commit**

```bash
cd backend && git add bot/session_manager.py bot/processors/session_logger.py bot/main.py bot/pipeline_factory.py bot/browser_handler.py && git commit -m "feat: store llm_model and message thread per turn in session logger"
```

---

## Task 3: Backend Service — Traces List + Per-Call LLM Trace

**Files:**
- Modify: `backend/api/services/calls_service.py`

- [ ] **Step 1: Read calls_service.py**

Read the current file to understand existing patterns.

- [ ] **Step 2: Update get_call_turns to select new fields**

Find the SELECT in `get_call_turns`. Add `llm_model, llm_messages` after `completion_tokens`:

```sql
SELECT id, call_id, turn_index, speaker, text,
       stt_latency_ms, llm_latency_ms, tts_latency_ms,
       tokens_used, prompt_tokens, completion_tokens,
       llm_model, llm_messages, timestamp
FROM call_turns WHERE call_id = %s ORDER BY turn_index
```

- [ ] **Step 3: Add list_traces() function**

Append to `calls_service.py`:

```python
def list_traces(org_id: str, limit: int = 100) -> list[dict]:
    """Return calls with aggregated trace stats for the LLM traces list."""
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT
                c.id, c.agent_id, c.status, c.transport,
                c.duration_seconds, c.caller_number, c.created_at,
                -- Aggregated turn stats
                COUNT(t.id)                                AS turn_count,
                MAX(t.llm_model)                           AS llm_model,
                COALESCE(SUM(t.stt_latency_ms), 0)        AS total_stt_ms,
                COALESCE(SUM(t.llm_latency_ms), 0)        AS total_llm_ms,
                COALESCE(SUM(t.tts_latency_ms), 0)        AS total_tts_ms,
                COALESCE(SUM(t.stt_latency_ms)
                       + SUM(t.llm_latency_ms)
                       + SUM(t.tts_latency_ms), 0)        AS total_e2e_ms,
                COALESCE(SUM(t.tokens_used), 0)           AS total_tokens,
                COALESCE(SUM(t.prompt_tokens), 0)         AS total_prompt_tokens,
                COALESCE(SUM(t.completion_tokens), 0)     AS total_completion_tokens,
                CASE
                  WHEN COUNT(t.id) = 0 THEN 'no_turns'
                  WHEN (COALESCE(SUM(t.stt_latency_ms + t.llm_latency_ms + t.tts_latency_ms), 0)
                        / NULLIF(COUNT(t.id FILTER (WHERE t.speaker = 'agent')), 0)) >= 1200
                    THEN 'error'
                  WHEN (COALESCE(SUM(t.stt_latency_ms + t.llm_latency_ms + t.tts_latency_ms), 0)
                        / NULLIF(COUNT(t.id FILTER (WHERE t.speaker = 'agent')), 0)) >= 500
                    THEN 'slow'
                  ELSE 'success'
                END AS trace_status
            FROM calls c
            LEFT JOIN call_turns t ON t.call_id = c.id AND t.speaker = 'agent'
            WHERE c.org_id = %s
            GROUP BY c.id
            ORDER BY c.created_at DESC
            LIMIT %s
            """,
            (org_id, limit),
        )
        rows = [dict(r) for r in cur.fetchall()]
    for r in rows:
        r["id"] = str(r["id"])
        if r.get("agent_id"):
            r["agent_id"] = str(r["agent_id"])
    return rows
```

- [ ] **Step 4: Add get_llm_trace() function**

```python
def get_llm_trace(org_id: str, call_id: str) -> dict | None:
    """Return per-turn span breakdown + messages for a single call."""
    call = get_call(org_id, call_id)
    if not call:
        return None
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT turn_index, speaker, text,
                   stt_latency_ms, llm_latency_ms, tts_latency_ms,
                   tokens_used, prompt_tokens, completion_tokens,
                   llm_model, llm_messages, timestamp
            FROM call_turns
            WHERE call_id = %s
            ORDER BY turn_index
            """,
            (call_id,),
        )
        turns = [dict(r) for r in cur.fetchall()]
    agent_turns = [t for t in turns if t["speaker"] == "agent"]
    total_e2e  = sum(
        (t.get("stt_latency_ms") or 0) +
        (t.get("llm_latency_ms") or 0) +
        (t.get("tts_latency_ms") or 0)
        for t in agent_turns
    )
    avg_e2e = total_e2e // len(agent_turns) if agent_turns else 0
    trace_status = (
        "error"   if avg_e2e >= 1200 else
        "slow"    if avg_e2e >= 500  else
        "success" if agent_turns else "no_turns"
    )
    return {
        "call_id": call_id,
        "trace_status": trace_status,
        "avg_e2e_ms": avg_e2e,
        "total_tokens": sum((t.get("tokens_used") or 0) for t in agent_turns),
        "total_prompt_tokens": sum((t.get("prompt_tokens") or 0) for t in agent_turns),
        "total_completion_tokens": sum((t.get("completion_tokens") or 0) for t in agent_turns),
        "llm_model": agent_turns[0].get("llm_model") if agent_turns else None,
        "turns": turns,
    }
```

- [ ] **Step 5: Commit**

```bash
cd backend && git add api/services/calls_service.py && git commit -m "feat: add list_traces() and get_llm_trace() service functions"
```

---

## Task 4: Backend Schema + Router — New Trace Endpoints

**Files:**
- Modify: `backend/shared/schemas/calls.py`
- Modify: `backend/api/routers/calls.py`

- [ ] **Step 1: Read both files**

- [ ] **Step 2: Update CallTurnResponse to include new fields**

Find `CallTurnResponse`. Add `llm_model` and `llm_messages` after `completion_tokens`:

```python
    completion_tokens: int | None = None
    llm_model: str | None = None
    llm_messages: list[dict] | None = None
    timestamp: datetime
```

- [ ] **Step 3: Add new schemas at end of calls.py**

```python
class LlmTraceRow(BaseModel):
    """One row in the traces list — one call with aggregated stats."""
    id: str
    agent_id: str | None = None
    status: str
    transport: str
    duration_seconds: int | None = None
    caller_number: str | None = None
    created_at: datetime
    turn_count: int
    llm_model: str | None = None
    total_stt_ms: int
    total_llm_ms: int
    total_tts_ms: int
    total_e2e_ms: int
    total_tokens: int
    total_prompt_tokens: int
    total_completion_tokens: int
    trace_status: str   # "success" | "slow" | "error" | "no_turns"


class TurnSpan(BaseModel):
    turn_index: int
    speaker: str
    text: str | None = None
    stt_latency_ms: int | None = None
    llm_latency_ms: int | None = None
    tts_latency_ms: int | None = None
    tokens_used: int | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    llm_model: str | None = None
    llm_messages: list[dict] | None = None
    timestamp: datetime | None = None


class LlmTraceDetail(BaseModel):
    call_id: str
    trace_status: str
    avg_e2e_ms: int
    total_tokens: int
    total_prompt_tokens: int
    total_completion_tokens: int
    llm_model: str | None = None
    turns: list[TurnSpan]
```

- [ ] **Step 4: Add two new routes to routers/calls.py**

Import new schemas and service functions:

```python
from shared.schemas.calls import (
    CallResponse, CallTurnResponse, CallTokenUsageResponse,
    CreateOutboundCallRequest, StartCallResponse,
    LlmTraceRow, LlmTraceDetail,
)
from api.services.calls_service import (
    create_call_record, get_call, list_calls, end_call_record, fail_call_record,
    start_bot_session, end_bot_session, initiate_twilio_outbound,
    get_call_turns, get_call_analysis, set_call_outcome, get_call_token_usage,
    list_traces, get_llm_trace,
)
```

Add routes at end of file. **Important**: `GET /calls/traces` MUST be defined BEFORE `GET /calls/{call_id}` so FastAPI doesn't treat "traces" as a call_id:

```python
@router.get("/traces", response_model=list[LlmTraceRow])
def get_traces_list(current_user: dict = Depends(require_admin)):
    """List all calls with aggregated LLM trace stats."""
    return list_traces(current_user["org_id"])


@router.get("/{call_id}/llm-trace", response_model=LlmTraceDetail)
def get_call_llm_trace(call_id: str, current_user: dict = Depends(require_admin)):
    """Return per-turn span + message thread for a pipeline call."""
    data = get_llm_trace(current_user["org_id"], call_id)
    if not data:
        raise HTTPException(status_code=404, detail="Call not found")
    return data
```

- [ ] **Step 5: Commit**

```bash
cd backend && git add shared/schemas/calls.py api/routers/calls.py && git commit -m "feat: LlmTraceRow/Detail schemas, GET /calls/traces and /{id}/llm-trace endpoints"
```

---

## Task 5: Frontend — Rename traces → transcripts + Update Sidebar

**Files:**
- Rename: `smax_frontend/app/dashboard/traces/page.tsx` → `smax_frontend/app/dashboard/transcripts/page.tsx`
- Modify: `smax_frontend/components/layout/Sidebar.tsx`

- [ ] **Step 1: Create the transcripts directory and move the file**

In PowerShell:
```powershell
New-Item -ItemType Directory -Force "C:\Users\USER\Desktop\VIT_PROJECT\smax\smax_frontend\app\dashboard\transcripts"
Copy-Item "C:\Users\USER\Desktop\VIT_PROJECT\smax\smax_frontend\app\dashboard\traces\page.tsx" `
          "C:\Users\USER\Desktop\VIT_PROJECT\smax\smax_frontend\app\dashboard\transcripts\page.tsx"
```

- [ ] **Step 2: Delete the old traces page (it will be replaced in Task 7)**

```powershell
Remove-Item "C:\Users\USER\Desktop\VIT_PROJECT\smax\smax_frontend\app\dashboard\traces\page.tsx"
```

- [ ] **Step 3: Update Sidebar.tsx hrefs**

Read `smax_frontend/components/layout/Sidebar.tsx`. Find the two nav items that point to `/dashboard/traces`:

```tsx
{ href: "/dashboard/traces",     label: "Transcripts", Icon: FileText },
{ href: "/dashboard/traces",     label: "LLM traces",  Icon: Activity },
```

Replace with:

```tsx
{ href: "/dashboard/transcripts", label: "Transcripts", Icon: FileText },
{ href: "/dashboard/traces",      label: "LLM traces",  Icon: Activity },
```

- [ ] **Step 4: TypeScript check**

Run: `cd smax_frontend && npx tsc --noEmit`
Expected: 0 errors.

- [ ] **Step 5: Commit**

```bash
cd smax_frontend && git add app/dashboard/transcripts/ app/dashboard/traces/ components/layout/Sidebar.tsx && git commit -m "feat: rename traces route to transcripts, update sidebar hrefs"
```

---

## Task 6: Frontend api.ts — New Trace Types and Methods

**Files:**
- Modify: `smax_frontend/lib/api.ts`

- [ ] **Step 1: Read api.ts**

- [ ] **Step 2: Update CallTurnResponse to include new fields**

Find `CallTurnResponse`. Add after `completion_tokens`:

```typescript
  llm_model: string | null;
  llm_messages: Array<{ role: string; content: string }> | null;
```

- [ ] **Step 3: Add new interfaces after CallTokenUsageResponse**

```typescript
export interface LlmTraceRow {
  id: string;
  agent_id: string | null;
  status: string;
  transport: string;
  duration_seconds: number | null;
  caller_number: string | null;
  created_at: string;
  turn_count: number;
  llm_model: string | null;
  total_stt_ms: number;
  total_llm_ms: number;
  total_tts_ms: number;
  total_e2e_ms: number;
  total_tokens: number;
  total_prompt_tokens: number;
  total_completion_tokens: number;
  trace_status: "success" | "slow" | "error" | "no_turns";
}

export interface TurnSpan {
  turn_index: number;
  speaker: string;
  text: string | null;
  stt_latency_ms: number | null;
  llm_latency_ms: number | null;
  tts_latency_ms: number | null;
  tokens_used: number | null;
  prompt_tokens: number | null;
  completion_tokens: number | null;
  llm_model: string | null;
  llm_messages: Array<{ role: string; content: string }> | null;
  timestamp: string | null;
}

export interface LlmTraceDetail {
  call_id: string;
  trace_status: "success" | "slow" | "error" | "no_turns";
  avg_e2e_ms: number;
  total_tokens: number;
  total_prompt_tokens: number;
  total_completion_tokens: number;
  llm_model: string | null;
  turns: TurnSpan[];
}
```

- [ ] **Step 4: Add api.traces namespace to the api object**

After the `calls` object, add:

```typescript
  traces: {
    list: () =>
      request<LlmTraceRow[]>("/calls/traces"),
    getDetail: (callId: string) =>
      request<LlmTraceDetail>(`/calls/${callId}/llm-trace`),
  },
```

- [ ] **Step 5: TypeScript check**

Run: `cd smax_frontend && npx tsc --noEmit`
Expected: 0 errors.

- [ ] **Step 6: Commit**

```bash
cd smax_frontend && git add lib/api.ts && git commit -m "feat: add LlmTraceRow, LlmTraceDetail types and api.traces.list/getDetail methods"
```

---

## Task 7: Frontend — New LLM Traces Page

**Files:**
- Create: `smax_frontend/app/dashboard/traces/page.tsx`

- [ ] **Step 1: Write the complete new page**

Create `smax_frontend/app/dashboard/traces/page.tsx` with this content:

```tsx
"use client";

import { useEffect, useState, useMemo } from "react";
import { toast } from "sonner";
import {
  api,
  type LlmTraceRow, type LlmTraceDetail, type AgentResponse,
} from "@/lib/api";
import { Loader2, Search, Download, RefreshCw } from "lucide-react";

// ── Helpers ───────────────────────────────────────────────────────────────────

function fmtTime(iso: string) {
  const diff = Math.floor((Date.now() - new Date(iso).getTime()) / 1000);
  if (diff < 60)    return `${diff}s ago`;
  if (diff < 3600)  return `${Math.floor(diff / 60)}m ago`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
  return new Date(iso).toLocaleDateString("en-IN", { day: "2-digit", month: "short" });
}

function fmtMs(ms: number): string {
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)}s` : `${ms}ms`;
}

function fmtK(n: number): string {
  return n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n);
}

function latencyColor(ms: number): string {
  if (ms >= 1200) return "#E24B4A";
  if (ms >= 500)  return "#EF9F27";
  return "#1DB884";
}

// ── Status pill ───────────────────────────────────────────────────────────────

function TracePill({ status }: { status: string }) {
  const cfg: Record<string, { bg: string; color: string; label: string }> = {
    success:  { bg: "rgba(29,184,132,0.12)",  color: "#1DB884", label: "Success" },
    slow:     { bg: "rgba(239,159,39,0.12)",  color: "#EF9F27", label: "Slow"    },
    error:    { bg: "rgba(226,75,74,0.12)",   color: "#E24B4A", label: "Error"   },
    no_turns: { bg: "rgba(255,255,255,0.06)", color: "#767676", label: "No turns"},
  };
  const { bg, color, label } = cfg[status] ?? cfg.no_turns;
  return (
    <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-semibold"
      style={{ backgroundColor: bg, color }}>
      <span className="w-1.5 h-1.5 rounded-full" style={{ backgroundColor: color }} />
      {label}
    </span>
  );
}

// ── Latency bar ───────────────────────────────────────────────────────────────

function LatencyBar({
  label, icon, ms, totalMs, color,
}: { label: string; icon: string; ms: number; totalMs: number; color: string }) {
  const pct = totalMs > 0 ? Math.round((ms / totalMs) * 100) : 0;
  return (
    <div className="mb-2">
      <div className="flex justify-between items-center mb-1">
        <span className="text-[11px] flex items-center gap-1.5" style={{ color: "#A0A0A0" }}>
          <span>{icon}</span>{label}
        </span>
        <span className="text-[10px] font-mono" style={{ color: "#767676" }}>{fmtMs(ms)}</span>
      </div>
      <div className="h-1.5 rounded-full overflow-hidden" style={{ backgroundColor: "rgba(255,255,255,0.06)" }}>
        <div className="h-full rounded-full" style={{ width: `${pct}%`, backgroundColor: color }} />
      </div>
    </div>
  );
}

// ── Main page ─────────────────────────────────────────────────────────────────

export default function LlmTracesPage() {
  const [traces, setTraces]   = useState<LlmTraceRow[]>([]);
  const [agents, setAgents]   = useState<Record<string, AgentResponse>>({});
  const [loading, setLoading] = useState(true);

  const [selected, setSelected]       = useState<LlmTraceRow | null>(null);
  const [detail, setDetail]           = useState<LlmTraceDetail | null>(null);
  const [detailTab, setDetailTab]     = useState<"spans" | "messages" | "metadata">("spans");
  const [detailLoading, setDetailLoading] = useState(false);

  const [search, setSearch]           = useState("");
  const [agentFilter, setAgentFilter] = useState("all");
  const [statusFilter, setStatusFilter] = useState("all");

  function loadData() {
    setLoading(true);
    Promise.all([api.traces.list(), api.agents.list()])
      .then(([tr, ag]) => {
        setTraces(tr);
        setAgents(Object.fromEntries(ag.map(a => [a.id, a])));
      })
      .catch((e: Error) => toast.error(e.message))
      .finally(() => setLoading(false));
  }

  useEffect(() => { loadData(); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const filtered = useMemo(() => traces.filter(t => {
    const agentName = t.agent_id ? (agents[t.agent_id]?.name ?? "") : "";
    const q = search.trim().toLowerCase();
    const matchQ = !q || t.id.toLowerCase().includes(q) || agentName.toLowerCase().includes(q)
      || (t.llm_model ?? "").toLowerCase().includes(q);
    const matchAgent  = agentFilter === "all"  || t.agent_id === agentFilter;
    const matchStatus = statusFilter === "all" || t.trace_status === statusFilter;
    return matchQ && matchAgent && matchStatus;
  }), [traces, agents, search, agentFilter, statusFilter]);

  // Stats
  const total     = traces.length;
  const avgE2e    = total
    ? Math.round(traces.reduce((s, t) => s + t.total_e2e_ms, 0) / total)
    : 0;
  const totalTok  = traces.reduce((s, t) => s + t.total_tokens, 0);
  const errCount  = traces.filter(t => t.trace_status === "error").length;

  async function openDetail(row: LlmTraceRow) {
    setSelected(row);
    setDetail(null);
    setDetailTab("spans");
    setDetailLoading(true);
    try {
      const d = await api.traces.getDetail(row.id);
      setDetail(d);
    } catch (e: unknown) {
      toast.error(e instanceof Error ? e.message : "Load failed");
    } finally { setDetailLoading(false); }
  }

  const selectedAgent = selected?.agent_id ? agents[selected.agent_id] : null;

  return (
    <div className="flex flex-col h-screen overflow-hidden" style={{ backgroundColor: "#000000" }}>

      {/* Topbar */}
      <div className="flex items-center justify-between px-5 py-3 shrink-0"
        style={{ backgroundColor: "#111111", borderBottom: "1px solid rgba(255,255,255,0.08)" }}>
        <div>
          <p className="text-sm font-bold" style={{ color: "#FFFFFF" }}>LLM Traces</p>
          <p className="text-[11px] mt-0.5" style={{ color: "#767676" }}>
            Per-call LLM turn log — every STT → LLM → TTS span recorded
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs transition-colors hover:bg-white/5"
            style={{ border: "1px solid rgba(255,255,255,0.1)", color: "#A0A0A0" }}>
            <Download className="h-3.5 w-3.5" />Export
          </button>
          <button onClick={loadData}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs transition-colors hover:bg-white/5"
            style={{ border: "1px solid rgba(255,255,255,0.1)", color: "#A0A0A0" }}>
            <RefreshCw className="h-3.5 w-3.5" />Refresh
          </button>
        </div>
      </div>

      {/* Stat strip */}
      <div className="grid grid-cols-4 gap-3 px-5 py-3 shrink-0"
        style={{ borderBottom: "1px solid rgba(255,255,255,0.08)" }}>
        {[
          { label: "Total traces today",      value: String(total),          color: "#FFFFFF" },
          { label: "Avg end-to-end latency",  value: `${fmtMs(avgE2e)}`,    color: avgE2e < 500 ? "#1DB884" : avgE2e < 1200 ? "#EF9F27" : "#E24B4A" },
          { label: "Tokens used today",       value: fmtK(totalTok),         color: "#EF9F27" },
          { label: "Errors today",            value: String(errCount),        color: errCount > 0 ? "#E24B4A" : "#FFFFFF" },
        ].map(({ label, value, color }) => (
          <div key={label} className="rounded-xl px-4 py-3"
            style={{ backgroundColor: "#1A1A1A", border: "1px solid rgba(255,255,255,0.06)" }}>
            <p className="text-xl font-semibold leading-none" style={{ color }}>{loading ? "…" : value}</p>
            <p className="text-[11px] mt-1.5" style={{ color: "#767676" }}>{label}</p>
          </div>
        ))}
      </div>

      {/* Filter bar */}
      <div className="flex items-center gap-2 px-5 py-2.5 shrink-0"
        style={{ borderBottom: "1px solid rgba(255,255,255,0.08)", backgroundColor: "#111111" }}>
        <div className="relative flex-1 max-w-xs">
          <Search className="absolute left-2.5 top-1/2 -translate-y-1/2 h-3.5 w-3.5 pointer-events-none" style={{ color: "#525252" }} />
          <input value={search} onChange={e => setSearch(e.target.value)}
            placeholder="Search by call ID, agent, or model…"
            className="w-full pl-8 pr-3 py-1.5 rounded-lg text-xs outline-none"
            style={{ backgroundColor: "rgba(255,255,255,0.05)", border: "1px solid rgba(255,255,255,0.1)", color: "#FFFFFF" }} />
        </div>
        <select value={agentFilter} onChange={e => setAgentFilter(e.target.value)}
          className="px-3 py-1.5 rounded-lg text-xs outline-none"
          style={{ backgroundColor: "rgba(255,255,255,0.05)", border: "1px solid rgba(255,255,255,0.1)", color: "#A0A0A0" }}>
          <option value="all">All agents</option>
          {Object.values(agents).map(a => <option key={a.id} value={a.id}>{a.name}</option>)}
        </select>
        <select value={statusFilter} onChange={e => setStatusFilter(e.target.value)}
          className="px-3 py-1.5 rounded-lg text-xs outline-none"
          style={{ backgroundColor: "rgba(255,255,255,0.05)", border: "1px solid rgba(255,255,255,0.1)", color: "#A0A0A0" }}>
          <option value="all">All statuses</option>
          <option value="success">Success</option>
          <option value="slow">Slow</option>
          <option value="error">Error</option>
        </select>
      </div>

      {/* Two-column body */}
      <div className="flex flex-1 overflow-hidden">

        {/* Trace list */}
        <div className="flex flex-col overflow-hidden" style={{ width: "55%", borderRight: "1px solid rgba(255,255,255,0.08)" }}>
          <div className="grid items-center shrink-0 pl-5 pr-4 py-2"
            style={{
              gridTemplateColumns: "minmax(0,2fr) 90px 80px 70px 80px 55px",
              backgroundColor: "#0A0A0A",
              borderBottom: "1px solid rgba(255,255,255,0.08)",
            }}>
            {["Call / Agent", "Model", "Latency", "Tokens", "Status", "Time"].map(h => (
              <span key={h} className="text-[9px] font-bold uppercase tracking-widest" style={{ color: "#525252" }}>{h}</span>
            ))}
          </div>
          <div className="flex-1 overflow-y-auto no-scrollbar">
            {loading ? (
              <div className="flex justify-center py-16"><Loader2 className="h-5 w-5 animate-spin" style={{ color: "#525252" }} /></div>
            ) : filtered.length === 0 ? (
              <p className="text-xs text-center py-16" style={{ color: "#525252" }}>
                {search ? `No traces matching "${search}"` : "No LLM traces recorded yet."}
              </p>
            ) : filtered.map(row => {
              const agent    = row.agent_id ? agents[row.agent_id] : null;
              const isActive = selected?.id === row.id;
              return (
                <div key={row.id}
                  className="grid items-center cursor-pointer transition-colors hover:bg-white/[0.03] pl-3 pr-4 py-2.5"
                  style={{
                    gridTemplateColumns: "minmax(0,2fr) 90px 80px 70px 80px 55px",
                    borderBottom: "1px solid rgba(255,255,255,0.05)",
                    backgroundColor: isActive ? "rgba(196,125,229,0.07)" : undefined,
                    borderLeft: `2px solid ${isActive ? "#C47DE5" : "transparent"}`,
                  }}
                  onClick={() => openDetail(row)}>
                  <div className="min-w-0 pr-2">
                    <p className="text-[11px] font-semibold font-mono truncate" style={{ color: "#FFFFFF" }}>
                      #{row.id.slice(0, 8).toUpperCase()}
                    </p>
                    <p className="text-[10px] truncate mt-0.5" style={{ color: "#767676" }}>
                      {agent?.name ?? "Unknown"} · {agent?.engine_mode === "realtime" ? "Realtime" : "Pipeline"}
                    </p>
                  </div>
                  <p className="text-[11px] font-mono truncate" style={{ color: "#A0A0A0" }}>
                    {row.llm_model ?? "—"}
                  </p>
                  <p className="text-[11px] font-mono tabular-nums"
                    style={{ color: latencyColor(row.total_e2e_ms) }}>
                    {row.total_e2e_ms > 0 ? fmtMs(row.total_e2e_ms) : "—"}
                  </p>
                  <p className="text-[11px] font-mono tabular-nums" style={{ color: "#A0A0A0" }}>
                    {fmtK(row.total_tokens)}
                  </p>
                  <div><TracePill status={row.trace_status} /></div>
                  <p className="text-[10px] text-right" style={{ color: "#525252" }}>{fmtTime(row.created_at)}</p>
                </div>
              );
            })}
          </div>
        </div>

        {/* Detail panel */}
        <div className="flex flex-col overflow-hidden flex-1" style={{ backgroundColor: "#111111" }}>
          {!selected ? (
            <div className="flex items-center justify-center h-full">
              <p className="text-xs" style={{ color: "#525252" }}>Select a trace to inspect</p>
            </div>
          ) : (
            <>
              {/* Header */}
              <div className="px-4 py-3 shrink-0 flex items-center justify-between"
                style={{ borderBottom: "1px solid rgba(255,255,255,0.08)" }}>
                <div>
                  <p className="text-sm font-bold" style={{ color: "#FFFFFF" }}>
                    Trace detail — #{selected.id.slice(0, 8).toUpperCase()}
                  </p>
                  <p className="text-[11px] mt-0.5" style={{ color: "#767676" }}>
                    {selectedAgent?.name ?? "Unknown"} · {selectedAgent?.engine_mode === "realtime" ? "Realtime" : "Pipeline"} · {selected.llm_model ?? "—"}
                  </p>
                </div>
                <TracePill status={selected.trace_status} />
              </div>

              {/* Tabs */}
              <div className="flex shrink-0" style={{ borderBottom: "1px solid rgba(255,255,255,0.08)" }}>
                {(["spans", "messages", "metadata"] as const).map(tab => (
                  <button key={tab} onClick={() => setDetailTab(tab)}
                    className="px-4 py-2.5 text-[11px] font-medium capitalize transition-colors"
                    style={{
                      color: detailTab === tab ? "#C47DE5" : "#767676",
                      borderBottom: `2px solid ${detailTab === tab ? "#C47DE5" : "transparent"}`,
                    }}>
                    {tab}
                  </button>
                ))}
              </div>

              {/* Tab body */}
              <div className="flex-1 overflow-y-auto no-scrollbar p-4">
                {detailLoading ? (
                  <div className="flex justify-center py-12">
                    <Loader2 className="h-5 w-5 animate-spin" style={{ color: "#525252" }} />
                  </div>
                ) : !detail ? (
                  <p className="text-xs text-center py-12" style={{ color: "#525252" }}>No detail available.</p>
                ) : detailTab === "spans" ? (
                  <SpansTab detail={detail} />
                ) : detailTab === "messages" ? (
                  <MessagesTab detail={detail} />
                ) : (
                  <MetaTab row={selected} agent={selectedAgent} detail={detail} />
                )}
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
}

// ── Spans tab ─────────────────────────────────────────────────────────────────

function SpansTab({ detail }: { detail: LlmTraceDetail }) {
  const agentTurns = detail.turns.filter(t => t.speaker === "agent");
  const maxE2e = Math.max(...agentTurns.map(t =>
    (t.stt_latency_ms ?? 0) + (t.llm_latency_ms ?? 0) + (t.tts_latency_ms ?? 0)
  ), 1);

  const totalStt = agentTurns.reduce((s, t) => s + (t.stt_latency_ms ?? 0), 0);
  const totalLlm = agentTurns.reduce((s, t) => s + (t.llm_latency_ms ?? 0), 0);
  const totalTts = agentTurns.reduce((s, t) => s + (t.tts_latency_ms ?? 0), 0);
  const totalE2e = totalStt + totalLlm + totalTts;

  const estCost = detail.total_prompt_tokens && detail.total_completion_tokens
    ? ((detail.total_prompt_tokens * 2.5) + (detail.total_completion_tokens * 10)) / 1_000_000
    : null;

  return (
    <div className="space-y-4">
      {/* Latency breakdown */}
      <div>
        <p className="text-[9px] uppercase tracking-widest mb-3" style={{ color: "#525252" }}>Pipeline latency breakdown</p>
        <LatencyBar label="STT"   icon="🎙" ms={totalStt} totalMs={totalE2e} color="#C47DE5" />
        <LatencyBar label="LLM"   icon="🧠" ms={totalLlm} totalMs={totalE2e} color="#378ADD" />
        <LatencyBar label="TTS"   icon="🔊" ms={totalTts} totalMs={totalE2e} color="#1DB884" />
        <div className="flex justify-between items-center mt-3 pt-3"
          style={{ borderTop: "1px solid rgba(255,255,255,0.08)" }}>
          <span className="text-[11px] font-semibold flex items-center gap-1.5" style={{ color: "#FFFFFF" }}>
            ⏱ Total end-to-end
          </span>
          <span className="text-[11px] font-mono font-semibold" style={{ color: latencyColor(detail.avg_e2e_ms) }}>
            {fmtMs(totalE2e)}
          </span>
        </div>
      </div>

      {/* Token usage */}
      <div>
        <p className="text-[9px] uppercase tracking-widest mb-3" style={{ color: "#525252" }}>Token usage</p>
        <div className="mb-2">
          <div className="flex justify-between mb-1 text-[11px]">
            <span style={{ color: "#A0A0A0" }}>Prompt tokens</span>
            <span className="font-mono text-[10px]" style={{ color: "#767676" }}>{detail.total_prompt_tokens.toLocaleString()}</span>
          </div>
          <div className="h-1.5 rounded-full overflow-hidden" style={{ backgroundColor: "rgba(255,255,255,0.06)" }}>
            <div className="h-full rounded-full" style={{
              width: `${detail.total_tokens > 0 ? Math.round(detail.total_prompt_tokens / detail.total_tokens * 100) : 0}%`,
              backgroundColor: "#C47DE5",
            }} />
          </div>
        </div>
        <div className="mb-3">
          <div className="flex justify-between mb-1 text-[11px]">
            <span style={{ color: "#A0A0A0" }}>Completion tokens</span>
            <span className="font-mono text-[10px]" style={{ color: "#767676" }}>{detail.total_completion_tokens.toLocaleString()}</span>
          </div>
          <div className="h-1.5 rounded-full overflow-hidden" style={{ backgroundColor: "rgba(255,255,255,0.06)" }}>
            <div className="h-full rounded-full" style={{
              width: `${detail.total_tokens > 0 ? Math.round(detail.total_completion_tokens / detail.total_tokens * 100) : 0}%`,
              backgroundColor: "#1DB884",
            }} />
          </div>
        </div>
        {[
          ["Total tokens", detail.total_tokens.toLocaleString()],
          ["Est. cost (GPT-4o)", estCost != null ? `$${estCost.toFixed(5)}` : "—"],
        ].map(([k, v]) => (
          <div key={k} className="flex justify-between py-1.5 text-[11px]"
            style={{ borderBottom: "0.5px solid rgba(255,255,255,0.05)" }}>
            <span style={{ color: "#767676" }}>{k}</span>
            <span className="font-mono text-[10px]" style={{ color: "#C47DE5" }}>{v}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

// ── Messages tab ──────────────────────────────────────────────────────────────

function MessagesTab({ detail }: { detail: LlmTraceDetail }) {
  const agentTurns = detail.turns.filter(t => t.speaker === "agent" && t.llm_messages);
  if (agentTurns.length === 0) {
    return (
      <p className="text-xs text-center py-12" style={{ color: "#525252" }}>
        No message thread recorded. Message capture requires pipecat LLMMessagesFrame support.
      </p>
    );
  }
  const msgStyles: Record<string, React.CSSProperties> = {
    system:    { backgroundColor: "rgba(255,255,255,0.03)", borderLeft: "2px solid #292929", borderRadius: "0 8px 8px 0", color: "#767676", fontFamily: "monospace" },
    user:      { backgroundColor: "rgba(196,125,229,0.1)", color: "#C47DE5" },
    assistant: { backgroundColor: "#1A1A1A", border: "1px solid rgba(255,255,255,0.08)", color: "#FFFFFF" },
  };
  return (
    <div className="space-y-4">
      {agentTurns.map((turn, ti) => (
        <div key={ti}>
          {agentTurns.length > 1 && (
            <p className="text-[9px] uppercase tracking-widest mb-2" style={{ color: "#525252" }}>
              Turn {turn.turn_index + 1} — {turn.llm_messages!.length} messages
            </p>
          )}
          <div className="space-y-2">
            {turn.llm_messages!.map((msg, mi) => (
              <div key={mi} className="rounded-lg p-2.5 text-xs leading-relaxed"
                style={msgStyles[msg.role] ?? msgStyles.user}>
                <p className="text-[9px] uppercase tracking-widest mb-1.5" style={{ color: "#525252" }}>{msg.role}</p>
                <p style={{ whiteSpace: "pre-wrap" }}>{msg.content.slice(0, 500)}{msg.content.length > 500 ? "…" : ""}</p>
              </div>
            ))}
          </div>
        </div>
      ))}
    </div>
  );
}

// ── Metadata tab ──────────────────────────────────────────────────────────────

function MetaTab({ row, agent, detail }: { row: LlmTraceRow; agent: AgentResponse | null; detail: LlmTraceDetail }) {
  const rows: [string, string][] = [
    ["Call ID",       row.id.slice(0, 12).toUpperCase()],
    ["Agent",         agent?.name ?? "—"],
    ["Mode",          agent?.engine_mode === "realtime" ? "Realtime" : "Pipeline"],
    ["LLM provider",  agent?.llm_provider ?? "—"],
    ["Model",         detail.llm_model ?? agent?.llm_model ?? "—"],
    ["STT provider",  agent?.stt_provider ?? "—"],
    ["TTS provider",  agent?.tts_provider ?? "—"],
    ["Voice",         agent?.speaker ?? "—"],
    ["Turn count",    String(row.turn_count)],
    ["Duration",      row.duration_seconds != null ? `${row.duration_seconds}s` : "—"],
    ["Caller",        row.caller_number ?? (row.transport === "webrtc" ? "You (Browser)" : "—")],
    ["Status",        detail.trace_status],
    ["Timestamp",     new Date(row.created_at).toLocaleString("en-IN")],
  ];
  return (
    <div>
      <p className="text-[9px] uppercase tracking-widest mb-2" style={{ color: "#525252" }}>Call metadata</p>
      {rows.map(([k, v]) => (
        <div key={k} className="flex justify-between py-1.5 text-[11px]"
          style={{ borderBottom: "0.5px solid rgba(255,255,255,0.05)" }}>
          <span style={{ color: "#767676" }}>{k}</span>
          <span className="font-mono text-[10px] text-right" style={{ color: "#FFFFFF" }}>{v}</span>
        </div>
      ))}
    </div>
  );
}
```

- [ ] **Step 2: TypeScript check**

Run: `cd smax_frontend && npx tsc --noEmit`
Expected: 0 errors. Fix any type errors found.

- [ ] **Step 3: Commit**

```bash
cd smax_frontend && git add app/dashboard/traces/page.tsx && git commit -m "feat: new LLM traces page — latency timeline, token bars, message thread, metadata tab"
```

---

## Self-Review

### Spec Coverage

| Spec requirement | Covered by |
|---|---|
| Rename `/traces` → `/transcripts` | Task 5 (move file, update sidebar) |
| New `/traces` = LLM traces screen | Task 7 |
| Stat strip: total traces, avg latency, tokens, errors | Task 7 (`LlmTracesPage`) |
| Filter bar: search, agent, status | Task 7 |
| Trace list: Call/Agent, Model, Latency, Tokens, Status, Time | Task 7 |
| Latency color: green < 500ms, amber < 1200ms, red ≥ 1200ms | Task 7 (`latencyColor`) |
| Status pills: Success/Slow/Error | Task 7 (`TracePill`) |
| Detail panel: Spans tab with STT/LLM/TTS bars | Task 7 (`SpansTab`) |
| Detail panel: Token usage bars + cost estimate | Task 7 (`SpansTab`) |
| Detail panel: Messages tab (system/user/assistant thread) | Tasks 2 + 7 |
| Detail panel: Metadata tab (all call/agent fields) | Task 7 (`MetaTab`) |
| `llm_model` stored per turn | Tasks 1 + 2 |
| `llm_messages` stored per turn | Tasks 1 + 2 |
| `GET /calls/traces` endpoint | Tasks 3 + 4 |
| `GET /calls/{id}/llm-trace` endpoint | Tasks 3 + 4 |
| `api.traces.list()` + `api.traces.getDetail()` | Task 6 |
| Sidebar links updated | Task 5 |

### Placeholder Scan
No TBD, TODO, or incomplete code. All components fully implemented inline.

### Type Consistency
- `LlmTraceRow` defined in Task 6 (`api.ts`), used as state type in Task 7. Field names match.
- `LlmTraceDetail` with `turns: TurnSpan[]` defined in Task 6, returned from `api.traces.getDetail()`, consumed by `SpansTab`/`MessagesTab`/`MetaTab` in Task 7. Consistent.
- `detail.trace_status` is `"success" | "slow" | "error" | "no_turns"` in both schema (Task 4) and TypeScript interface (Task 6). Consistent.
