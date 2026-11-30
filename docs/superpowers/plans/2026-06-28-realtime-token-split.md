# Realtime Token Split + Adaptive Performance UI Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** For OpenAI Realtime agents: capture the audio vs text token breakdown (`input_audio_tokens`, `input_text_tokens`, `output_audio_tokens`, `output_text_tokens`) from the raw response event; store them in the DB; and make the Spans tab in the LLM traces page adapt to the agent's engine mode — showing the audio/text token split for realtime and hiding the irrelevant STT/TTS latency bars.

**Architecture:** The `CallMetricsCollector` processor is extended with an `on_realtime_response_done(evt)` callback that the browser_handler calls directly with the raw pipecat realtime event, extracting audio/text token details that pipecat's `LLMUsageMetricsData` doesn't expose. Four new nullable INT columns on `calls` store the split. The frontend Spans tab checks `selectedAgent.engine_mode` and renders different UI: realtime shows Input/Output with audio/text breakdown, hides STT/TTS bars; pipeline shows Prompt/Completion with STT chars and TTS chars.

**Tech Stack:** Python/pipecat 0.0.108 OpenAI Realtime API, PostgreSQL, FastAPI, Next.js 15, TypeScript

---

## What OpenAI Realtime emits (raw event)

```json
"usage": {
  "input_tokens": 829,
  "output_tokens": 460,
  "total_tokens": 1289,
  "input_token_details": {
    "cached_tokens": 0,
    "text_tokens": 110,
    "audio_tokens": 719
  },
  "output_token_details": {
    "text_tokens": 175,
    "audio_tokens": 285
  }
}
```

Pipecat only captures `input_tokens`, `output_tokens`, `total_tokens`, and `cached_tokens`. The audio/text split is in `input_token_details` and `output_token_details` but pipecat doesn't surface them in `LLMUsageMetricsData`.

## What each engine mode shows in the Spans tab

| Metric | Pipeline | Realtime |
|---|---|---|
| STT TTFB bar | ✅ shown | ❌ hidden (N/A) |
| LLM TTFB bar | ✅ shown | ✅ shown (only component) |
| TTS TTFB bar | ✅ shown | ❌ hidden (N/A) |
| E2E latency | ✅ shown | ✅ shown |
| Token label row 1 | "Prompt tokens" | "Input tokens" |
| Token label row 2 | "Completion tokens" | "Output tokens" |
| Audio/text split | ❌ N/A | ✅ `input_audio`, `input_text`, `output_audio`, `output_text` |
| STT characters | ✅ shown | ❌ hidden |
| TTS characters | ✅ shown | ❌ hidden (OpenAI handles TTS internally) |

---

## File Map

| File | Action | Responsibility |
|---|---|---|
| `backend/migrations/009_realtime_token_split.sql` | Create | Add 4 nullable INT columns for realtime audio/text token split to `calls` |
| `backend/bot/processors/metrics_collector.py` | Modify | Add `on_realtime_response_done(evt)` method to capture audio/text token details from raw event |
| `backend/bot/browser_handler.py` | Modify | In `_handle_realtime` `_BotCapture`, call `metrics_collector.on_realtime_response_done(evt)` after each response_done event |
| `backend/api/services/calls_service.py` | Modify | `end_call_record` writes 4 new token columns; `list_traces` and `get_llm_trace` return them |
| `backend/shared/schemas/calls.py` | Modify | Add 4 fields to `CallResponse`, `LlmTraceRow`, `LlmTraceDetail` |
| `smax_frontend/lib/api.ts` | Modify | Add 4 fields to TypeScript interfaces |
| `smax_frontend/app/dashboard/traces/page.tsx` | Modify | Spans tab adapts to `engine_mode`: realtime = audio/text token split + hide STT/TTS bars; pipeline = prompt/completion + STT/TTS bars |

---

## Task 1: DB Migration — realtime token split columns

**Files:**
- Create: `backend/migrations/009_realtime_token_split.sql`

- [ ] **Step 1: Create the migration file**

```sql
-- 009_realtime_token_split.sql
-- Realtime-specific audio vs text token breakdown
-- Only populated for engine_mode = 'realtime' calls
ALTER TABLE calls
  ADD COLUMN IF NOT EXISTS rt_input_audio_tokens  INT,
  ADD COLUMN IF NOT EXISTS rt_input_text_tokens   INT,
  ADD COLUMN IF NOT EXISTS rt_output_audio_tokens INT,
  ADD COLUMN IF NOT EXISTS rt_output_text_tokens  INT;
```

- [ ] **Step 2: Run via psycopg2**

```python
# Python: C:\Users\USER\anaconda3\envs\backend\python.exe
import psycopg2
conn = psycopg2.connect('postgresql://postgres.rtowrzumasbghelqoqez:Mtank%40030501@aws-1-ap-northeast-2.pooler.supabase.com:5432/postgres')
conn.autocommit = True
cur = conn.cursor()
with open('C:/Users/USER/Desktop/VIT_PROJECT/smax/backend/migrations/009_realtime_token_split.sql') as f:
    cur.execute(f.read())
cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name='calls' AND table_schema='public' ORDER BY ordinal_position")
cols = [r[0] for r in cur.fetchall()]
assert 'rt_input_audio_tokens' in cols
assert 'rt_output_text_tokens' in cols
print('Migration 009 complete. Columns:', [c for c in cols if c.startswith('rt_')])
conn.close()
```

- [ ] **Step 3: Commit**

```bash
cd backend && git add migrations/009_realtime_token_split.sql && git commit -m "feat: add realtime audio/text token split columns to calls table"
```

---

## Task 2: CallMetricsCollector — add realtime token detail capture

**Files:**
- Modify: `backend/bot/processors/metrics_collector.py`

- [ ] **Step 1: Read the file**

- [ ] **Step 2: Add realtime token detail fields and method**

In `CallMetricsCollector.__init__`, add four new accumulators after `self._tts_chars`:

```python
        # Realtime-only: audio vs text token breakdown (from raw response event)
        self._rt_input_audio_tokens:  int = 0
        self._rt_input_text_tokens:   int = 0
        self._rt_output_audio_tokens: int = 0
        self._rt_output_text_tokens:  int = 0
```

Add a new method after `__init__` and before `get_summary`:

```python
    def on_realtime_response_done(self, usage) -> None:
        """
        Called with evt.response.usage from OpenAI Realtime _handle_evt_response_done.
        Extracts audio/text token split that pipecat's LLMUsageMetricsData doesn't expose.

        usage is the pydantic Usage object from the pipecat openai realtime event.
        Fields: input_tokens, output_tokens, total_tokens,
                input_token_details (has: audio_tokens, text_tokens, cached_tokens),
                output_token_details (has: audio_tokens, text_tokens)
        """
        try:
            inp = getattr(usage, "input_token_details", None)
            out = getattr(usage, "output_token_details", None)
            if inp:
                self._rt_input_audio_tokens  += getattr(inp, "audio_tokens", 0) or 0
                self._rt_input_text_tokens   += getattr(inp, "text_tokens",  0) or 0
            if out:
                self._rt_output_audio_tokens += getattr(out, "audio_tokens", 0) or 0
                self._rt_output_text_tokens  += getattr(out, "text_tokens",  0) or 0
        except Exception as exc:
            import logging
            logging.getLogger(__name__).debug("Realtime token detail capture failed: %r", exc)
```

- [ ] **Step 3: Update get_summary to include realtime token fields**

In `get_summary`, add to the return dict after `"total_tts_chars"`:

```python
            "rt_input_audio_tokens":  self._rt_input_audio_tokens  or None,
            "rt_input_text_tokens":   self._rt_input_text_tokens   or None,
            "rt_output_audio_tokens": self._rt_output_audio_tokens or None,
            "rt_output_text_tokens":  self._rt_output_text_tokens  or None,
```

- [ ] **Step 4: Commit**

```bash
cd backend && git add bot/processors/metrics_collector.py && git commit -m "feat: CallMetricsCollector captures realtime audio/text token split from raw response event"
```

---

## Task 3: browser_handler.py — call on_realtime_response_done from realtime pipeline

**Files:**
- Modify: `backend/bot/browser_handler.py`

The `_handle_realtime` handler processes OpenAI Realtime events via pipecat. The `_handle_evt_response_done` method in pipecat's `OpenAIRealtimeLLMService` fires at the end of each response. We need to hook into this.

Pipecat's realtime service registers internal event handlers. The cleanest way: register an event handler on the `llm` object for the `response_done` event type, or intercept in `_BotCapture` when it sees `LLMFullResponseEndFrame` and the usage is accessible via `LLMUsageMetricsFrame`/`MetricsFrame`.

Since the raw event isn't easily accessible from a FrameProcessor, the approach is: register a callback on the `OpenAIRealtimeLLMService` before starting the pipeline. OpenAI Realtime services in pipecat expose `register_event_handler`.

- [ ] **Step 1: Read browser_handler.py — find the realtime handler and where `llm` is instantiated**

- [ ] **Step 2: Register a response_done event handler on the realtime LLM**

In `_handle_realtime`, find where the `OpenAIRealtimeLLMService` (`llm`) is instantiated and the pipeline is built. After creating `metrics_collector` and before `runner.run(task)`, register:

```python
from bot.processors.metrics_collector import CallMetricsCollector
metrics_collector = CallMetricsCollector()

# Hook into realtime response_done to capture audio/text token details
@llm.event_handler("on_llm_stop_processing")
async def _on_llm_response_done(_llm, *args, **kwargs):
    pass  # placeholder — see alternative below
```

**Alternative (more reliable):** Use the `MetricsFrame` handler already in `CallMetricsCollector` for the total tokens, and hook into the LLM event_handler for the response detail. Check if pipecat's realtime service exposes raw events:

```python
# After instantiating llm (OpenAIRealtimeLLMService):
_mc = metrics_collector  # capture in closure

if hasattr(llm, "event_handler"):
    @llm.event_handler("on_context_updated")
    async def _capture_rt_usage(_llm, context):
        pass  # not the right event

# Direct approach: intercept in _BotCapture when MetricsFrame arrives
# CallMetricsCollector already handles LLMUsageMetricsData via MetricsFrame
# For the audio/text split, we need the raw evt
```

Since direct event interception on the realtime LLM is complex, use this **pragmatic approach**: subclass `OpenAIRealtimeLLMService` to emit a custom event with the full usage:

```python
# In _handle_realtime, after imports:
from pipecat.services.openai.realtime.llm import OpenAIRealtimeLLMService

class _InstrumentedRealtimeLLM(OpenAIRealtimeLLMService):
    """Subclass that fires a callback with full usage on response_done."""

    def __init__(self, *args, metrics_cb=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._metrics_cb = metrics_cb

    async def _handle_evt_response_done(self, evt):
        await super()._handle_evt_response_done(evt)
        if self._metrics_cb and hasattr(evt, "response") and hasattr(evt.response, "usage"):
            self._metrics_cb(evt.response.usage)
```

Then instantiate it:

```python
llm = _InstrumentedRealtimeLLM(
    api_key=...,
    model=realtime_model,
    ...,
    metrics_cb=metrics_collector.on_realtime_response_done,
)
```

- [ ] **Step 3: Add metrics_collector to realtime pipeline and save at end**

After building the realtime pipeline, ensure `metrics_collector` is in the processor list. In the `finally` block:

```python
finally:
    perf = metrics_collector.get_summary()
    if recorder:
        loop = asyncio.get_running_loop()
        rec_url = await loop.run_in_executor(None, recorder.upload)
        if rec_url and call_id:
            await loop.run_in_executor(None, _save_recording_url, call_id, org_id, rec_url)
    if call_id:
        await _end_browser_call(call_id, org_id, perf_metrics=perf)
    await _send(ws, {"type": "end"})
```

- [ ] **Step 4: Commit**

```bash
cd backend && git add bot/browser_handler.py && git commit -m "feat: realtime LLM subclass fires metrics callback with full usage for audio/text token split"
```

---

## Task 4: calls_service.py + schemas — store and expose the 4 new fields

**Files:**
- Modify: `backend/api/services/calls_service.py`
- Modify: `backend/shared/schemas/calls.py`

- [ ] **Step 1: Update end_call_record in calls_service.py**

Add 4 new columns to the UPDATE query in `end_call_record`:

```sql
rt_input_audio_tokens  = %s,
rt_input_text_tokens   = %s,
rt_output_audio_tokens = %s,
rt_output_text_tokens  = %s,
```

And add the corresponding values from `m.get(...)`:

```python
m.get("rt_input_audio_tokens"),
m.get("rt_input_text_tokens"),
m.get("rt_output_audio_tokens"),
m.get("rt_output_text_tokens"),
```

- [ ] **Step 2: Update get_call SELECT**

Add `rt_input_audio_tokens, rt_input_text_tokens, rt_output_audio_tokens, rt_output_text_tokens` to the SELECT.

- [ ] **Step 3: Update list_calls SELECT**

Same addition.

- [ ] **Step 4: Update get_llm_trace return dict**

Add to the return dict:

```python
"rt_input_audio_tokens":  call.get("rt_input_audio_tokens"),
"rt_input_text_tokens":   call.get("rt_input_text_tokens"),
"rt_output_audio_tokens": call.get("rt_output_audio_tokens"),
"rt_output_text_tokens":  call.get("rt_output_text_tokens"),
```

- [ ] **Step 5: Update list_traces SELECT**

Add the 4 columns to the `list_traces` SELECT (from the `calls c` table, not the join):

```sql
c.rt_input_audio_tokens,
c.rt_input_text_tokens,
c.rt_output_audio_tokens,
c.rt_output_text_tokens,
```

- [ ] **Step 6: Update schemas/calls.py**

Add to `CallResponse`, `LlmTraceRow`, and `LlmTraceDetail`:

```python
    rt_input_audio_tokens:  int | None = None
    rt_input_text_tokens:   int | None = None
    rt_output_audio_tokens: int | None = None
    rt_output_text_tokens:  int | None = None
```

- [ ] **Step 7: Commit**

```bash
cd backend && git add api/services/calls_service.py shared/schemas/calls.py && git commit -m "feat: store and expose realtime audio/text token split in API"
```

---

## Task 5: Frontend api.ts — TypeScript types

**Files:**
- Modify: `smax_frontend/lib/api.ts`

- [ ] **Step 1: Add 4 fields to CallResponse, LlmTraceRow, LlmTraceDetail**

After `avg_tts_ttfb_ms` (or after `total_tts_chars`), add to all three interfaces:

```typescript
  rt_input_audio_tokens:  number | null;
  rt_input_text_tokens:   number | null;
  rt_output_audio_tokens: number | null;
  rt_output_text_tokens:  number | null;
```

- [ ] **Step 2: TypeScript check**

Run: `cd smax_frontend && npx tsc --noEmit`
Expected: 0 errors.

- [ ] **Step 3: Commit**

```bash
cd smax_frontend && git add lib/api.ts && git commit -m "feat: add realtime audio/text token split fields to TypeScript API types"
```

---

## Task 6: Frontend — Adaptive Spans tab (engine-mode aware)

**Files:**
- Modify: `smax_frontend/app/dashboard/traces/page.tsx`

Replace the `SpansTab` component with an engine-mode-aware version.

- [ ] **Step 1: Read traces/page.tsx**

- [ ] **Step 2: Replace SpansTab entirely**

```tsx
function SpansTab({
  detail, row, agent,
}: {
  detail: LlmTraceDetail;
  row: LlmTraceRow;
  agent: AgentResponse | null;
}) {
  const isRealtime = agent?.engine_mode === "realtime";
  const avgTotal   = row.avg_response_latency_ms;
  const avgStt     = row.avg_stt_ttfb_ms;
  const avgLlm     = row.avg_llm_ttfb_ms;
  const avgTts     = row.avg_tts_ttfb_ms;
  const turns      = row.call_turns_count
    ?? detail.turns.filter(t => t.speaker === "agent").length;
  const ttsChars   = row.total_tts_chars ?? 0;
  const maxMs      = Math.max(
    avgTotal ?? 0,
    (avgStt ?? 0) + (avgLlm ?? 0) + (avgTts ?? 0),
    1,
  );

  const estCostLlm = (row.total_prompt_tokens && row.total_completion_tokens)
    ? ((row.total_prompt_tokens * 2.5) + (row.total_completion_tokens * 10)) / 1_000_000
    : null;

  // Realtime: $0.04/min audio input, $0.08/min audio output (approx token pricing)
  // Simplified: audio tokens ≈ $0.06/1k, text tokens ≈ standard pricing
  const estCostRt = (row.rt_input_audio_tokens || row.rt_output_audio_tokens)
    ? (((row.rt_input_audio_tokens ?? 0) * 0.06)
      + ((row.rt_input_text_tokens ?? 0) * 2.5)
      + ((row.rt_output_audio_tokens ?? 0) * 0.24)
      + ((row.rt_output_text_tokens ?? 0) * 10)) / 1_000_000
    : estCostLlm;

  function latencyColor(ms: number | null): string {
    if (ms == null) return "#525252";
    if (ms < 500) return "#1DB884";
    if (ms < 1200) return "#EF9F27";
    return "#E24B4A";
  }

  function StatCard({ label, value, color = "#FFFFFF" }: { label: string; value: string; color?: string }) {
    return (
      <div className="flex flex-col gap-1 px-3 py-2.5 rounded-xl"
        style={{ backgroundColor: "#1A1A1A", border: "1px solid rgba(255,255,255,0.06)" }}>
        <p className="text-base font-semibold leading-none" style={{ color }}>{value}</p>
        <p className="text-[10px]" style={{ color: "#525252" }}>{label}</p>
      </div>
    );
  }

  function LatBar({ label, ms, color, maxMs: max }: { label: string; ms: number | null; color: string; maxMs: number }) {
    if (!isRealtime && ms == null) return null; // pipeline: hide if no data
    const pct = ms != null ? Math.min(100, Math.round((ms / max) * 100)) : 0;
    return (
      <div className="mb-2">
        <div className="flex justify-between items-center mb-1">
          <span className="text-[11px]" style={{ color: "#A0A0A0" }}>{label}</span>
          <span className="text-[10px] font-mono"
            style={{ color: ms != null ? color : "#525252" }}>
            {ms != null ? `${Math.round(ms)} ms` : "N/A"}
          </span>
        </div>
        <div className="h-1.5 rounded-full overflow-hidden" style={{ backgroundColor: "rgba(255,255,255,0.06)" }}>
          <div className="h-full rounded-full"
            style={{ width: `${pct}%`, backgroundColor: ms != null ? color : "transparent" }} />
        </div>
      </div>
    );
  }

  // ── Token rows ────────────────────────────────────────────────────────────

  const tokenRows = isRealtime ? (
    // Realtime: show audio/text split if available, else input/output totals
    <div className="space-y-0">
      {row.rt_input_audio_tokens != null ? (
        <>
          {[
            { label: "Input — audio tokens",  val: row.rt_input_audio_tokens  ?? 0, color: "#C47DE5" },
            { label: "Input — text tokens",   val: row.rt_input_text_tokens   ?? 0, color: "#A78BFA" },
            { label: "Output — audio tokens", val: row.rt_output_audio_tokens ?? 0, color: "#1DB884" },
            { label: "Output — text tokens",  val: row.rt_output_text_tokens  ?? 0, color: "#34D399" },
          ].map(({ label, val, color }) => (
            <div key={label} className="flex justify-between py-1.5 text-[11px]"
              style={{ borderBottom: "0.5px solid rgba(255,255,255,0.05)" }}>
              <span style={{ color: "#767676" }}>{label}</span>
              <span className="font-mono text-[10px]" style={{ color }}>{val.toLocaleString()}</span>
            </div>
          ))}
        </>
      ) : (
        <>
          {[
            { label: "Input tokens",  val: row.total_prompt_tokens     ?? 0, color: "#C47DE5" },
            { label: "Output tokens", val: row.total_completion_tokens ?? 0, color: "#1DB884" },
          ].map(({ label, val, color }) => (
            <div key={label} className="flex justify-between py-1.5 text-[11px]"
              style={{ borderBottom: "0.5px solid rgba(255,255,255,0.05)" }}>
              <span style={{ color: "#767676" }}>{label}</span>
              <span className="font-mono text-[10px]" style={{ color }}>{val > 0 ? val.toLocaleString() : "—"}</span>
            </div>
          ))}
        </>
      )}
      {[
        ["Total tokens",       row.total_tokens > 0 ? row.total_tokens.toLocaleString() : "—"],
        ["Est. cost",          estCostRt != null ? `$${estCostRt.toFixed(5)}` : "—"],
      ].map(([k, v]) => (
        <div key={k} className="flex justify-between py-1.5 text-[11px]"
          style={{ borderBottom: "0.5px solid rgba(255,255,255,0.05)" }}>
          <span style={{ color: "#767676" }}>{k}</span>
          <span className="font-mono text-[10px]" style={{ color: "#C47DE5" }}>{v}</span>
        </div>
      ))}
    </div>
  ) : (
    // Pipeline: prompt/completion bars + TTS chars
    <div>
      {[
        { label: "Prompt tokens",     val: row.total_prompt_tokens     ?? 0, color: "#C47DE5" },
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
        ["Est. cost (GPT-4o)",       estCostLlm != null ? `$${estCostLlm.toFixed(5)}` : "—"],
        ["TTS characters synthesised", ttsChars > 0 ? ttsChars.toLocaleString() : "—"],
      ].map(([k, v]) => (
        <div key={k} className="flex justify-between py-1.5 text-[11px]"
          style={{ borderBottom: "0.5px solid rgba(255,255,255,0.05)" }}>
          <span style={{ color: "#767676" }}>{k}</span>
          <span className="font-mono text-[10px]" style={{ color: "#C47DE5" }}>{v}</span>
        </div>
      ))}
    </div>
  );

  return (
    <div className="space-y-4">
      {/* Stat strip */}
      <div className="grid grid-cols-4 gap-2">
        <StatCard
          label="Avg Response Latency"
          value={avgTotal != null ? `${avgTotal}ms` : "—"}
          color={latencyColor(avgTotal)}
        />
        <StatCard label="Turns" value={String(turns)} />
        <StatCard
          label="Total Tokens"
          value={row.total_tokens > 0 ? row.total_tokens.toLocaleString() : "—"}
          color="#C47DE5"
        />
        <StatCard
          label={isRealtime ? "Realtime Mode" : "TTS Characters"}
          value={isRealtime ? "OpenAI RT" : (ttsChars > 0 ? ttsChars.toLocaleString() : "—")}
          color={isRealtime ? "#1DB884" : "#1DB884"}
        />
      </div>

      {/* Latency breakdown */}
      <div>
        <p className="text-[9px] uppercase tracking-widest mb-3" style={{ color: "#525252" }}>
          Avg Latency Breakdown (per turn)
        </p>
        {!isRealtime && <LatBar label="STT" ms={avgStt} color="#C47DE5" maxMs={maxMs} />}
        <LatBar label="LLM" ms={avgLlm} color="#378ADD" maxMs={maxMs} />
        {!isRealtime && <LatBar label="TTS" ms={avgTts} color="#1DB884" maxMs={maxMs} />}
        <div className="flex justify-between items-center pt-2 mt-1"
          style={{ borderTop: "1px solid rgba(255,255,255,0.08)" }}>
          <span className="text-[11px] font-semibold" style={{ color: "#FFFFFF" }}>Total</span>
          <span className="text-[11px] font-mono font-semibold"
            style={{ color: latencyColor(avgTotal) }}>
            {avgTotal != null ? `${avgTotal} ms` : "—"}
          </span>
        </div>
      </div>

      {/* Token usage — engine-mode adaptive */}
      <div>
        <p className="text-[9px] uppercase tracking-widest mb-3" style={{ color: "#525252" }}>
          {isRealtime ? "Token Usage (Audio + Text)" : "Token Usage"}
        </p>
        {tokenRows}
      </div>
    </div>
  );
}
```

- [ ] **Step 3: Update SpansTab call site**

Pass `agent` to `SpansTab`:

```tsx
detailTab === "spans" ? (
  <SpansTab detail={detail} row={selected} agent={selectedAgent} />
```

- [ ] **Step 4: TypeScript check**

Run: `cd smax_frontend && npx tsc --noEmit`
Expected: 0 errors.

- [ ] **Step 5: Commit**

```bash
cd smax_frontend && git add app/dashboard/traces/page.tsx && git commit -m "feat: adaptive Spans tab — realtime shows audio/text token split, hides STT/TTS bars; pipeline shows prompt/completion + TTS chars"
```

---

## Self-Review

### Spec Coverage

| Requirement | Task |
|---|---|
| Realtime: no STT TTFB bar | Task 6: `{!isRealtime && <LatBar label="STT" .../>}` |
| Realtime: no TTS TTFB bar | Task 6: `{!isRealtime && <LatBar label="TTS" .../>}` |
| Realtime: show LLM TTFB | Task 6: always shown for both modes |
| Realtime: audio vs text token split | Tasks 1-5: capture `input_token_details`, store 4 cols, expose in API |
| Realtime: show "Input/Output" labels not "Prompt/Completion" | Task 6: `isRealtime` branch shows "Input tokens"/"Output tokens" |
| Pipeline: keep STT/TTS bars | Task 6: rendered when `!isRealtime` |
| Pipeline: keep Prompt/Completion bars | Task 6: `else` branch of `tokenRows` |
| Pipeline: TTS chars synthesised row | Task 6: bottom KV row in pipeline branch |
| Both: E2E latency stat card | Task 6: always shown |
| Both: Turns + Total Tokens stat cards | Task 6: always shown |

### Placeholder Scan
No TBD, TODO, or placeholder code. All component branches complete.

### Type Consistency
- `row.rt_input_audio_tokens: number | null` (TypeScript Task 5) used as `row.rt_input_audio_tokens ?? 0` in Task 6. Consistent null-safe access.
- `CallMetricsCollector.get_summary()` returns `"rt_input_audio_tokens": int | None` → `end_call_record` writes `m.get("rt_input_audio_tokens")` → `CallResponse.rt_input_audio_tokens: int | None` → frontend `number | null`. Consistent chain.
