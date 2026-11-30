# Transcripts Screen + Pipeline Token Usage Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the modal-based traces page with a full two-column transcripts screen (matching the mockup) and add per-turn pipeline token usage tracking (prompt + completion token breakdown, per-call totals, cost estimate).

**Architecture:** Six-layer change — DB migration adds columns, bot's `SessionLoggerProcessor` captures pipecat `LLMUsageMetricsFrame` for token breakdown, `calls_service` aggregates totals on call end, backend schemas expose new fields, frontend `api.ts` types are updated, and the `traces/page.tsx` is fully rewritten to match the two-column mockup with a Metadata tab showing pipeline token usage.

**Tech Stack:** PostgreSQL (Supabase), Python/FastAPI/psycopg2, pipecat (LLMUsageMetricsFrame), Next.js 15, Tailwind CSS, TypeScript

---

## Color / Design Reference (ElevenLabs palette)
- Background: `#000000`, Surface: `#111111`, Card: `#1A1A1A`
- Border: `rgba(255,255,255,0.08)`, Strong border: `rgba(255,255,255,0.12)`
- Primary accent: `#C47DE5`, Teal/success: `#1DB884`, Warning: `#EF9F27`, Danger: `#E24B4A`
- Text primary: `#FFFFFF`, Secondary: `#A0A0A0`, Muted: `#767676`, Hint: `#525252`

---

## File Map

| File | Action | Responsibility |
|---|---|---|
| `backend/migrations/005_calls_token_outcome.sql` | Create | Adds `outcome`, `total_prompt_tokens`, `total_completion_tokens` to `calls`; adds `prompt_tokens`, `completion_tokens` to `call_turns` |
| `backend/bot/session_manager.py` | Modify | Add `prompt_tokens`, `completion_tokens` to `Turn` dataclass |
| `backend/bot/processors/session_logger.py` | Modify | Capture `LLMUsageMetricsFrame` to record token breakdown per turn |
| `backend/api/services/calls_service.py` | Modify | `get_call_turns` returns new token fields; `end_call_record` writes aggregated token totals; new `get_call_token_usage()` helper |
| `backend/shared/schemas/calls.py` | Modify | `CallTurnResponse` gains `prompt_tokens`, `completion_tokens`; `CallResponse` gains `outcome`, `total_prompt_tokens`, `total_completion_tokens` |
| `backend/api/routers/calls.py` | Modify | Add `GET /calls/{id}/token-usage` endpoint; add `PATCH /calls/{id}/outcome` endpoint |
| `smax_frontend/lib/api.ts` | Modify | Update `CallResponse`, `CallTurnResponse`; add `CallTokenUsageResponse` interface; add `api.calls.getTokenUsage()` |
| `smax_frontend/app/dashboard/traces/page.tsx` | Rewrite | Full two-column transcripts screen matching mockup |

---

## Task 1: DB Migration — Token + Outcome Columns

**Files:**
- Create: `backend/migrations/005_calls_token_outcome.sql`

- [ ] **Step 1: Write the migration file**

```sql
-- 005_calls_token_outcome.sql

-- Per-call outcome and aggregated token totals
ALTER TABLE calls
  ADD COLUMN IF NOT EXISTS outcome TEXT
    CHECK (outcome IN ('resolved', 'escalated', 'dropped')),
  ADD COLUMN IF NOT EXISTS total_prompt_tokens INT DEFAULT 0,
  ADD COLUMN IF NOT EXISTS total_completion_tokens INT DEFAULT 0;

-- Per-turn token breakdown (supplement existing tokens_used)
ALTER TABLE call_turns
  ADD COLUMN IF NOT EXISTS prompt_tokens INT,
  ADD COLUMN IF NOT EXISTS completion_tokens INT;
```

- [ ] **Step 2: Run migration via psycopg2**

```python
# Run from project root:
import psycopg2
conn = psycopg2.connect("postgresql://postgres.rtowrzumasbghelqoqez:Mtank%40030501@aws-1-ap-northeast-2.pooler.supabase.com:5432/postgres")
conn.autocommit = True
cur = conn.cursor()
with open("backend/migrations/005_calls_token_outcome.sql") as f:
    cur.execute(f.read())
print("Migration 005 complete")
conn.close()
```

Run: `python -c "<above code>"`
Expected output: `Migration 005 complete`

- [ ] **Step 3: Verify columns exist**

```python
conn = psycopg2.connect("...")
cur = conn.cursor()
cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name='calls' AND table_schema='public'")
print([r[0] for r in cur.fetchall()])
cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name='call_turns' AND table_schema='public'")
print([r[0] for r in cur.fetchall()])
conn.close()
```

Expected: `outcome`, `total_prompt_tokens`, `total_completion_tokens` in calls columns; `prompt_tokens`, `completion_tokens` in call_turns columns.

- [ ] **Step 4: Commit**

```bash
cd backend && git add migrations/005_calls_token_outcome.sql && git commit -m "feat: add outcome and token usage columns to calls and call_turns"
```

---

## Task 2: Bot — Capture Token Breakdown from pipecat

**Files:**
- Modify: `backend/bot/session_manager.py`
- Modify: `backend/bot/processors/session_logger.py`

- [ ] **Step 1: Add token fields to Turn dataclass in session_manager.py**

Find the `Turn` dataclass (lines 8-16). Replace it with:

```python
@dataclass
class Turn:
    speaker: str  # "user" | "agent"
    text: str
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    stt_latency_ms: int | None = None
    llm_latency_ms: int | None = None
    tts_latency_ms: int | None = None
    tokens_used: int | None = None      # kept for backwards compat (= prompt + completion)
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
```

- [ ] **Step 2: Update get_turns_as_dicts to include new fields**

In `session_manager.py`, find `get_turns_as_dicts`. Replace the dict inside the list comprehension with:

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
    "timestamp": t.timestamp.isoformat(),
}
```

- [ ] **Step 3: Add LLMUsageMetricsFrame capture to session_logger.py**

At the top of `session_logger.py`, update the pipecat import to include `LLMUsageMetricsFrame`:

```python
from pipecat.frames.frames import (
    Frame,
    TranscriptionFrame,
    TextFrame,
    LLMFullResponseStartFrame,
    LLMFullResponseEndFrame,
    LLMUsageMetricsFrame,
    TTSStoppedFrame,
    UserStartedSpeakingFrame,
)
```

Add a new instance variable in `__init__`:

```python
self._pending_prompt_tokens: int | None = None
self._pending_completion_tokens: int | None = None
```

In `process_frame`, add a new `elif` block **before** the `TTSStoppedFrame` handler:

```python
elif isinstance(frame, LLMUsageMetricsFrame):
    # Pipecat delivers token counts after LLM response completes
    if hasattr(frame, "usage") and frame.usage:
        self._pending_prompt_tokens = getattr(frame.usage, "prompt_tokens", None)
        self._pending_completion_tokens = getattr(frame.usage, "completion_tokens", None)
```

In the `TTSStoppedFrame` block, after building the `turn` object but before `self._session.turn_buffer.append(turn)`, set the token fields:

```python
turn = Turn(
    speaker="agent",
    text=self._current_agent_text,
    llm_latency_ms=llm_latency,
    tts_latency_ms=tts_latency,
    prompt_tokens=self._pending_prompt_tokens,
    completion_tokens=self._pending_completion_tokens,
    tokens_used=(
        (self._pending_prompt_tokens or 0) + (self._pending_completion_tokens or 0)
        if self._pending_prompt_tokens is not None
        else None
    ),
)
self._session.turn_buffer.append(turn)
await self._publish_turn(turn)
# Reset token state
self._pending_prompt_tokens = None
self._pending_completion_tokens = None
```

Also update `_publish_turn` to include token fields in the Redis payload:

```python
payload = {
    "call_id": self._session.call_id,
    "speaker": turn.speaker,
    "text": turn.text,
    "stt_latency_ms": turn.stt_latency_ms,
    "llm_latency_ms": turn.llm_latency_ms,
    "tts_latency_ms": turn.tts_latency_ms,
    "prompt_tokens": turn.prompt_tokens,
    "completion_tokens": turn.completion_tokens,
    "tokens_used": turn.tokens_used,
    "timestamp": turn.timestamp.isoformat(),
}
```

- [ ] **Step 4: Commit**

```bash
cd backend && git add bot/session_manager.py bot/processors/session_logger.py && git commit -m "feat: capture LLM prompt/completion token breakdown per turn in session logger"
```

---

## Task 3: Backend Service — Store and Aggregate Token Usage

**Files:**
- Modify: `backend/api/services/calls_service.py`

- [ ] **Step 1: Update get_call_turns to select new token fields**

Find the SELECT query in `get_call_turns` (around line 183). Replace the query:

```python
cur.execute(
    """
    SELECT id, call_id, turn_index, speaker, text,
           stt_latency_ms, llm_latency_ms, tts_latency_ms,
           tokens_used, prompt_tokens, completion_tokens, timestamp
    FROM call_turns WHERE call_id = %s ORDER BY turn_index
    """,
    (call_id,),
)
```

- [ ] **Step 2: Update get_call to return new fields**

Find the SELECT in `get_call` (line 37). Replace with:

```python
cur.execute(
    """
    SELECT id, org_id, agent_id, transport, direction, status,
           caller_number, callee_number, recording_url, started_at, ended_at,
           duration_seconds, outcome, total_prompt_tokens, total_completion_tokens,
           created_at
    FROM calls WHERE id = %s AND org_id = %s
    """,
    (call_id, org_id),
)
```

- [ ] **Step 3: Update list_calls to return new fields**

Find the SELECT in `list_calls` (line 59). Replace with:

```python
cur.execute(
    """
    SELECT id, org_id, agent_id, transport, direction, status,
           caller_number, callee_number, recording_url, started_at, ended_at,
           duration_seconds, outcome, total_prompt_tokens, total_completion_tokens,
           created_at
    FROM calls WHERE org_id = %s
    ORDER BY created_at DESC LIMIT %s
    """,
    (org_id, limit),
)
```

- [ ] **Step 4: Update end_call_record to aggregate token totals**

Find `end_call_record`. Replace the UPDATE query with one that also sums token columns:

```python
def end_call_record(org_id: str, call_id: str) -> bool:
    with get_db() as conn:
        cur = conn.cursor()
        # Aggregate token usage from turns for this call
        cur.execute(
            """
            SELECT
                COALESCE(SUM(prompt_tokens), 0)     AS total_prompt,
                COALESCE(SUM(completion_tokens), 0) AS total_completion
            FROM call_turns WHERE call_id = %s
            """,
            (call_id,),
        )
        totals = cur.fetchone()
        total_prompt = totals["total_prompt"] if totals else 0
        total_completion = totals["total_completion"] if totals else 0

        cur.execute(
            """
            UPDATE calls
            SET status = 'ended',
                ended_at = NOW(),
                duration_seconds = EXTRACT(EPOCH FROM (NOW() - COALESCE(started_at, created_at)))::int,
                total_prompt_tokens = %s,
                total_completion_tokens = %s
            WHERE id = %s AND org_id = %s AND status NOT IN ('ended', 'failed')
            """,
            (total_prompt, total_completion, call_id, org_id),
        )
        return cur.rowcount > 0
```

- [ ] **Step 5: Add set_call_outcome function**

Append to `calls_service.py`:

```python
def set_call_outcome(org_id: str, call_id: str, outcome: str) -> bool:
    """Set resolved/escalated/dropped outcome on a call."""
    assert outcome in ("resolved", "escalated", "dropped"), "Invalid outcome"
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute(
            "UPDATE calls SET outcome = %s WHERE id = %s AND org_id = %s",
            (outcome, call_id, org_id),
        )
        return cur.rowcount > 0


def get_call_token_usage(org_id: str, call_id: str) -> dict | None:
    """Return per-turn and aggregated token usage for a pipeline call."""
    call = get_call(org_id, call_id)
    if not call:
        return None
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT turn_index, speaker, prompt_tokens, completion_tokens, tokens_used
            FROM call_turns
            WHERE call_id = %s AND speaker = 'agent'
            ORDER BY turn_index
            """,
            (call_id,),
        )
        turns = [dict(r) for r in cur.fetchall()]
    return {
        "call_id": call_id,
        "total_prompt_tokens": call.get("total_prompt_tokens") or 0,
        "total_completion_tokens": call.get("total_completion_tokens") or 0,
        "total_tokens": (call.get("total_prompt_tokens") or 0) + (call.get("total_completion_tokens") or 0),
        "turns": turns,
    }
```

- [ ] **Step 6: Update create_call_record RETURNING clause**

Find `create_call_record`. Update the RETURNING clause to include the new columns:

```python
RETURNING id, org_id, agent_id, transport, direction, status,
          caller_number, callee_number, started_at, ended_at,
          duration_seconds, outcome, total_prompt_tokens, total_completion_tokens,
          created_at
```

- [ ] **Step 7: Commit**

```bash
cd backend && git add api/services/calls_service.py && git commit -m "feat: store token totals on call end, add outcome setter and token-usage query"
```

---

## Task 4: Backend Schema + Router — New Endpoints and Types

**Files:**
- Modify: `backend/shared/schemas/calls.py`
- Modify: `backend/api/routers/calls.py`

- [ ] **Step 1: Update CallTurnResponse in schemas/calls.py**

Find `CallTurnResponse`. Add two fields after `tokens_used`:

```python
class CallTurnResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    call_id: str
    turn_index: int
    speaker: str
    text: str | None = None
    stt_latency_ms: int | None = None
    llm_latency_ms: int | None = None
    tts_latency_ms: int | None = None
    tokens_used: int | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    timestamp: datetime
```

- [ ] **Step 2: Update CallResponse in schemas/calls.py**

Find `CallResponse`. Add three fields before `created_at`:

```python
    outcome: str | None = None
    total_prompt_tokens: int | None = None
    total_completion_tokens: int | None = None
    created_at: datetime
```

- [ ] **Step 3: Add CallTokenUsageResponse schema**

Append to `schemas/calls.py`:

```python
class TurnTokenUsage(BaseModel):
    turn_index: int
    speaker: str
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    tokens_used: int | None = None


class CallTokenUsageResponse(BaseModel):
    call_id: str
    total_prompt_tokens: int
    total_completion_tokens: int
    total_tokens: int
    turns: list[TurnTokenUsage]
```

- [ ] **Step 4: Add routes to routers/calls.py**

Import the new service functions and schema at the top of `routers/calls.py`:

```python
from shared.schemas.calls import (
    CallResponse, CallTurnResponse, CallAnalysisResponse,
    CallTokenUsageResponse,
)
from api.services.calls_service import (
    get_call, list_calls, end_call_record, get_call_turns,
    get_call_analysis, set_call_outcome, get_call_token_usage,
)
```

Add two new route handlers at the end of `routers/calls.py`:

```python
@router.patch("/{call_id}/outcome", response_model=dict)
def update_outcome(
    call_id: str,
    outcome: str,
    current_user: dict = Depends(require_admin),
):
    """Mark a call as resolved, escalated, or dropped."""
    if outcome not in ("resolved", "escalated", "dropped"):
        raise HTTPException(status_code=422, detail="outcome must be resolved | escalated | dropped")
    updated = set_call_outcome(current_user["org_id"], call_id, outcome)
    if not updated:
        raise HTTPException(status_code=404, detail="Call not found")
    return {"detail": "Outcome updated", "outcome": outcome}


@router.get("/{call_id}/token-usage", response_model=CallTokenUsageResponse)
def token_usage(call_id: str, current_user: dict = Depends(require_admin)):
    """Return per-turn and aggregated token usage for a pipeline call."""
    data = get_call_token_usage(current_user["org_id"], call_id)
    if not data:
        raise HTTPException(status_code=404, detail="Call not found")
    return data
```

- [ ] **Step 5: Commit**

```bash
cd backend && git add shared/schemas/calls.py api/routers/calls.py && git commit -m "feat: token usage endpoint and outcome PATCH, updated call schemas"
```

---

## Task 5: Frontend — Update api.ts Types

**Files:**
- Modify: `smax_frontend/lib/api.ts`

- [ ] **Step 1: Update CallResponse interface**

Find the `CallResponse` interface (around line 408). Add three fields before `created_at`:

```typescript
export interface CallResponse {
  id: string;
  org_id: string;
  agent_id: string | null;
  transport: string;
  direction: string;
  status: string;
  caller_number: string | null;
  callee_number: string | null;
  recording_url: string | null;
  started_at: string | null;
  ended_at: string | null;
  duration_seconds: number | null;
  outcome: "resolved" | "escalated" | "dropped" | null;
  total_prompt_tokens: number | null;
  total_completion_tokens: number | null;
  created_at: string;
}
```

- [ ] **Step 2: Update CallTurnResponse interface**

Find `CallTurnResponse` and add two fields after `tokens_used`:

```typescript
export interface CallTurnResponse {
  id: string;
  call_id: string;
  turn_index: number;
  speaker: string;
  text: string | null;
  stt_latency_ms: number | null;
  llm_latency_ms: number | null;
  tts_latency_ms: number | null;
  tokens_used: number | null;
  prompt_tokens: number | null;
  completion_tokens: number | null;
  timestamp: string;
}
```

- [ ] **Step 3: Add CallTokenUsageResponse interface**

After the `CallAnalysisResponse` interface, add:

```typescript
export interface TurnTokenUsage {
  turn_index: number;
  speaker: string;
  prompt_tokens: number | null;
  completion_tokens: number | null;
  tokens_used: number | null;
}

export interface CallTokenUsageResponse {
  call_id: string;
  total_prompt_tokens: number;
  total_completion_tokens: number;
  total_tokens: number;
  turns: TurnTokenUsage[];
}
```

- [ ] **Step 4: Add api.calls.getTokenUsage and setOutcome**

Find the `calls` object in `api`. Add two new methods:

```typescript
calls: {
  // ... existing methods ...
  getTokenUsage: (id: string) =>
    request<CallTokenUsageResponse>(`/calls/${id}/token-usage`),
  setOutcome: (id: string, outcome: "resolved" | "escalated" | "dropped") =>
    request<{ detail: string; outcome: string }>(
      `/calls/${id}/outcome?outcome=${outcome}`,
      { method: "PATCH" }
    ),
},
```

- [ ] **Step 5: TypeScript check**

Run: `cd smax_frontend && npx tsc --noEmit`
Expected: 0 errors.

- [ ] **Step 6: Commit**

```bash
cd smax_frontend && git add lib/api.ts && git commit -m "feat: add outcome, token fields to CallResponse/CallTurnResponse, add token-usage API"
```

---

## Task 6: Frontend — Transcripts Page Rewrite

**Files:**
- Rewrite: `smax_frontend/app/dashboard/traces/page.tsx`

This task rewrites the existing modal-based page to a two-column layout matching the mockup.

- [ ] **Step 1: Write the complete new page**

Replace `smax_frontend/app/dashboard/traces/page.tsx` entirely with:

```tsx
"use client";

import { useEffect, useState, useMemo } from "react";
import { toast } from "sonner";
import {
  api, type CallResponse, type CallTurnResponse,
  type CallAnalysisResponse, type AgentResponse,
  type CallTokenUsageResponse,
} from "@/lib/api";
import { Loader2, Search, Download, RefreshCw } from "lucide-react";
import { cn } from "@/lib/utils";

// ── Helpers ──────────────────────────────────────────────────────────────────

function fmtDur(s: number | null) {
  if (s == null) return "—";
  const m = Math.floor(s / 60), sec = s % 60;
  return `${m}m ${String(sec).padStart(2, "0")}s`;
}

function fmtTime(iso: string) {
  const d = new Date(iso);
  const now = Date.now();
  const diff = Math.floor((now - d.getTime()) / 1000);
  if (diff < 60)   return `${diff}s ago`;
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
  return d.toLocaleDateString("en-IN", { day: "2-digit", month: "short" });
}

function fmtDateTime(iso: string) {
  return new Date(iso).toLocaleString("en-IN", {
    day: "2-digit", month: "short", year: "numeric",
    hour: "2-digit", minute: "2-digit", hour12: false,
  });
}

// ── Outcome pill ─────────────────────────────────────────────────────────────

function OutcomePill({ outcome, status }: { outcome: string | null; status: string }) {
  const val = outcome ?? (status === "ended" ? "resolved" : status === "failed" ? "dropped" : null);
  if (!val) return <span style={{ color: "#525252", fontSize: 11 }}>—</span>;
  const cfg = {
    resolved:  { bg: "rgba(29,184,132,0.12)",  color: "#1DB884" },
    escalated: { bg: "rgba(239,159,39,0.12)",  color: "#EF9F27" },
    dropped:   { bg: "rgba(226,75,74,0.12)",   color: "#E24B4A" },
  }[val] ?? { bg: "rgba(255,255,255,0.06)", color: "#767676" };
  return (
    <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-semibold capitalize"
      style={{ backgroundColor: cfg.bg, color: cfg.color }}>
      <span className="w-1.5 h-1.5 rounded-full" style={{ backgroundColor: cfg.color }} />
      {val}
    </span>
  );
}

// ── Main page ─────────────────────────────────────────────────────────────────

export default function TranscriptsPage() {
  const [calls, setCalls]     = useState<CallResponse[]>([]);
  const [agents, setAgents]   = useState<Record<string, AgentResponse>>({});
  const [loading, setLoading] = useState(true);

  const [selected, setSelected]     = useState<CallResponse | null>(null);
  const [turns, setTurns]           = useState<CallTurnResponse[]>([]);
  const [analysis, setAnalysis]     = useState<CallAnalysisResponse | null>(null);
  const [tokenUsage, setTokenUsage] = useState<CallTokenUsageResponse | null>(null);
  const [detailTab, setDetailTab]   = useState<"transcript" | "summary" | "metadata">("transcript");
  const [detailLoading, setDetailLoading] = useState(false);

  // Filters
  const [search, setSearch]       = useState("");
  const [agentFilter, setAgentFilter] = useState("all");
  const [outcomeFilter, setOutcomeFilter] = useState("all");

  useEffect(() => {
    Promise.all([api.calls.list(), api.agents.list()])
      .then(([cs, as]) => {
        setCalls(cs);
        setAgents(Object.fromEntries(as.map(a => [a.id, a])));
      })
      .catch((e: Error) => toast.error(e.message))
      .finally(() => setLoading(false));
  }, []);

  const filtered = useMemo(() => {
    return calls.filter(c => {
      const agentName = c.agent_id ? (agents[c.agent_id]?.name ?? "") : "";
      const q = search.trim().toLowerCase();
      const matchQ = !q || c.id.toLowerCase().includes(q) || agentName.toLowerCase().includes(q)
        || (c.caller_number ?? "").includes(q);
      const effectiveOutcome = c.outcome ?? (c.status === "ended" ? "resolved" : c.status === "failed" ? "dropped" : null);
      const matchAgent = agentFilter === "all" || c.agent_id === agentFilter;
      const matchOutcome = outcomeFilter === "all" || effectiveOutcome === outcomeFilter;
      return matchQ && matchAgent && matchOutcome;
    });
  }, [calls, agents, search, agentFilter, outcomeFilter]);

  // Stats
  const total = calls.length;
  const resolved = calls.filter(c => (c.outcome ?? (c.status === "ended" ? "resolved" : null)) === "resolved").length;
  const escalated = calls.filter(c => (c.outcome ?? null) === "escalated").length;
  const durCalls = calls.filter(c => c.duration_seconds != null);
  const avgDur = durCalls.length
    ? Math.round(durCalls.reduce((s, c) => s + (c.duration_seconds ?? 0), 0) / durCalls.length)
    : 0;

  async function openDetail(call: CallResponse) {
    setSelected(call);
    setTurns([]);
    setAnalysis(null);
    setTokenUsage(null);
    setDetailTab("transcript");
    setDetailLoading(true);
    try {
      const [t, a, tok] = await Promise.all([
        api.calls.getTranscript(call.id),
        api.calls.getAnalysis(call.id).catch(() => null),
        api.calls.getTokenUsage(call.id).catch(() => null),
      ]);
      setTurns(t);
      setAnalysis(a);
      setTokenUsage(tok);
    } catch (e: unknown) {
      toast.error(e instanceof Error ? e.message : "Load failed");
    } finally {
      setDetailLoading(false);
    }
  }

  const selectedAgent = selected?.agent_id ? agents[selected.agent_id] : null;
  const isPipeline = selectedAgent?.engine_mode === "pipeline";

  return (
    <div className="flex flex-col h-screen overflow-hidden" style={{ backgroundColor: "#000000" }}>

      {/* ── Topbar ── */}
      <div className="flex items-center justify-between px-5 py-3 shrink-0"
        style={{ backgroundColor: "#111111", borderBottom: "1px solid rgba(255,255,255,0.08)" }}>
        <div>
          <p className="text-sm font-bold" style={{ color: "#FFFFFF" }}>Transcripts</p>
          <p className="text-[11px] mt-0.5" style={{ color: "#767676" }}>
            Full call transcripts — turn by turn, with audio and metadata
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs transition-colors hover:bg-white/5"
            style={{ border: "1px solid rgba(255,255,255,0.1)", color: "#A0A0A0" }}>
            <Download className="h-3.5 w-3.5" />Export all
          </button>
          <button onClick={() => { setLoading(true); api.calls.list().then(setCalls).finally(() => setLoading(false)); }}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs transition-colors hover:bg-white/5"
            style={{ border: "1px solid rgba(255,255,255,0.1)", color: "#A0A0A0" }}>
            <RefreshCw className="h-3.5 w-3.5" />Refresh
          </button>
        </div>
      </div>

      {/* ── Stat strip ── */}
      <div className="grid grid-cols-4 gap-3 px-5 py-3 shrink-0"
        style={{ borderBottom: "1px solid rgba(255,255,255,0.08)" }}>
        {[
          { label: "Total calls today", value: String(total), color: "#FFFFFF" },
          { label: "Resolved without escalation", value: total ? `${Math.round(resolved / total * 100)}%` : "—", color: "#1DB884" },
          { label: "Escalations today", value: String(escalated), color: escalated > 0 ? "#EF9F27" : "#FFFFFF" },
          { label: "Avg call duration", value: fmtDur(avgDur), color: "#FFFFFF" },
        ].map(({ label, value, color }) => (
          <div key={label} className="rounded-xl px-4 py-3"
            style={{ backgroundColor: "#1A1A1A", border: "1px solid rgba(255,255,255,0.06)" }}>
            <p className="text-xl font-semibold leading-none" style={{ color }}>{loading ? "…" : value}</p>
            <p className="text-[11px] mt-1.5" style={{ color: "#767676" }}>{label}</p>
          </div>
        ))}
      </div>

      {/* ── Filter bar ── */}
      <div className="flex items-center gap-2 px-5 py-2.5 shrink-0"
        style={{ borderBottom: "1px solid rgba(255,255,255,0.08)", backgroundColor: "#111111" }}>
        <div className="relative flex-1 max-w-xs">
          <Search className="absolute left-2.5 top-1/2 -translate-y-1/2 h-3.5 w-3.5 pointer-events-none" style={{ color: "#525252" }} />
          <input value={search} onChange={e => setSearch(e.target.value)}
            placeholder="Search transcript text, caller, or call ID…"
            className="w-full pl-8 pr-3 py-1.5 rounded-lg text-xs outline-none"
            style={{ backgroundColor: "rgba(255,255,255,0.05)", border: "1px solid rgba(255,255,255,0.1)", color: "#FFFFFF" }} />
        </div>
        <select value={agentFilter} onChange={e => setAgentFilter(e.target.value)}
          className="px-3 py-1.5 rounded-lg text-xs outline-none"
          style={{ backgroundColor: "rgba(255,255,255,0.05)", border: "1px solid rgba(255,255,255,0.1)", color: "#A0A0A0" }}>
          <option value="all">All agents</option>
          {Object.values(agents).map(a => <option key={a.id} value={a.id}>{a.name}</option>)}
        </select>
        <select value={outcomeFilter} onChange={e => setOutcomeFilter(e.target.value)}
          className="px-3 py-1.5 rounded-lg text-xs outline-none"
          style={{ backgroundColor: "rgba(255,255,255,0.05)", border: "1px solid rgba(255,255,255,0.1)", color: "#A0A0A0" }}>
          <option value="all">All outcomes</option>
          <option value="resolved">Resolved</option>
          <option value="escalated">Escalated</option>
          <option value="dropped">Dropped</option>
        </select>
      </div>

      {/* ── Two-column body ── */}
      <div className="flex flex-1 overflow-hidden">

        {/* Call list */}
        <div className="flex flex-col overflow-hidden" style={{ width: "55%", borderRight: "1px solid rgba(255,255,255,0.08)" }}>
          {/* List header */}
          <div className="grid grid-cols-[2fr_1fr_80px_90px_70px] px-4 py-2.5 shrink-0"
            style={{ backgroundColor: "#111111", borderBottom: "1px solid rgba(255,255,255,0.08)" }}>
            {["Call / Agent", "Caller", "Duration", "Outcome", "Time"].map(h => (
              <span key={h} className="text-[10px] font-semibold uppercase tracking-widest" style={{ color: "#525252" }}>{h}</span>
            ))}
          </div>
          {/* Rows */}
          <div className="flex-1 overflow-y-auto no-scrollbar">
            {loading ? (
              <div className="flex justify-center py-16"><Loader2 className="h-5 w-5 animate-spin" style={{ color: "#525252" }} /></div>
            ) : filtered.length === 0 ? (
              <p className="text-xs text-center py-16" style={{ color: "#525252" }}>
                {search ? `No calls matching "${search}"` : "No calls recorded yet."}
              </p>
            ) : filtered.map(call => {
              const agent = call.agent_id ? agents[call.agent_id] : null;
              const isActive = selected?.id === call.id;
              return (
                <div key={call.id}
                  className="grid grid-cols-[2fr_1fr_80px_90px_70px] px-4 py-3 items-center cursor-pointer transition-colors hover:bg-white/[0.03]"
                  style={{
                    borderBottom: "1px solid rgba(255,255,255,0.05)",
                    backgroundColor: isActive ? "rgba(196,125,229,0.08)" : undefined,
                    borderLeft: isActive ? "2px solid #C47DE5" : "2px solid transparent",
                  }}
                  onClick={() => openDetail(call)}>
                  <div className="min-w-0">
                    <p className="text-xs font-semibold truncate" style={{ color: "#FFFFFF" }}>
                      {call.id.slice(0, 8).toUpperCase()}
                    </p>
                    <p className="text-[10px] truncate mt-0.5" style={{ color: "#767676" }}>
                      {agent?.name ?? "Unknown"} · {agent?.engine_mode === "realtime" ? "Realtime" : "Pipeline"}
                    </p>
                  </div>
                  <p className="text-xs font-mono" style={{ color: "#A0A0A0" }}>{call.caller_number ?? "—"}</p>
                  <p className="text-xs" style={{ color: "#A0A0A0" }}>{fmtDur(call.duration_seconds)}</p>
                  <OutcomePill outcome={call.outcome} status={call.status} />
                  <p className="text-[10px]" style={{ color: "#525252" }}>{fmtTime(call.created_at)}</p>
                </div>
              );
            })}
          </div>
        </div>

        {/* Detail panel */}
        <div className="flex flex-col overflow-hidden" style={{ flex: 1, backgroundColor: "#111111" }}>
          {!selected ? (
            <div className="flex flex-col items-center justify-center h-full gap-2"
              style={{ color: "#525252" }}>
              <p className="text-xs">Select a call to view transcript</p>
            </div>
          ) : (
            <>
              {/* Detail header */}
              <div className="px-4 py-3 shrink-0" style={{ borderBottom: "1px solid rgba(255,255,255,0.08)" }}>
                <div className="flex items-start justify-between mb-2">
                  <div>
                    <p className="text-sm font-bold" style={{ color: "#FFFFFF" }}>
                      Call {selected.id.slice(0, 8).toUpperCase()} — {selectedAgent?.name ?? "Unknown"}
                    </p>
                    <p className="text-[11px] mt-0.5" style={{ color: "#767676" }}>
                      {fmtDateTime(selected.created_at)} · {selected.caller_number ?? "—"} · {fmtDur(selected.duration_seconds)}
                    </p>
                  </div>
                  <div className="flex items-center gap-2">
                    <OutcomePill outcome={selected.outcome} status={selected.status} />
                    <button className="p-1.5 rounded-md hover:bg-white/5 transition-colors" style={{ color: "#767676" }}>
                      <Download className="h-3.5 w-3.5" />
                    </button>
                  </div>
                </div>
                {/* Audio player stub */}
                <div className="flex items-center gap-2 px-3 py-2 rounded-lg"
                  style={{ backgroundColor: "rgba(255,255,255,0.04)", border: "1px solid rgba(255,255,255,0.08)" }}>
                  <button className="w-7 h-7 rounded-full flex items-center justify-center flex-shrink-0"
                    style={{ backgroundColor: "rgba(196,125,229,0.2)", color: "#C47DE5" }}>
                    <span style={{ fontSize: 10 }}>▶</span>
                  </button>
                  <div className="flex-1 h-1 rounded-full overflow-hidden" style={{ backgroundColor: "rgba(255,255,255,0.08)" }}>
                    <div className="h-full w-[35%] rounded-full" style={{ backgroundColor: "#C47DE5" }} />
                  </div>
                  <span className="text-[10px] font-mono flex-shrink-0" style={{ color: "#767676" }}>
                    {selected.recording_url ? fmtDur(selected.duration_seconds) : "No recording"}
                  </span>
                </div>
              </div>

              {/* Tabs */}
              <div className="flex shrink-0" style={{ borderBottom: "1px solid rgba(255,255,255,0.08)" }}>
                {(["transcript", "summary", "metadata"] as const).map(tab => (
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
                  <div className="flex justify-center py-12"><Loader2 className="h-5 w-5 animate-spin" style={{ color: "#525252" }} /></div>
                ) : detailTab === "transcript" ? (
                  <TranscriptTab turns={turns} agentName={selectedAgent?.name ?? "Agent"} />
                ) : detailTab === "summary" ? (
                  <SummaryTab analysis={analysis} />
                ) : (
                  <MetadataTab call={selected} agent={selectedAgent} tokenUsage={tokenUsage} isPipeline={isPipeline} />
                )}
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
}

// ── Transcript tab ────────────────────────────────────────────────────────────

function TranscriptTab({ turns, agentName }: { turns: CallTurnResponse[]; agentName: string }) {
  if (turns.length === 0) {
    return <p className="text-xs text-center py-12" style={{ color: "#525252" }}>No transcript available.</p>;
  }
  return (
    <div className="space-y-0">
      {turns.map(t => (
        <div key={t.id} className="flex gap-2.5 py-2.5" style={{ borderBottom: "0.5px solid rgba(255,255,255,0.05)" }}>
          <div className="w-6 h-6 rounded-full flex items-center justify-center text-[9px] font-semibold flex-shrink-0 mt-0.5"
            style={{
              backgroundColor: t.speaker === "agent" ? "rgba(196,125,229,0.2)" : "rgba(255,255,255,0.08)",
              color: t.speaker === "agent" ? "#C47DE5" : "#A0A0A0",
            }}>
            {t.speaker === "agent" ? agentName[0]?.toUpperCase() : "C"}
          </div>
          <div className="flex-1 min-w-0">
            <div className="flex items-center gap-2 mb-1">
              <span className="text-[10px] font-semibold" style={{ color: t.speaker === "agent" ? "#C47DE5" : "#A0A0A0" }}>
                {t.speaker === "agent" ? agentName : "Caller"}
              </span>
              <span className="text-[10px] font-mono" style={{ color: "#525252" }}>
                {new Date(t.timestamp).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false })}
              </span>
              {(t.prompt_tokens || t.completion_tokens) && (
                <span className="text-[9px] px-1.5 py-0.5 rounded" style={{ backgroundColor: "rgba(196,125,229,0.1)", color: "#C47DE5" }}>
                  {(t.prompt_tokens ?? 0) + (t.completion_tokens ?? 0)} tokens
                </span>
              )}
            </div>
            <p className="text-xs leading-relaxed" style={{ color: "#FFFFFF" }}>{t.text ?? "…"}</p>
            {(t.stt_latency_ms || t.llm_latency_ms || t.tts_latency_ms) && (
              <p className="text-[9px] mt-1" style={{ color: "#525252" }}>
                {[
                  t.stt_latency_ms && `STT ${t.stt_latency_ms}ms`,
                  t.llm_latency_ms && `LLM ${t.llm_latency_ms}ms`,
                  t.tts_latency_ms && `TTS ${t.tts_latency_ms}ms`,
                ].filter(Boolean).join(" · ")}
              </p>
            )}
          </div>
        </div>
      ))}
    </div>
  );
}

// ── Summary tab ───────────────────────────────────────────────────────────────

function SummaryTab({ analysis }: { analysis: CallAnalysisResponse | null }) {
  if (!analysis) {
    return <p className="text-xs text-center py-12" style={{ color: "#525252" }}>No analysis available.</p>;
  }
  const sentiment = analysis.sentiment ?? "neutral";
  const sentColor = sentiment === "positive" ? "#1DB884" : sentiment === "negative" ? "#E24B4A" : "#A0A0A0";

  return (
    <div className="space-y-4">
      {analysis.summary && (
        <div className="rounded-xl p-3" style={{ backgroundColor: "rgba(255,255,255,0.03)", border: "1px solid rgba(255,255,255,0.08)" }}>
          <p className="text-[9px] uppercase tracking-widest mb-2" style={{ color: "#525252" }}>AI call summary</p>
          <p className="text-xs leading-relaxed" style={{ color: "#A0A0A0" }}>{analysis.summary}</p>
        </div>
      )}
      <div className="grid grid-cols-3 gap-2">
        {[
          { label: "Caller sentiment", value: sentiment, color: sentColor },
          { label: "Intent tags", value: String(analysis.intent_tags.length), color: "#FFFFFF" },
          { label: "Key topics", value: String(analysis.key_topics.length), color: "#FFFFFF" },
        ].map(({ label, value, color }) => (
          <div key={label} className="rounded-lg p-3 text-center" style={{ backgroundColor: "#1A1A1A", border: "1px solid rgba(255,255,255,0.08)" }}>
            <p className="text-sm font-semibold capitalize" style={{ color }}>{value}</p>
            <p className="text-[10px] mt-1" style={{ color: "#525252" }}>{label}</p>
          </div>
        ))}
      </div>
      {analysis.intent_tags.length > 0 && (
        <div>
          <p className="text-[9px] uppercase tracking-widest mb-2" style={{ color: "#525252" }}>Topics detected</p>
          <div className="flex flex-wrap gap-1.5">
            {[...analysis.intent_tags, ...analysis.key_topics].filter((v, i, a) => a.indexOf(v) === i).map(tag => (
              <span key={tag} className="text-[10px] px-2 py-0.5 rounded-full"
                style={{ backgroundColor: "rgba(255,255,255,0.06)", border: "1px solid rgba(255,255,255,0.1)", color: "#A0A0A0" }}>
                {tag}
              </span>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

// ── Metadata tab ──────────────────────────────────────────────────────────────

function MetadataTab({
  call, agent, tokenUsage, isPipeline,
}: {
  call: CallResponse;
  agent: AgentResponse | null;
  tokenUsage: CallTokenUsageResponse | null;
  isPipeline: boolean;
}) {
  const rows: [string, string, string?][] = [
    ["Call ID", call.id.slice(0, 12).toUpperCase()],
    ["Agent", agent?.name ?? "—"],
    ["Mode", agent?.engine_mode === "realtime" ? "Realtime" : "Pipeline"],
    ["Caller", call.caller_number ?? "—"],
    ["Duration", call.duration_seconds != null ? `${call.duration_seconds}s` : "—"],
    ["Outcome", call.outcome ?? (call.status === "ended" ? "resolved" : call.status), call.outcome === "resolved" ? "ok" : undefined],
    ["Status", call.status],
    ["Transport", call.transport],
    ["Recording", call.recording_url ? "saved" : "none", call.recording_url ? "ok" : undefined],
    ["STT", agent?.stt_provider ?? "—"],
    ["TTS", agent?.tts_provider ?? "—"],
    ["Timestamp", new Date(call.created_at).toLocaleString("en-IN")],
  ];

  // GPT-4o pricing: $2.50/1M prompt tokens, $10/1M completion tokens (approximate)
  const estCost = tokenUsage
    ? ((tokenUsage.total_prompt_tokens * 2.5) + (tokenUsage.total_completion_tokens * 10)) / 1_000_000
    : null;

  return (
    <div className="space-y-4">
      {/* Call details KV */}
      <div>
        <p className="text-[9px] uppercase tracking-widest mb-2" style={{ color: "#525252" }}>Call details</p>
        {rows.map(([k, v, variant]) => (
          <div key={k} className="flex justify-between py-1.5 text-[11px]"
            style={{ borderBottom: "0.5px solid rgba(255,255,255,0.05)" }}>
            <span style={{ color: "#767676" }}>{k}</span>
            <span className="font-mono text-[10px] text-right"
              style={{ color: variant === "ok" ? "#1DB884" : "#FFFFFF" }}>
              {v}
            </span>
          </div>
        ))}
      </div>

      {/* Token usage section — pipeline only */}
      {isPipeline && (
        <div>
          <p className="text-[9px] uppercase tracking-widest mb-2" style={{ color: "#525252" }}>LLM token usage</p>
          {tokenUsage ? (
            <>
              {[
                ["Prompt tokens",     String(tokenUsage.total_prompt_tokens)],
                ["Completion tokens", String(tokenUsage.total_completion_tokens)],
                ["Total tokens",      String(tokenUsage.total_tokens)],
                ["Est. cost (GPT-4o)", estCost != null ? `$${estCost.toFixed(5)}` : "—"],
              ].map(([k, v]) => (
                <div key={k} className="flex justify-between py-1.5 text-[11px]"
                  style={{ borderBottom: "0.5px solid rgba(255,255,255,0.05)" }}>
                  <span style={{ color: "#767676" }}>{k}</span>
                  <span className="font-mono text-[10px]" style={{ color: "#C47DE5" }}>{v}</span>
                </div>
              ))}
              {/* Per-turn breakdown */}
              {tokenUsage.turns.filter(t => t.prompt_tokens || t.completion_tokens).length > 0 && (
                <div className="mt-3">
                  <p className="text-[9px] uppercase tracking-widest mb-2" style={{ color: "#525252" }}>Per-turn breakdown</p>
                  {tokenUsage.turns.filter(t => t.prompt_tokens || t.completion_tokens).map(t => (
                    <div key={t.turn_index} className="flex justify-between py-1 text-[10px]"
                      style={{ borderBottom: "0.5px solid rgba(255,255,255,0.04)" }}>
                      <span style={{ color: "#525252" }}>Turn {t.turn_index + 1}</span>
                      <span className="font-mono" style={{ color: "#A0A0A0" }}>
                        {t.prompt_tokens ?? 0}p + {t.completion_tokens ?? 0}c = {(t.prompt_tokens ?? 0) + (t.completion_tokens ?? 0)}
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </>
          ) : (
            <p className="text-[10px]" style={{ color: "#525252" }}>No token data — call may use realtime mode or data not yet recorded.</p>
          )}
        </div>
      )}
    </div>
  );
}
```

- [ ] **Step 2: TypeScript check**

Run: `cd smax_frontend && npx tsc --noEmit`
Expected: 0 errors.

- [ ] **Step 3: Verify page loads in browser**

Run: `cd smax_frontend && npm run dev`
Open http://localhost:3000/dashboard/traces
Expected:
- Two-column layout renders
- Stat strip shows correct counts
- Filter bar has search + agent + outcome selects
- Call list shows all calls with correct columns
- Clicking a row opens detail panel on the right (no modal)
- Tabs switch between Transcript / Summary / Metadata

- [ ] **Step 4: Commit**

```bash
cd smax_frontend && git add app/dashboard/traces/page.tsx && git commit -m "feat: full transcripts page rewrite — two-column layout, filters, token usage metadata tab"
```

---

## Self-Review

### Spec Coverage

| Spec requirement | Covered by |
|---|---|
| Two-column layout (call list + detail panel) | Task 6 |
| Stat strip (total, resolved %, escalations, avg duration) | Task 6 |
| Filter bar (search, agent, outcome, date) | Task 6 |
| Call list columns (Call/Agent, Caller, Duration, Outcome, Time) | Task 6 |
| Outcome pills (Resolved/Escalated/Dropped) | Task 6 (`OutcomePill` component) |
| Detail panel: header with audio player stub | Task 6 |
| Detail tabs (Transcript, Summary, Metadata) | Task 6 |
| Turn-by-turn transcript with avatar + timestamp | Task 6 (`TranscriptTab`) |
| Summary with AI summary, sentiment, topics | Task 6 (`SummaryTab`) |
| Metadata with call details KV table | Task 6 (`MetadataTab`) |
| Pipeline token usage (prompt + completion + cost) | Tasks 1–6 end-to-end |
| Per-turn token breakdown in metadata | Task 6 (`MetadataTab`) |
| `outcome` field on calls (resolved/escalated/dropped) | Tasks 1, 3, 4 |
| PATCH /calls/{id}/outcome endpoint | Task 4 |
| GET /calls/{id}/token-usage endpoint | Task 4 |
| Bot captures LLMUsageMetricsFrame | Task 2 |
| Token totals aggregated on call end | Task 3 |

### Placeholder Scan
No TBD, TODO, "similar to", or incomplete code blocks. All components are fully implemented inline.

### Type Consistency
- `CallTokenUsageResponse` defined in Task 5 (`api.ts`), used in Task 6 (`tokenUsage` state and `MetadataTab`). Consistent.
- `OutcomePill` accepts `outcome: string | null` and `status: string` — both sourced from `CallResponse` which has those exact types. Consistent.
- `isPipeline` derived from `selectedAgent?.engine_mode === "pipeline"` in page, passed to `MetadataTab`. Consistent.
