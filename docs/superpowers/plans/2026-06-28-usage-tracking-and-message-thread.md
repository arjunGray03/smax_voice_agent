# Full Usage Tracking + Message Thread Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix token/usage tracking for all providers (STT chars, LLM tokens, TTS chars) for both pipeline and realtime agents, and fix the message thread display in the LLM traces page by using stored turns instead of a deprecated pipecat frame.

**Architecture:** Four-layer change. DB gets `stt_chars` and `tts_chars` columns. The bot session logger is rewritten to use pipecat 0.0.108's actual metrics API (`MetricsFrame` → `LLMUsageMetricsData`/`TTSUsageMetricsData`) instead of the non-existent `LLMUsageMetricsFrame`. The message thread is built from stored turns (system turn at index 0 + user/agent turns) — no JSONB needed. The frontend Spans tab gains STT/TTS usage bars and the Messages tab renders turns as chat bubbles.

**Tech Stack:** PostgreSQL (Supabase), Python/FastAPI/pipecat 0.0.108, Next.js 15, TypeScript

---

## Root Cause Summary (what this fixes)

| Bug | Cause | Fix |
|---|---|---|
| LLM tokens always null | `LLMUsageMetricsFrame` doesn't exist in pipecat 0.0.108 — import fails silently → condition never true | Use `MetricsFrame` + `LLMUsageMetricsData` (the real 0.0.108 API) |
| TTS character count missing | `TTSUsageMetricsData` never captured | Handle in `MetricsFrame` dispatcher |
| STT character count missing | Never tracked at all | Capture `len(frame.text)` on `TranscriptionFrame` |
| Message thread always empty | `LLMMessagesFrame` deprecated since 0.0.79, never emitted by pipecat | Build thread from stored turns (system turn + user/agent turns) |
| Realtime no LLM usage | `_save_turn` didn't receive usage data | Fixed in MetricsFrame capture (realtime also emits MetricsFrame) |

---

## File Map

| File | Action | What changes |
|---|---|---|
| `backend/migrations/007_call_turns_usage.sql` | Create | Add `stt_chars INT`, `tts_chars INT` to `call_turns`; add `total_stt_chars INT`, `total_tts_chars INT` to `calls` |
| `backend/bot/session_manager.py` | Modify | Add `stt_chars`, `tts_chars` to `Turn` dataclass and `get_turns_as_dicts` |
| `backend/bot/processors/session_logger.py` | Rewrite | Replace broken `LLMUsageMetricsFrame` import with `MetricsFrame` + `LLMUsageMetricsData`/`TTSUsageMetricsData`; capture `stt_chars` on TranscriptionFrame; store system prompt as turn index 0 |
| `backend/bot/main.py` | Modify | Update `_flush_turns_to_db` to include `stt_chars`, `tts_chars`; update `end_call_record` to aggregate them |
| `backend/bot/browser_handler.py` | Modify | Update `_save_turn` signature to include `stt_chars`, `tts_chars`; update realtime `_UserCapture` to pass `stt_chars` from transcript length |
| `backend/api/services/calls_service.py` | Modify | Update `get_call_turns` SELECT; update `list_traces` and `get_llm_trace` to aggregate/return new fields; update `end_call_record` aggregation |
| `backend/shared/schemas/calls.py` | Modify | Add `stt_chars`, `tts_chars` to `CallTurnResponse`; add `total_stt_chars`, `total_tts_chars` to `LlmTraceRow` and `LlmTraceDetail` |
| `smax_frontend/lib/api.ts` | Modify | Add `stt_chars`, `tts_chars` to `CallTurnResponse`; add `total_stt_chars`, `total_tts_chars` to `LlmTraceRow`/`LlmTraceDetail` |
| `smax_frontend/app/dashboard/traces/page.tsx` | Modify | Fix Messages tab to render turns as chat bubbles (no `llm_messages` JSONB); add STT/TTS usage to Spans tab |

---

## Task 1: DB Migration — stt_chars + tts_chars

**Files:**
- Create: `backend/migrations/007_call_turns_usage.sql`

- [ ] **Step 1: Create migration file**

Write `backend/migrations/007_call_turns_usage.sql`:

```sql
-- 007_call_turns_usage.sql
-- Per-turn STT and TTS character usage
ALTER TABLE call_turns
  ADD COLUMN IF NOT EXISTS stt_chars INT,
  ADD COLUMN IF NOT EXISTS tts_chars INT;

-- Per-call aggregated STT and TTS character totals
ALTER TABLE calls
  ADD COLUMN IF NOT EXISTS total_stt_chars INT DEFAULT 0,
  ADD COLUMN IF NOT EXISTS total_tts_chars INT DEFAULT 0;
```

- [ ] **Step 2: Run migration via psycopg2**

```python
# Python: C:\Users\USER\anaconda3\envs\backend\python.exe
import psycopg2
conn = psycopg2.connect('postgresql://postgres.rtowrzumasbghelqoqez:Mtank%40030501@aws-1-ap-northeast-2.pooler.supabase.com:5432/postgres')
conn.autocommit = True
cur = conn.cursor()
with open('C:/Users/USER/Desktop/VIT_PROJECT/smax/backend/migrations/007_call_turns_usage.sql') as f:
    cur.execute(f.read())
cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name='call_turns' AND table_schema='public' ORDER BY ordinal_position")
print([r[0] for r in cur.fetchall()])
cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name='calls' AND table_schema='public' ORDER BY ordinal_position")
print([r[0] for r in cur.fetchall()])
conn.close()
print('Done')
```

Expected: output includes `stt_chars`, `tts_chars` in call_turns; `total_stt_chars`, `total_tts_chars` in calls.

- [ ] **Step 3: Commit**

```bash
cd backend && git add migrations/007_call_turns_usage.sql && git commit -m "feat: add stt_chars/tts_chars to call_turns, total_stt_chars/tts_chars to calls"
```

---

## Task 2: session_manager.py — Add usage fields to Turn

**Files:**
- Modify: `backend/bot/session_manager.py`

- [ ] **Step 1: Read the file**

- [ ] **Step 2: Add stt_chars and tts_chars to Turn dataclass**

Find the `Turn` dataclass. Add two fields after `completion_tokens`:

```python
@dataclass
class Turn:
    speaker: str  # "user" | "agent" | "system"
    text: str
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    stt_latency_ms: int | None = None
    llm_latency_ms: int | None = None
    tts_latency_ms: int | None = None
    tokens_used: int | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    llm_model: str | None = None
    llm_messages: list[dict] | None = None
    stt_chars: int | None = None   # characters recognized by STT
    tts_chars: int | None = None   # characters synthesized by TTS
```

- [ ] **Step 3: Update get_turns_as_dicts**

Add `"stt_chars"` and `"tts_chars"` to the dict returned by `get_turns_as_dicts`:

```python
def get_turns_as_dicts(self) -> list[dict]:
    return [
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
            "stt_chars": t.stt_chars,
            "tts_chars": t.tts_chars,
            "timestamp": t.timestamp.isoformat(),
        }
        for i, t in enumerate(self.turn_buffer)
    ]
```

- [ ] **Step 4: Commit**

```bash
cd backend && git add bot/session_manager.py && git commit -m "feat: add stt_chars and tts_chars to Turn dataclass"
```

---

## Task 3: session_logger.py — Full rewrite with correct pipecat 0.0.108 API

**Files:**
- Modify: `backend/bot/processors/session_logger.py`

This is the core fix. `LLMUsageMetricsFrame` does not exist in pipecat 0.0.108. The correct API is `MetricsFrame` (from `pipecat.frames.frames`) containing `LLMUsageMetricsData` or `TTSUsageMetricsData` objects (from `pipecat.metrics.metrics`).

`LLMMessagesFrame` exists but is deprecated and never emitted during normal pipeline operation. Remove it entirely.

The system prompt is captured as a special "system" turn at the start of the session.

- [ ] **Step 1: Read the current file**

- [ ] **Step 2: Replace the entire file**

Write this complete new version to `backend/bot/processors/session_logger.py`:

```python
import asyncio
import json
import time

from pipecat.frames.frames import (
    Frame,
    MetricsFrame,
    TranscriptionFrame,
    TextFrame,
    LLMFullResponseStartFrame,
    LLMFullResponseEndFrame,
    TTSStoppedFrame,
    UserStartedSpeakingFrame,
)
from pipecat.metrics.metrics import LLMUsageMetricsData, TTSUsageMetricsData
from pipecat.processors.frame_processor import FrameProcessor, FrameDirection
from bot.session_manager import CallSession, Turn
from shared.redis_client import get_redis


class SessionLoggerProcessor(FrameProcessor):
    """
    Captures per-turn STT/LLM/TTS latency + usage metrics, buffers turns in
    the session, and publishes transcript events to Redis for WebSocket streaming.

    Pipecat 0.0.108 usage API:
      MetricsFrame.data contains a list of MetricsData subclasses:
        - LLMUsageMetricsData  → .value (LLMTokenUsage: prompt_tokens, completion_tokens, total_tokens)
        - TTSUsageMetricsData  → .value (int: character count)
        - TTFBMetricsData      → .value (float: seconds)
      LLMUsageMetricsFrame does NOT exist in 0.0.108 — MetricsFrame is the correct frame.
    """

    def __init__(
        self,
        session: CallSession,
        llm_model: str | None = None,
        system_prompt: str | None = None,
    ):
        super().__init__()
        self._session = session
        self._llm_model = llm_model
        self._system_prompt = system_prompt

        # Latency stamps
        self._stt_start: float | None = None
        self._llm_start: float | None = None
        self._tts_start: float | None = None

        # LLM accumulation state
        self._current_agent_text: str = ""
        self._llm_started = False

        # Pending metrics (set by MetricsFrame, consumed by TTSStoppedFrame)
        self._pending_prompt_tokens: int | None = None
        self._pending_completion_tokens: int | None = None
        self._pending_tts_chars: int | None = None

        # Record system prompt as turn 0 at startup
        if system_prompt:
            system_turn = Turn(
                speaker="system",
                text=system_prompt,
            )
            self._session.turn_buffer.append(system_turn)

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)

        # ── User speech start → begin STT latency timer ──────────────────────
        if isinstance(frame, UserStartedSpeakingFrame) and direction == FrameDirection.DOWNSTREAM:
            self._stt_start = time.time()

        # ── STT transcription complete → emit user turn ───────────────────────
        elif isinstance(frame, TranscriptionFrame) and direction == FrameDirection.DOWNSTREAM:
            stt_latency = int((time.time() - self._stt_start) * 1000) if self._stt_start else None
            self._stt_start = None
            turn = Turn(
                speaker="user",
                text=frame.text,
                stt_latency_ms=stt_latency,
                stt_chars=len(frame.text) if frame.text else None,
            )
            self._session.turn_buffer.append(turn)
            await self._publish_turn(turn)

        # ── LLM starts generating ─────────────────────────────────────────────
        elif isinstance(frame, LLMFullResponseStartFrame):
            self._llm_start = time.time()
            self._llm_started = True
            self._current_agent_text = ""

        # ── Accumulate LLM text tokens ────────────────────────────────────────
        elif isinstance(frame, TextFrame) and self._llm_started:
            self._current_agent_text += frame.text

        # ── LLM done → TTS begins ─────────────────────────────────────────────
        elif isinstance(frame, LLMFullResponseEndFrame):
            self._llm_started = False
            self._tts_start = time.time()

        # ── MetricsFrame: capture LLM token usage AND TTS character usage ─────
        elif isinstance(frame, MetricsFrame):
            for metric in frame.data:
                if isinstance(metric, LLMUsageMetricsData):
                    usage = metric.value
                    self._pending_prompt_tokens = usage.prompt_tokens
                    self._pending_completion_tokens = usage.completion_tokens
                elif isinstance(metric, TTSUsageMetricsData):
                    self._pending_tts_chars = metric.value  # character count

        # ── TTS playback complete → emit agent turn with all metrics ──────────
        elif isinstance(frame, TTSStoppedFrame):
            tts_latency = int((time.time() - self._tts_start) * 1000) if self._tts_start else None
            llm_latency = int((time.time() - self._llm_start) * 1000) if self._llm_start else None

            if self._current_agent_text:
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
                    tts_chars=self._pending_tts_chars,
                )
                self._session.turn_buffer.append(turn)
                await self._publish_turn(turn)

            # Always reset per-turn state
            self._pending_prompt_tokens = None
            self._pending_completion_tokens = None
            self._pending_tts_chars = None
            self._current_agent_text = ""
            self._llm_started = False
            self._llm_start = None
            self._tts_start = None

        await self.push_frame(frame, direction)

    async def _publish_turn(self, turn: Turn) -> None:
        try:
            redis = get_redis()
            channel = f"call:{self._session.call_id}:turns"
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
                "stt_chars": turn.stt_chars,
                "tts_chars": turn.tts_chars,
                "timestamp": turn.timestamp.isoformat(),
            }
            loop = asyncio.get_running_loop()
            await loop.run_in_executor(
                None, lambda: redis.publish(channel, json.dumps(payload))
            )
        except Exception:
            pass
```

- [ ] **Step 3: Update pipeline_factory.py to pass system_prompt**

Read `backend/bot/pipeline_factory.py`. Find the `SessionLoggerProcessor(session=session, llm_model=...)` instantiation. Add `system_prompt`:

```python
logger = SessionLoggerProcessor(
    session=session,
    llm_model=agent_config.get("llm_model"),
    system_prompt=agent_config.get("system_prompt"),
)
```

- [ ] **Step 4: Commit**

```bash
cd backend && git add bot/processors/session_logger.py bot/pipeline_factory.py && git commit -m "fix: use MetricsFrame+LLMUsageMetricsData (real pipecat 0.0.108 API), capture TTS chars and STT chars, add system prompt as turn 0"
```

---

## Task 4: bot/main.py + browser_handler.py — Write new fields to DB

**Files:**
- Modify: `backend/bot/main.py` (update `_flush_turns_to_db`)
- Modify: `backend/bot/browser_handler.py` (update `_save_turn`)

- [ ] **Step 1: Read both files**

- [ ] **Step 2: Update `_flush_turns_to_db` in bot/main.py**

Find `_flush_turns_to_db`. The INSERT currently includes `llm_model, llm_messages, timestamp`. Add `stt_chars, tts_chars`:

```python
cur.executemany(
    """
    INSERT INTO call_turns
      (call_id, turn_index, speaker, text,
       stt_latency_ms, llm_latency_ms, tts_latency_ms,
       tokens_used, prompt_tokens, completion_tokens,
       llm_model, llm_messages, stt_chars, tts_chars, timestamp)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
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
            t.get("stt_chars"), t.get("tts_chars"),
            t["timestamp"],
        )
        for t in turns
    ],
)
```

- [ ] **Step 3: Update `_save_turn` in browser_handler.py**

`_save_turn` was already updated in a previous fix to accept additional parameters. Ensure it includes `stt_chars` and `tts_chars`. Replace the current INSERT:

```python
def _save_turn(
    call_id: str,
    turn_index: int,
    speaker: str,
    text: str,
    llm_model: str | None = None,
    llm_latency_ms: int | None = None,
    stt_latency_ms: int | None = None,
    tts_latency_ms: int | None = None,
    tokens_used: int | None = None,
    prompt_tokens: int | None = None,
    completion_tokens: int | None = None,
    stt_chars: int | None = None,
    tts_chars: int | None = None,
) -> None:
    """Write a transcript turn to the call_turns table (sync, for thread executor)."""
    try:
        from shared.database import get_db
        with get_db() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                INSERT INTO call_turns
                  (call_id, turn_index, speaker, text,
                   llm_model, llm_latency_ms, stt_latency_ms, tts_latency_ms,
                   tokens_used, prompt_tokens, completion_tokens,
                   stt_chars, tts_chars)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (call_id, turn_index) DO NOTHING
                """,
                (call_id, turn_index, speaker, text,
                 llm_model, llm_latency_ms, stt_latency_ms, tts_latency_ms,
                 tokens_used, prompt_tokens, completion_tokens,
                 stt_chars, tts_chars),
            )
    except Exception as exc:
        import logging as _log
        _log.getLogger(__name__).warning("Failed to save call turn: %r", exc)
```

- [ ] **Step 4: Update realtime `_UserCapture` to pass stt_chars**

In `browser_handler.py`, find the realtime handler's `_UserCapture` class. In the part that calls `_save_turn` for user turns, pass `stt_chars`:

```python
if call_id:
    idx = _turn_index[0]; _turn_index[0] += 1
    stt_chars = len(frame.text.strip()) if frame.text else None
    await asyncio.get_running_loop().run_in_executor(
        None, _save_turn, call_id, idx, "user", frame.text.strip(),
        None, None, None, None, None, None, None,  # llm/latency fields
        stt_chars, None,  # stt_chars, tts_chars
    )
```

Also update the pipeline handler's `_UserCapture` similarly.

- [ ] **Step 5: Commit**

```bash
cd backend && git add bot/main.py bot/browser_handler.py && git commit -m "feat: write stt_chars and tts_chars to call_turns for all turn types"
```

---

## Task 5: calls_service.py — Aggregate + return new fields

**Files:**
- Modify: `backend/api/services/calls_service.py`

- [ ] **Step 1: Read the file**

- [ ] **Step 2: Update get_call_turns SELECT**

Find the SELECT in `get_call_turns`. Add `stt_chars, tts_chars` after `llm_messages`:

```sql
SELECT id, call_id, turn_index, speaker, text,
       stt_latency_ms, llm_latency_ms, tts_latency_ms,
       tokens_used, prompt_tokens, completion_tokens,
       llm_model, llm_messages, stt_chars, tts_chars, timestamp
FROM call_turns WHERE call_id = %s ORDER BY turn_index
```

- [ ] **Step 3: Update end_call_record to aggregate STT/TTS chars**

Find `end_call_record`. In the aggregation query that sums `prompt_tokens` and `completion_tokens`, also sum `stt_chars` and `tts_chars`. Update the query:

```python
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
total_tts        = totals["total_tts"]        if totals else 0
```

Then update the UPDATE query to also set `total_stt_chars` and `total_tts_chars`:

```python
cur.execute(
    """
    UPDATE calls
    SET status = 'ended',
        ended_at = NOW(),
        duration_seconds = EXTRACT(EPOCH FROM (NOW() - COALESCE(started_at, created_at)))::int,
        total_prompt_tokens = %s,
        total_completion_tokens = %s,
        total_stt_chars = %s,
        total_tts_chars = %s
    WHERE id = %s AND org_id = %s AND status NOT IN ('ended', 'failed')
    """,
    (total_prompt, total_completion, total_stt, total_tts, call_id, org_id),
)
```

- [ ] **Step 4: Update list_traces to aggregate STT/TTS chars**

Find `list_traces`. In the SELECT aggregation, add:

```sql
COALESCE(SUM(t.stt_chars), 0)   AS total_stt_chars,
COALESCE(SUM(t.tts_chars), 0)   AS total_tts_chars,
```

- [ ] **Step 5: Update get_llm_trace to return stt_chars/tts_chars**

Find `get_llm_trace`. In the per-turn SELECT, ensure `stt_chars, tts_chars` are selected. In the return dict, add:

```python
"total_stt_chars": sum((t.get("stt_chars") or 0) for t in turns),
"total_tts_chars": sum((t.get("tts_chars") or 0) for t in turns),
```

- [ ] **Step 6: Update get_call and list_calls to return new call columns**

Add `total_stt_chars, total_tts_chars` to the SELECT in both `get_call` and `list_calls`.

- [ ] **Step 7: Commit**

```bash
cd backend && git add api/services/calls_service.py && git commit -m "feat: aggregate and return stt_chars/tts_chars in calls service"
```

---

## Task 6: Backend Schemas — Add new fields to all response models

**Files:**
- Modify: `backend/shared/schemas/calls.py`

- [ ] **Step 1: Read the file**

- [ ] **Step 2: Update CallTurnResponse**

Add after `completion_tokens`:

```python
    stt_chars: int | None = None
    tts_chars: int | None = None
```

- [ ] **Step 3: Update CallResponse**

Add after `total_completion_tokens`:

```python
    total_stt_chars: int | None = None
    total_tts_chars: int | None = None
```

- [ ] **Step 4: Update TurnSpan**

Add after `completion_tokens`:

```python
    stt_chars: int | None = None
    tts_chars: int | None = None
```

- [ ] **Step 5: Update LlmTraceRow**

Add after `total_completion_tokens`:

```python
    total_stt_chars: int
    total_tts_chars: int
```

- [ ] **Step 6: Update LlmTraceDetail**

Add after `total_completion_tokens`:

```python
    total_stt_chars: int
    total_tts_chars: int
```

- [ ] **Step 7: Commit**

```bash
cd backend && git add shared/schemas/calls.py && git commit -m "feat: add stt_chars/tts_chars to all call response schemas"
```

---

## Task 7: Frontend api.ts — Add new fields to TypeScript types

**Files:**
- Modify: `smax_frontend/lib/api.ts`

- [ ] **Step 1: Read lib/api.ts**

- [ ] **Step 2: Update CallTurnResponse**

After `completion_tokens`, add:

```typescript
  stt_chars: number | null;
  tts_chars: number | null;
```

- [ ] **Step 3: Update CallResponse**

After `total_completion_tokens`, add:

```typescript
  total_stt_chars: number | null;
  total_tts_chars: number | null;
```

- [ ] **Step 4: Update TurnSpan**

After `completion_tokens`, add:

```typescript
  stt_chars: number | null;
  tts_chars: number | null;
```

- [ ] **Step 5: Update LlmTraceRow**

After `total_completion_tokens`, add:

```typescript
  total_stt_chars: number;
  total_tts_chars: number;
```

- [ ] **Step 6: Update LlmTraceDetail**

After `total_completion_tokens`, add:

```typescript
  total_stt_chars: number;
  total_tts_chars: number;
```

- [ ] **Step 7: TypeScript check**

Run: `cd smax_frontend && npx tsc --noEmit`
Expected: 0 errors.

- [ ] **Step 8: Commit**

```bash
cd smax_frontend && git add lib/api.ts && git commit -m "feat: add stt_chars/tts_chars to all TypeScript API types"
```

---

## Task 8: Frontend Traces Page — Fix Messages Tab + Add Usage to Spans

**Files:**
- Modify: `smax_frontend/app/dashboard/traces/page.tsx`

### Fix 1: Messages Tab

The current Messages tab tries to use `turn.llm_messages` JSONB which is always null (since `LLMMessagesFrame` is deprecated and never emitted). The correct approach: render all turns in order as chat bubbles. The `detail.turns` array already contains:
- Turn 0: `speaker = "system"`, `text = system prompt`
- Turn 1+: `speaker = "user"` or `"agent"`

This IS the message thread.

### Fix 2: Spans Tab — add STT/TTS usage

Add character counts below the latency section.

- [ ] **Step 1: Read app/dashboard/traces/page.tsx**

- [ ] **Step 2: Replace MessagesTab component**

Find the `MessagesTab` function and replace it entirely:

```tsx
function MessagesTab({ detail }: { detail: LlmTraceDetail }) {
  // Build thread from stored turns: system (turn 0) + user/agent turns in order
  const thread = detail.turns.filter(t => t.text);

  if (thread.length === 0) {
    return (
      <p className="text-xs text-center py-12" style={{ color: "#525252" }}>
        No conversation turns recorded for this call.
      </p>
    );
  }

  const bubbleStyle: Record<string, React.CSSProperties> = {
    system: {
      backgroundColor: "rgba(255,255,255,0.03)",
      borderLeft: "2px solid #292929",
      borderRadius: "0 8px 8px 0",
      color: "#525252",
      fontFamily: "monospace",
      fontSize: 11,
    },
    user: {
      backgroundColor: "rgba(196,125,229,0.1)",
      color: "#C47DE5",
      borderRadius: "16px 4px 16px 16px",
    },
    agent: {
      backgroundColor: "#1A1A1A",
      border: "1px solid rgba(255,255,255,0.08)",
      color: "#FFFFFF",
      borderRadius: "4px 16px 16px 16px",
    },
  };

  const roleLabel: Record<string, string> = {
    system: "SYSTEM",
    user:   "USER",
    agent:  "ASSISTANT",
  };

  return (
    <div className="space-y-2">
      <p className="text-[9px] uppercase tracking-widest mb-3" style={{ color: "#525252" }}>
        {thread.length} turns
      </p>
      {thread.map((turn, i) => (
        <div key={i}>
          <p className="text-[9px] uppercase tracking-widest mb-1" style={{ color: "#525252" }}>
            {roleLabel[turn.speaker] ?? turn.speaker.toUpperCase()}
          </p>
          <div className="p-2.5 text-xs leading-relaxed"
            style={bubbleStyle[turn.speaker] ?? bubbleStyle.agent}>
            <p style={{ whiteSpace: "pre-wrap" }}>
              {(turn.text ?? "").slice(0, 800)}{(turn.text ?? "").length > 800 ? "…" : ""}
            </p>
          </div>
          {(turn.stt_chars || turn.tts_chars || turn.prompt_tokens) && (
            <p className="text-[9px] mt-1 px-1" style={{ color: "#525252" }}>
              {[
                turn.stt_chars   && `STT ${turn.stt_chars} chars`,
                turn.tts_chars   && `TTS ${turn.tts_chars} chars`,
                turn.prompt_tokens && `${turn.prompt_tokens}p + ${turn.completion_tokens ?? 0}c tokens`,
              ].filter(Boolean).join("  ·  ")}
            </p>
          )}
        </div>
      ))}
    </div>
  );
}
```

- [ ] **Step 3: Update SpansTab to show STT/TTS usage**

Find the `SpansTab` function. After the token usage section (after the est. cost row), add a usage section:

```tsx
      {/* STT / TTS character usage */}
      {(detail.total_stt_chars > 0 || detail.total_tts_chars > 0) && (
        <div>
          <p className="text-[9px] uppercase tracking-widest mb-2" style={{ color: "#525252" }}>
            Character usage
          </p>
          {[
            { label: "STT recognized", value: detail.total_stt_chars, unit: "chars", color: "#C47DE5" },
            { label: "TTS synthesized", value: detail.total_tts_chars, unit: "chars", color: "#1DB884" },
          ].map(({ label, value, unit, color }) => (
            <div key={label} className="flex justify-between py-1.5 text-[11px]"
              style={{ borderBottom: "0.5px solid rgba(255,255,255,0.05)" }}>
              <span style={{ color: "#767676" }}>{label}</span>
              <span className="font-mono text-[10px]" style={{ color }}>
                {value.toLocaleString()} {unit}
              </span>
            </div>
          ))}
        </div>
      )}
```

- [ ] **Step 4: TypeScript check**

Run: `cd smax_frontend && npx tsc --noEmit`
Expected: 0 errors. Fix any type errors (e.g., `total_stt_chars` may need nullish coalescing if typed as `number | undefined` — use `detail.total_stt_chars ?? 0`).

- [ ] **Step 5: Commit**

```bash
cd smax_frontend && git add app/dashboard/traces/page.tsx && git commit -m "fix: message thread renders stored turns (not deprecated LLMMessagesFrame); add STT/TTS usage to spans tab"
```

---

## Self-Review

### Spec Coverage

| Requirement | Task |
|---|---|
| Token usage for LLM (prompt + completion) — both pipeline and realtime | Task 3 (MetricsFrame + LLMUsageMetricsData — the real pipecat 0.0.108 API) |
| Token/usage for STT (character count) | Tasks 2, 3, 4 (capture `len(TranscriptionFrame.text)`) |
| Token/usage for TTS (character count) | Tasks 2, 3, 4 (capture `TTSUsageMetricsData.value` from MetricsFrame) |
| Works for pipeline agents | Task 3 (SessionLoggerProcessor used in pipeline) |
| Works for realtime agents | Tasks 3, 4 (realtime emits MetricsFrame too; `_UserCapture` passes stt_chars) |
| Store to DB | Tasks 1, 4, 5 |
| Expose via API | Tasks 5, 6, 7 |
| Message thread in traces page | Task 3 (system prompt as turn 0) + Task 8 (render all turns as bubbles) |
| STT/TTS usage in Spans tab | Task 8 |
| No patch fixes — root causes addressed | ✅ `LLMUsageMetricsFrame` import removed, `MetricsFrame` used; `LLMMessagesFrame` capture removed |

### Placeholder Scan
No TBD, TODO, or "similar to" references. All code blocks complete.

### Type Consistency
- `stt_chars: int | None` in Python Turn → `stt_chars: number | null` in TypeScript TurnSpan. Consistent.
- `total_stt_chars: int` in `LlmTraceRow` (Python) → `total_stt_chars: number` in TypeScript. Consistent.
- `get_llm_trace` returns `total_stt_chars` in the dict (Task 5) → `LlmTraceDetail.total_stt_chars` schema field (Task 6) → TypeScript `LlmTraceDetail.total_stt_chars` (Task 7) → `detail.total_stt_chars` in Spans tab (Task 8). Consistent chain.
