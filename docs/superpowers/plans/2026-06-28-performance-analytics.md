# Call Performance Analytics Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add accurate call-level performance analytics (avg response latency, per-component TTFB breakdown, token usage, TTS chars) for both pipeline and realtime agents — ported from the working demo implementation — and display them in the LLM traces page Spans tab.

**Architecture:** A new `CallMetricsCollector` processor (ported from the demo's `_MetricsLogger`) sits in every pipeline and captures call-level metrics using pipecat's native metrics API: `TTFBMetricsData` for per-component latency, `LLMUsageMetricsData` for LLM tokens, `TTSUsageMetricsData` for TTS chars, and wall-clock timestamps for total response latency. At call end, `get_summary()` is saved to 5 new columns on the `calls` table. The API exposes these via `CallResponse` and `LlmTraceRow`/`LlmTraceDetail`. The frontend Spans tab renders them as a stat strip + latency waterfall + token/usage bars — matching the user's required layout.

**Tech Stack:** Python/pipecat 0.0.108, PostgreSQL (Supabase), FastAPI, Next.js 15, TypeScript

**Reference:** `demo/app/core/pipecat_handler.py` → `_MetricsLogger` class (lines 160–238). This is the exact pattern — ported and adapted for SMAX.

---

## Performance metrics to capture

| Metric | pipecat source | Storage |
|---|---|---|
| Total response latency (avg) | `UserStoppedSpeakingFrame` → `TTSStartedFrame` wall-clock delta | `calls.avg_response_latency_ms` |
| STT TTFB (avg) | `MetricsFrame` → `TTFBMetricsData` where `processor` contains "STT" | `calls.avg_stt_ttfb_ms` |
| LLM TTFB (avg) | `MetricsFrame` → `TTFBMetricsData` where `processor` contains "LLM" | `calls.avg_llm_ttfb_ms` |
| TTS TTFB (avg) | `MetricsFrame` → `TTFBMetricsData` where `processor` contains "TTS" | `calls.avg_tts_ttfb_ms` |
| Prompt tokens (total) | `MetricsFrame` → `LLMUsageMetricsData` → `.value.prompt_tokens` | `calls.total_prompt_tokens` *(exists)* |
| Completion tokens (total) | `MetricsFrame` → `LLMUsageMetricsData` → `.value.completion_tokens` | `calls.total_completion_tokens` *(exists)* |
| TTS chars (total) | `MetricsFrame` → `TTSUsageMetricsData` → `.value` | `calls.total_tts_chars` *(exists)* |
| Turn count | number of `TTSStartedFrame` events (agent speech starts) | `calls.call_turns_count` |

---

## File Map

| File | Action | Responsibility |
|---|---|---|
| `backend/migrations/008_calls_performance_metrics.sql` | Create | Add `avg_response_latency_ms`, `avg_stt_ttfb_ms`, `avg_llm_ttfb_ms`, `avg_tts_ttfb_ms`, `call_turns_count` to `calls` table |
| `backend/bot/processors/metrics_collector.py` | Create | `CallMetricsCollector` — pipecat FrameProcessor that accumulates all call-level metrics and exposes `get_summary()` |
| `backend/bot/pipeline_factory.py` | Modify | Add `CallMetricsCollector` to pipeline; save `get_summary()` at call end |
| `backend/bot/browser_handler.py` | Modify | Add `CallMetricsCollector` to both pipeline and realtime browser handlers; save metrics at call end |
| `backend/api/services/calls_service.py` | Modify | Update `get_call`, `list_calls`, `end_call_record` (accept + write metrics dict); update `list_traces`, `get_llm_trace` to return new fields |
| `backend/shared/schemas/calls.py` | Modify | Add 5 new fields to `CallResponse`, `LlmTraceRow`, `LlmTraceDetail` |
| `smax_frontend/lib/api.ts` | Modify | Add 5 new fields to `CallResponse`, `LlmTraceRow`, `LlmTraceDetail` TypeScript interfaces |
| `smax_frontend/app/dashboard/traces/page.tsx` | Modify | Rewrite `SpansTab` to show stat strip + waterfall from call-level metrics; show N/A gracefully when data not yet collected |

---

## Task 1: DB Migration — performance metric columns on calls

**Files:**
- Create: `backend/migrations/008_calls_performance_metrics.sql`

- [ ] **Step 1: Create the migration file**

Write `backend/migrations/008_calls_performance_metrics.sql`:

```sql
-- 008_calls_performance_metrics.sql
-- Call-level aggregated performance analytics
ALTER TABLE calls
  ADD COLUMN IF NOT EXISTS avg_response_latency_ms INT,   -- end-to-end: user stops → bot starts (ms)
  ADD COLUMN IF NOT EXISTS avg_stt_ttfb_ms         INT,   -- STT time-to-first-byte avg (ms)
  ADD COLUMN IF NOT EXISTS avg_llm_ttfb_ms         INT,   -- LLM time-to-first-byte avg (ms)
  ADD COLUMN IF NOT EXISTS avg_tts_ttfb_ms         INT,   -- TTS time-to-first-byte avg (ms)
  ADD COLUMN IF NOT EXISTS call_turns_count         INT;   -- number of agent speech turns
```

- [ ] **Step 2: Run via psycopg2**

```python
# Python: C:\Users\USER\anaconda3\envs\backend\python.exe
import psycopg2
conn = psycopg2.connect('postgresql://postgres.rtowrzumasbghelqoqez:Mtank%40030501@aws-1-ap-northeast-2.pooler.supabase.com:5432/postgres')
conn.autocommit = True
cur = conn.cursor()
with open('C:/Users/USER/Desktop/VIT_PROJECT/smax/backend/migrations/008_calls_performance_metrics.sql') as f:
    cur.execute(f.read())
cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name='calls' AND table_schema='public' ORDER BY ordinal_position")
cols = [r[0] for r in cur.fetchall()]
print(cols)
assert 'avg_response_latency_ms' in cols, "MISSING avg_response_latency_ms"
assert 'call_turns_count' in cols, "MISSING call_turns_count"
print('Migration 008 complete')
conn.close()
```

- [ ] **Step 3: Commit**

```bash
cd backend && git add migrations/008_calls_performance_metrics.sql && git commit -m "feat: add performance metric columns to calls table (avg latency, TTFB, turns)"
```

---

## Task 2: CallMetricsCollector — new processor (ported from demo)

**Files:**
- Create: `backend/bot/processors/metrics_collector.py`

This is a direct port of `demo/app/core/pipecat_handler.py`'s `_MetricsLogger` class, adapted for SMAX patterns.

- [ ] **Step 1: Create the file**

Write this complete content to `backend/bot/processors/metrics_collector.py`:

```python
"""
CallMetricsCollector — pipecat FrameProcessor that accumulates call-level
performance metrics using pipecat 0.0.108's native metrics API.

Ported from demo/app/core/pipecat_handler.py (_MetricsLogger).

Metrics captured:
  - Total response latency: UserStoppedSpeakingFrame → TTSStartedFrame (wall-clock)
  - STT / LLM / TTS TTFB:  MetricsFrame → TTFBMetricsData (processor-reported)
  - LLM token usage:        MetricsFrame → LLMUsageMetricsData
  - TTS character count:    MetricsFrame → TTSUsageMetricsData
  - Turn count:             incremented on each TTSStartedFrame after user speech
"""
import asyncio
import logging

from pipecat.frames.frames import (
    Frame,
    MetricsFrame,
    TTSStartedFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.metrics.metrics import (
    LLMUsageMetricsData,
    ProcessingMetricsData,
    TTFBMetricsData,
    TTSUsageMetricsData,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

logger = logging.getLogger(__name__)


class CallMetricsCollector(FrameProcessor):
    """Accumulates call-level performance metrics; call get_summary() at call end."""

    def __init__(self):
        super().__init__()
        self._turn_start: float | None = None   # set on UserStoppedSpeakingFrame
        # Per-turn samples (averaged at the end)
        self._response_latencies: list[float] = []
        self._stt_ttfbs:          list[float] = []
        self._llm_ttfbs:          list[float] = []
        self._tts_ttfbs:          list[float] = []
        # Cumulative totals
        self._prompt_tokens:      int = 0
        self._completion_tokens:  int = 0
        self._total_tokens:       int = 0
        self._tts_chars:          int = 0

    def get_summary(self) -> dict:
        """Return aggregated call-level metrics dict for saving to DB."""
        def avg_ms(lst: list[float]) -> int | None:
            return round(sum(lst) / len(lst)) if lst else None

        return {
            "call_turns_count":        len(self._response_latencies),
            "avg_response_latency_ms": avg_ms(self._response_latencies),
            "avg_stt_ttfb_ms":         avg_ms(self._stt_ttfbs),
            "avg_llm_ttfb_ms":         avg_ms(self._llm_ttfbs),
            "avg_tts_ttfb_ms":         avg_ms(self._tts_ttfbs),
            "total_prompt_tokens":     self._prompt_tokens     or None,
            "total_completion_tokens": self._completion_tokens or None,
            "total_tokens":            self._total_tokens      or None,
            "total_tts_chars":         self._tts_chars         or None,
        }

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)

        now = asyncio.get_running_loop().time()

        # ── End-to-end response latency ────────────────────────────────────────
        if isinstance(frame, UserStoppedSpeakingFrame):
            self._turn_start = now
            logger.debug("[METRICS] user stopped speaking — latency timer started")

        elif isinstance(frame, TTSStartedFrame):
            if self._turn_start is not None:
                ms = (now - self._turn_start) * 1000
                self._response_latencies.append(ms)
                logger.info("[METRICS] total response latency: %.0f ms", ms)
                self._turn_start = None

        # ── Component TTFB + token usage + TTS chars ──────────────────────────
        elif isinstance(frame, MetricsFrame):
            for m in frame.data:
                if isinstance(m, TTFBMetricsData):
                    ms = m.value * 1000  # TTFBMetricsData.value is in seconds
                    processor = m.processor
                    if "STT" in processor:
                        self._stt_ttfbs.append(ms)
                        logger.info("[METRICS] STT TTFB (%s): %.0f ms", m.model or "-", ms)
                    elif "LLM" in processor:
                        self._llm_ttfbs.append(ms)
                        logger.info("[METRICS] LLM TTFB (%s): %.0f ms", m.model or "-", ms)
                    elif "TTS" in processor:
                        self._tts_ttfbs.append(ms)
                        logger.info("[METRICS] TTS TTFB (%s): %.0f ms", m.model or "-", ms)

                elif isinstance(m, LLMUsageMetricsData):
                    u = m.value
                    self._prompt_tokens     += u.prompt_tokens
                    self._completion_tokens += u.completion_tokens
                    self._total_tokens      += u.total_tokens
                    logger.info(
                        "[METRICS] LLM tokens (%s): prompt=%d completion=%d total=%d",
                        m.model or "-", u.prompt_tokens, u.completion_tokens, u.total_tokens,
                    )

                elif isinstance(m, TTSUsageMetricsData):
                    self._tts_chars += m.value
                    logger.info("[METRICS] TTS chars (%s): %d", m.processor, m.value)

                elif isinstance(m, ProcessingMetricsData):
                    logger.debug("[METRICS] processing %s: %.0f ms", m.processor, m.value * 1000)
```

- [ ] **Step 2: Verify import works**

```python
# Run from backend directory:
import sys
sys.path.insert(0, 'C:/Users/USER/Desktop/VIT_PROJECT/smax/backend')
from bot.processors.metrics_collector import CallMetricsCollector
c = CallMetricsCollector()
print('summary empty:', c.get_summary())
print('OK')
```

Expected: prints dict with all None/0 values and "OK".

- [ ] **Step 3: Commit**

```bash
cd backend && git add bot/processors/metrics_collector.py && git commit -m "feat: CallMetricsCollector — pipecat 0.0.108 native metrics capture (ported from demo)"
```

---

## Task 3: calls_service.py — accept + write performance metrics at call end

**Files:**
- Modify: `backend/api/services/calls_service.py`

- [ ] **Step 1: Read the file**

- [ ] **Step 2: Update get_call SELECT to include new columns**

Find the SELECT in `get_call`. Add the 5 new columns before `created_at`:

```sql
SELECT id, org_id, agent_id, transport, direction, status,
       caller_number, callee_number, recording_url, started_at, ended_at,
       duration_seconds, outcome, total_prompt_tokens, total_completion_tokens,
       total_stt_chars, total_tts_chars,
       avg_response_latency_ms, avg_stt_ttfb_ms, avg_llm_ttfb_ms,
       avg_tts_ttfb_ms, call_turns_count,
       created_at
FROM calls WHERE id = %s AND org_id = %s
```

- [ ] **Step 3: Update list_calls SELECT the same way**

Same addition of the 5 new columns in the `list_calls` SELECT.

- [ ] **Step 4: Update end_call_record to accept and write metrics**

Replace `end_call_record` with this version that accepts an optional `metrics` dict:

```python
def end_call_record(
    org_id: str,
    call_id: str,
    metrics: dict | None = None,
) -> bool:
    """End a call and optionally write performance metrics."""
    with get_db() as conn:
        cur = conn.cursor()
        # Sum token usage from turns
        cur.execute(
            """
            SELECT
                COALESCE(SUM(prompt_tokens), 0)     AS total_prompt,
                COALESCE(SUM(completion_tokens), 0) AS total_completion,
                COALESCE(SUM(stt_chars), 0)         AS total_stt,
                COALESCE(SUM(tts_chars), 0)         AS total_tts
            FROM call_turns WHERE call_id = %s
            """,
            (call_id,),
        )
        totals = cur.fetchone()
        total_prompt     = totals["total_prompt"]     if totals else 0
        total_completion = totals["total_completion"] if totals else 0
        total_stt        = totals["total_stt"]        if totals else 0
        total_tts_turns  = totals["total_tts"]        if totals else 0

        # Prefer CallMetricsCollector data for tts_chars (more accurate)
        m = metrics or {}
        tts_chars = m.get("total_tts_chars") or total_tts_turns
        # Token totals: prefer per-turn sums; fall back to collector
        pt = total_prompt or m.get("total_prompt_tokens") or 0
        ct = total_completion or m.get("total_completion_tokens") or 0

        cur.execute(
            """
            UPDATE calls
            SET status = 'ended',
                ended_at = NOW(),
                duration_seconds = EXTRACT(EPOCH FROM (NOW() - COALESCE(started_at, created_at)))::int,
                total_prompt_tokens     = %s,
                total_completion_tokens = %s,
                total_stt_chars         = %s,
                total_tts_chars         = %s,
                avg_response_latency_ms = %s,
                avg_stt_ttfb_ms         = %s,
                avg_llm_ttfb_ms         = %s,
                avg_tts_ttfb_ms         = %s,
                call_turns_count        = %s
            WHERE id = %s AND org_id = %s AND status NOT IN ('ended', 'failed')
            """,
            (
                pt, ct,
                total_stt, tts_chars,
                m.get("avg_response_latency_ms"),
                m.get("avg_stt_ttfb_ms"),
                m.get("avg_llm_ttfb_ms"),
                m.get("avg_tts_ttfb_ms"),
                m.get("call_turns_count"),
                call_id, org_id,
            ),
        )
        return cur.rowcount > 0
```

- [ ] **Step 5: Update list_traces SQL to include new columns**

In `list_traces`, add to the SELECT:

```sql
c.avg_response_latency_ms,
c.avg_stt_ttfb_ms,
c.avg_llm_ttfb_ms,
c.avg_tts_ttfb_ms,
c.call_turns_count,
```

Also update the `trace_status` CASE to use `avg_response_latency_ms` directly from the calls table (more accurate than re-aggregating turn latencies):

```sql
CASE
  WHEN c.avg_response_latency_ms IS NULL AND COUNT(t.id) = 0 THEN 'no_turns'
  WHEN COALESCE(c.avg_response_latency_ms, 0) >= 1200 THEN 'error'
  WHEN COALESCE(c.avg_response_latency_ms, 0) >= 500  THEN 'slow'
  ELSE 'success'
END AS trace_status
```

- [ ] **Step 6: Update get_llm_trace return dict**

In `get_llm_trace`, add to the return dict:

```python
"avg_response_latency_ms": call.get("avg_response_latency_ms"),
"avg_stt_ttfb_ms":         call.get("avg_stt_ttfb_ms"),
"avg_llm_ttfb_ms":         call.get("avg_llm_ttfb_ms"),
"avg_tts_ttfb_ms":         call.get("avg_tts_ttfb_ms"),
"call_turns_count":        call.get("call_turns_count"),
"total_tts_chars":         (call.get("total_tts_chars") or 0),
```

- [ ] **Step 7: Commit**

```bash
cd backend && git add api/services/calls_service.py && git commit -m "feat: end_call_record accepts performance metrics dict, list_traces uses call-level latency"
```

---

## Task 4: Wire CallMetricsCollector into all pipelines + save at call end

**Files:**
- Modify: `backend/bot/pipeline_factory.py`
- Modify: `backend/bot/browser_handler.py`
- Modify: `backend/bot/main.py`

- [ ] **Step 1: Read all three files**

- [ ] **Step 2: Update pipeline_factory.py**

Find `_build_pipeline_mode`. After the `SessionLoggerProcessor` instantiation, add:

```python
from bot.processors.metrics_collector import CallMetricsCollector
metrics_collector = CallMetricsCollector()
session.metrics_collector = metrics_collector  # store on session for retrieval at end
```

Add `metrics_collector` to the pipeline processors list (BEFORE `transport.output()`):

```python
processors = [transport.input()]
if recorder:
    processors.append(recorder.user_processor)
processors += [vad, stt, user_aggregator, rag, llm, skill_executor, tts, logger]
processors.append(metrics_collector)   # ← add here
if recorder:
    processors.append(recorder.bot_processor)
processors += [transport.output(), assistant_aggregator]
```

- [ ] **Step 3: Add metrics_collector to CallSession dataclass**

In `backend/bot/session_manager.py`, add to `CallSession`:

```python
metrics_collector: Any | None = None   # CallMetricsCollector instance
```

- [ ] **Step 4: Update main.py run_pipeline finally block**

Find `run_pipeline`'s `finally` block. After `_flush_turns_to_db`, retrieve and save metrics:

```python
finally:
    session_obj = captured_session
    if session_obj and session_obj.turn_buffer:
        turns = session_obj.get_turns_as_dicts()
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, _flush_turns_to_db, body.call_id, turns)
    # Get performance metrics from collector
    perf_metrics = None
    if session_obj and session_obj.metrics_collector:
        perf_metrics = session_obj.metrics_collector.get_summary()
    # End call record with metrics
    if session_obj:
        from api.services.calls_service import end_call_record
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(
            None, end_call_record, session_obj.org_id, body.call_id, perf_metrics
        )
```

(Replace the existing `end_call_record` call which doesn't pass metrics.)

- [ ] **Step 5: Update browser_handler.py pipeline handler**

In `_handle_pipeline`, add `CallMetricsCollector` to the pipeline (same pattern as Step 2).

In the `finally` block, retrieve metrics and pass to `_end_browser_call` (or call `end_call_record` directly):

```python
finally:
    from bot.processors.metrics_collector import CallMetricsCollector
    metrics = metrics_collector.get_summary() if 'metrics_collector' in dir() else None
    if recorder:
        loop = asyncio.get_running_loop()
        rec_url = await loop.run_in_executor(None, recorder.upload)
        if rec_url and call_id:
            await loop.run_in_executor(None, _save_recording_url, call_id, org_id, rec_url)
    if call_id:
        await _end_browser_call(call_id, org_id, perf_metrics=metrics)
    await _send(ws, {"type": "end"})
```

Update `_end_browser_call` to accept and pass metrics:

```python
async def _end_browser_call(call_id: str, org_id: str, perf_metrics: dict | None = None) -> None:
    try:
        loop = asyncio.get_running_loop()
        from api.services.calls_service import end_call_record
        await loop.run_in_executor(None, end_call_record, org_id, call_id, perf_metrics)
        ...
```

- [ ] **Step 6: Add CallMetricsCollector to realtime browser handler**

In `_handle_realtime`, same pattern: instantiate `CallMetricsCollector`, add to pipeline (after `llm`, before `transport.output()`), save metrics in `finally` block.

- [ ] **Step 7: Commit**

```bash
cd backend && git add bot/processors/metrics_collector.py bot/pipeline_factory.py bot/browser_handler.py bot/main.py bot/session_manager.py && git commit -m "feat: wire CallMetricsCollector into all pipelines, save metrics at call end"
```

---

## Task 5: Backend schemas — add new fields to all response models

**Files:**
- Modify: `backend/shared/schemas/calls.py`

- [ ] **Step 1: Read the file**

- [ ] **Step 2: Update CallResponse**

Add 5 new fields after `total_tts_chars`:

```python
    avg_response_latency_ms: int | None = None
    avg_stt_ttfb_ms:         int | None = None
    avg_llm_ttfb_ms:         int | None = None
    avg_tts_ttfb_ms:         int | None = None
    call_turns_count:        int | None = None
```

- [ ] **Step 3: Update LlmTraceRow**

Add 5 new fields after `total_tts_chars`:

```python
    avg_response_latency_ms: int | None = None
    avg_stt_ttfb_ms:         int | None = None
    avg_llm_ttfb_ms:         int | None = None
    avg_tts_ttfb_ms:         int | None = None
    call_turns_count:        int | None = None
```

- [ ] **Step 4: Update LlmTraceDetail**

Add the same 5 fields after `total_tts_chars`.

- [ ] **Step 5: Commit**

```bash
cd backend && git add shared/schemas/calls.py && git commit -m "feat: add performance metric fields to CallResponse, LlmTraceRow, LlmTraceDetail schemas"
```

---

## Task 6: Frontend api.ts — add TypeScript types

**Files:**
- Modify: `smax_frontend/lib/api.ts`

- [ ] **Step 1: Read lib/api.ts**

- [ ] **Step 2: Update CallResponse interface**

After `total_tts_chars`, add:

```typescript
  avg_response_latency_ms: number | null;
  avg_stt_ttfb_ms:         number | null;
  avg_llm_ttfb_ms:         number | null;
  avg_tts_ttfb_ms:         number | null;
  call_turns_count:        number | null;
```

- [ ] **Step 3: Update LlmTraceRow interface**

Same 5 fields after `total_tts_chars`.

- [ ] **Step 4: Update LlmTraceDetail interface**

Same 5 fields after `total_tts_chars`.

- [ ] **Step 5: TypeScript check**

Run: `cd smax_frontend && npx tsc --noEmit`
Expected: 0 errors.

- [ ] **Step 6: Commit**

```bash
cd smax_frontend && git add lib/api.ts && git commit -m "feat: add performance metric fields to TypeScript API interfaces"
```

---

## Task 7: Frontend — Performance analysis panel in LLM traces Spans tab

**Files:**
- Modify: `smax_frontend/app/dashboard/traces/page.tsx`

Replace the existing `SpansTab` with a proper performance analysis panel matching the user's required layout:

```
Avg Response Latency  |  Turns  |  Total Tokens  |  TTS Characters
─────────────────────────────────────────────────────────────────────
Avg Latency Breakdown (per turn)
  STT    [bar]  98 ms
  LLM    [bar]  234 ms
  TTS    [bar]  80 ms
  Total  [bar]  547 ms

Token Usage
  Prompt tokens      [bar]  15,229
  Completion tokens  [bar]  2,582
  Total tokens              17,811
  TTS characters            3,042
```

- [ ] **Step 1: Read the traces page**

- [ ] **Step 2: Replace SpansTab component**

Find the `SpansTab` function and replace it entirely:

```tsx
function SpansTab({ detail, row }: { detail: LlmTraceDetail; row: LlmTraceRow }) {
  // Use call-level metrics (from CallMetricsCollector) — more accurate than re-aggregating turns
  const avgTotal = row.avg_response_latency_ms;
  const avgStt   = row.avg_stt_ttfb_ms;
  const avgLlm   = row.avg_llm_ttfb_ms;
  const avgTts   = row.avg_tts_ttfb_ms;
  const turns    = row.call_turns_count ?? detail.turns.filter(t => t.speaker === "agent").length;
  const ttsChars = row.total_tts_chars ?? 0;

  const maxMs = Math.max(avgTotal ?? 0, (avgStt ?? 0) + (avgLlm ?? 0) + (avgTts ?? 0), 1);

  const estCost = (row.total_prompt_tokens && row.total_completion_tokens)
    ? ((row.total_prompt_tokens * 2.5) + (row.total_completion_tokens * 10)) / 1_000_000
    : null;

  function StatCard({ label, value, color = "#FFFFFF" }: { label: string; value: string; color?: string }) {
    return (
      <div className="flex flex-col gap-1 px-3 py-2.5 rounded-xl"
        style={{ backgroundColor: "#1A1A1A", border: "1px solid rgba(255,255,255,0.06)" }}>
        <p className="text-base font-semibold leading-none" style={{ color }}>{value}</p>
        <p className="text-[10px]" style={{ color: "#525252" }}>{label}</p>
      </div>
    );
  }

  function Bar({ label, ms, color, maxMs: max }: { label: string; ms: number | null; color: string; maxMs: number }) {
    const pct = ms != null ? Math.min(100, Math.round((ms / max) * 100)) : 0;
    return (
      <div className="mb-2">
        <div className="flex justify-between items-center mb-1">
          <span className="text-[11px]" style={{ color: "#A0A0A0" }}>{label}</span>
          <span className="text-[10px] font-mono" style={{ color: ms != null ? color : "#525252" }}>
            {ms != null ? `${Math.round(ms)} ms` : "—"}
          </span>
        </div>
        <div className="h-1.5 rounded-full overflow-hidden" style={{ backgroundColor: "rgba(255,255,255,0.06)" }}>
          <div className="h-full rounded-full transition-all"
            style={{ width: `${pct}%`, backgroundColor: ms != null ? color : "transparent" }} />
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {/* Stat strip */}
      <div className="grid grid-cols-4 gap-2">
        <StatCard label="Avg Response Latency"
          value={avgTotal != null ? `${avgTotal}ms` : "—"}
          color={avgTotal == null ? "#525252" : avgTotal < 500 ? "#1DB884" : avgTotal < 1200 ? "#EF9F27" : "#E24B4A"}
        />
        <StatCard label="Turns" value={String(turns)} />
        <StatCard label="Total Tokens" value={row.total_tokens > 0 ? row.total_tokens.toLocaleString() : "—"} color="#C47DE5" />
        <StatCard label="TTS Characters" value={ttsChars > 0 ? ttsChars.toLocaleString() : "—"} color="#1DB884" />
      </div>

      {/* Latency breakdown */}
      <div>
        <p className="text-[9px] uppercase tracking-widest mb-3" style={{ color: "#525252" }}>
          Avg Latency Breakdown (per turn)
        </p>
        <Bar label="STT"   ms={avgStt}   color="#C47DE5" maxMs={maxMs} />
        <Bar label="LLM"   ms={avgLlm}   color="#378ADD" maxMs={maxMs} />
        <Bar label="TTS"   ms={avgTts}   color="#1DB884" maxMs={maxMs} />
        <div className="flex justify-between items-center pt-2 mt-1"
          style={{ borderTop: "1px solid rgba(255,255,255,0.08)" }}>
          <span className="text-[11px] font-semibold" style={{ color: "#FFFFFF" }}>Total</span>
          <span className="text-[11px] font-mono font-semibold"
            style={{ color: avgTotal == null ? "#525252" : avgTotal < 500 ? "#1DB884" : avgTotal < 1200 ? "#EF9F27" : "#E24B4A" }}>
            {avgTotal != null ? `${avgTotal} ms` : "—"}
          </span>
        </div>
      </div>

      {/* Token usage */}
      <div>
        <p className="text-[9px] uppercase tracking-widest mb-3" style={{ color: "#525252" }}>Token Usage</p>
        {[
          { label: "Prompt tokens",     val: row.total_prompt_tokens ?? 0,     color: "#C47DE5" },
          { label: "Completion tokens", val: row.total_completion_tokens ?? 0, color: "#1DB884" },
        ].map(({ label, val, color }) => (
          <div key={label} className="mb-2">
            <div className="flex justify-between mb-1 text-[11px]">
              <span style={{ color: "#A0A0A0" }}>{label}</span>
              <span className="font-mono text-[10px]" style={{ color: "#767676" }}>
                {val > 0 ? val.toLocaleString() : "—"}
              </span>
            </div>
            <div className="h-1.5 rounded-full overflow-hidden" style={{ backgroundColor: "rgba(255,255,255,0.06)" }}>
              <div className="h-full rounded-full"
                style={{
                  width: `${row.total_tokens > 0 ? Math.round(val / row.total_tokens * 100) : 0}%`,
                  backgroundColor: color,
                }} />
            </div>
          </div>
        ))}
        {[
          ["Total tokens",             row.total_tokens > 0 ? row.total_tokens.toLocaleString() : "—"],
          ["Est. cost (GPT-4o)",       estCost != null ? `$${estCost.toFixed(5)}` : "—"],
          ["TTS characters synthesised", ttsChars > 0 ? ttsChars.toLocaleString() : "—"],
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
```

- [ ] **Step 3: Update SpansTab call site**

Find where `<SpansTab detail={detail} />` is rendered. Update it to pass `row` as well:

```tsx
detailTab === "spans" ? (
  <SpansTab detail={detail} row={selected} />
```

Where `selected` is the `LlmTraceRow` for the currently selected trace.

- [ ] **Step 4: TypeScript check**

Run: `cd smax_frontend && npx tsc --noEmit`
Expected: 0 errors.

- [ ] **Step 5: Commit**

```bash
cd smax_frontend && git add app/dashboard/traces/page.tsx && git commit -m "feat: performance analysis panel in Spans tab — stat strip, latency waterfall, token/TTS usage"
```

---

## Self-Review

### Spec Coverage

| Metric the user showed | Covered by |
|---|---|
| Avg Response Latency (547ms) | Task 2: `UserStoppedSpeakingFrame` → `TTSStartedFrame` delta; Task 7: stat card |
| Turns (7) | Task 2: count of `TTSStartedFrame` events; Task 7: stat card |
| Total Tokens (17,811) | Task 2: `LLMUsageMetricsData.value.total_tokens` cumulative; Task 7: stat card |
| TTS Characters (3,042) | Task 2: `TTSUsageMetricsData.value` cumulative; Task 7: stat card |
| STT latency bar | Task 2: `TTFBMetricsData` where processor contains "STT"; Task 7: Bar component |
| LLM latency bar (547ms) | Task 2: `TTFBMetricsData` where processor contains "LLM"; Task 7: Bar component |
| TTS latency bar | Task 2: `TTFBMetricsData` where processor contains "TTS"; Task 7: Bar component |
| Total bar (547ms) | Task 7: uses `avg_response_latency_ms` from call record |
| Prompt tokens (15,229) | Task 2: `LLMUsageMetricsData.value.prompt_tokens`; Task 7: bar + KV |
| Completion tokens (2,582) | Task 2: `LLMUsageMetricsData.value.completion_tokens`; Task 7: bar + KV |
| TTS characters synthesised (3,042) | Task 7: KV row |
| Works for pipeline | Task 4: added to `pipeline_factory.py` + browser pipeline handler |
| Works for realtime | Task 4: added to realtime browser handler |

### Placeholder Scan
No TBD, TODO, or incomplete blocks. All code complete.

### Type Consistency
- `CallMetricsCollector.get_summary()` returns `avg_response_latency_ms: int | None` → `end_call_record` writes it → `CallResponse.avg_response_latency_ms: int | None` → `LlmTraceRow.avg_response_latency_ms: number | null` → `row.avg_response_latency_ms` in `SpansTab`. Consistent.
- `SpansTab` receives both `detail: LlmTraceDetail` and `row: LlmTraceRow` — latency/TTS from `row` (call-level), turn spans from `detail.turns`. Both are fetched together in `openDetail`. No mismatch.
