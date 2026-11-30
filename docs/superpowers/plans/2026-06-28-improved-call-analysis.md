# Improved Call Analysis Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the shallow call analysis (summary/sentiment/topics) with 12 actionable fields focused on whether the AI agent completed its goal, call outcome, quality scoring, follow-up detection, and agent error identification.

**Architecture:** DB migration adds 10 new columns to `call_analysis`. The GPT-4o-mini prompt in `analysis_service.py` is rewritten to return the new richer structure. The Celery task in `api/tasks/analysis.py` writes all new fields. The backend Pydantic schema and frontend TypeScript interface are updated. The Summary tab in the transcripts detail panel is redesigned to surface the most valuable information first.

**Tech Stack:** PostgreSQL, Python/psycopg2, GPT-4o-mini (OpenAI), FastAPI/Pydantic, Next.js 15, TypeScript

---

## What changes and why

| Old field | Action | Reason |
|---|---|---|
| `summary` | Keep | Still useful |
| `sentiment` (positive/neutral/negative) | **Replace** with `sentiment_start` + `sentiment_end` | Trajectory matters, not a single value |
| `intent_tags` | Keep + rename to `customer_intent` | Good signal, keep |
| `key_topics` | **Remove** | Generic, low signal ("customer service", "help") |
| `llm_traces` | **Remove** | Just stored `{"turns_analyzed": N}`, already in `call_turns_count` |
| — | **Add** `goal_completed: bool` | Most critical metric for AI evaluation |
| — | **Add** `goal_completion_reason: str` | Enables agent improvement |
| — | **Add** `call_outcome: enum` | resolved/unresolved/escalated/abandoned |
| — | **Add** `quality_score: int 1–10` | Single metric for filtering bad calls |
| — | **Add** `quality_reason: str` | What cost the score points |
| — | **Add** `follow_up_required: bool` | Does a human need to act? |
| — | **Add** `follow_up_action: str\|null` | What action needed |
| — | **Add** `agent_errors: list[str]` | Specific failures the agent made |
| — | **Add** `key_info: dict` | issue, resolution, amounts, entities extracted |
| — | **Add** `topic_category: str` | billing/technical/complaint/general/inquiry |

---

## File Map

| File | Action | Responsibility |
|---|---|---|
| `backend/migrations/010_call_analysis_v2.sql` | Create | Add 10 new columns, remove 2 old ones |
| `backend/api/services/analysis_service.py` | Rewrite | New GPT prompt + new return structure |
| `backend/api/tasks/analysis.py` | Modify | Write all new fields to DB |
| `backend/shared/schemas/analysis.py` | Modify | Update `CallAnalysisResponse` Pydantic model |
| `smax_frontend/lib/api.ts` | Modify | Update `CallAnalysisResponse` TypeScript interface |
| `smax_frontend/app/dashboard/transcripts/page.tsx` | Modify | Redesign `SummaryTab` to show new fields |

---

## Task 1: DB Migration — add new columns to call_analysis

**Files:**
- Create: `backend/migrations/010_call_analysis_v2.sql`

- [ ] **Step 1: Create migration file**

Write `backend/migrations/010_call_analysis_v2.sql`:

```sql
-- 010_call_analysis_v2.sql
-- Replace shallow sentiment/topics/llm_traces with actionable analysis fields

-- Remove low-value columns
ALTER TABLE call_analysis
  DROP COLUMN IF EXISTS key_topics,
  DROP COLUMN IF EXISTS llm_traces;

-- Rename and add columns
ALTER TABLE call_analysis
  RENAME COLUMN intent_tags TO customer_intent;

ALTER TABLE call_analysis
  -- Sentiment split into start + end trajectory
  ADD COLUMN IF NOT EXISTS sentiment_start  TEXT CHECK (sentiment_start IN ('positive','neutral','negative')),
  ADD COLUMN IF NOT EXISTS sentiment_end    TEXT CHECK (sentiment_end   IN ('positive','neutral','negative')),
  -- Goal completion
  ADD COLUMN IF NOT EXISTS goal_completed        BOOLEAN,
  ADD COLUMN IF NOT EXISTS goal_completion_reason TEXT,
  -- Call outcome
  ADD COLUMN IF NOT EXISTS call_outcome     TEXT CHECK (call_outcome IN ('resolved','unresolved','escalated','abandoned')),
  -- Quality
  ADD COLUMN IF NOT EXISTS quality_score    INT CHECK (quality_score BETWEEN 1 AND 10),
  ADD COLUMN IF NOT EXISTS quality_reason   TEXT,
  -- Follow-up
  ADD COLUMN IF NOT EXISTS follow_up_required BOOLEAN DEFAULT FALSE,
  ADD COLUMN IF NOT EXISTS follow_up_action   TEXT,
  -- Errors and extracted info
  ADD COLUMN IF NOT EXISTS agent_errors     JSONB DEFAULT '[]',
  ADD COLUMN IF NOT EXISTS key_info         JSONB DEFAULT '{}',
  ADD COLUMN IF NOT EXISTS topic_category   TEXT CHECK (topic_category IN ('billing','technical','complaint','general','inquiry','other'));
```

- [ ] **Step 2: Run migration**

```powershell
& "C:\Users\USER\anaconda3\envs\backend\python.exe" -c @"
import psycopg2
conn = psycopg2.connect('postgresql://postgres.rtowrzumasbghelqoqez:Mtank%40030501@aws-1-ap-northeast-2.pooler.supabase.com:5432/postgres')
conn.autocommit = True
cur = conn.cursor()
with open('C:/Users/USER/Desktop/VIT_PROJECT/smax/backend/migrations/010_call_analysis_v2.sql') as f:
    cur.execute(f.read())
cur.execute('SELECT column_name FROM information_schema.columns WHERE table_name=%s AND table_schema=%s ORDER BY ordinal_position', ('call_analysis','public'))
print([r[0] for r in cur.fetchall()])
conn.close()
print('Migration 010 complete')
"@
```

Expected: list includes `goal_completed`, `call_outcome`, `quality_score`, `customer_intent`, does NOT include `key_topics`, `llm_traces`.

- [ ] **Step 3: Commit**

```bash
cd backend && git add migrations/010_call_analysis_v2.sql && git commit -m "feat: call_analysis v2 migration — remove shallow fields, add goal/outcome/quality/errors"
```

---

## Task 2: Rewrite analysis_service.py — new GPT prompt and return structure

**Files:**
- Modify: `backend/api/services/analysis_service.py`

- [ ] **Step 1: Read the current file**

- [ ] **Step 2: Replace the entire file**

Write `backend/api/services/analysis_service.py`:

```python
import json
import logging
from shared.config import settings

logger = logging.getLogger(__name__)

ANALYSIS_SYSTEM_PROMPT = """You are a voice AI call quality analyst. Analyse the conversation between an AI agent and a customer.

Return ONLY valid JSON with exactly these fields:

{
  "goal_completed": <true or false — did the AI agent successfully complete its goal for this call?>,
  "goal_completion_reason": "<one sentence: why the goal was completed or not>",
  "call_outcome": "<exactly one of: resolved | unresolved | escalated | abandoned>",
  "quality_score": <integer 1-10, where 10 = perfect call, 1 = total failure>,
  "quality_reason": "<one sentence: the main factor that determined the score>",
  "customer_intent": [<up to 4 short intent labels, e.g. "refund_inquiry", "balance_check", "complaint", "technical_support">],
  "topic_category": "<exactly one of: billing | technical | complaint | general | inquiry | other>",
  "key_info": {
    "customer_issue": "<what the customer needed, in one sentence>",
    "resolution": "<what was resolved or attempted, or null if unresolved>",
    "follow_up_required": <true or false>,
    "follow_up_action": "<what a human should do next, or null if no follow-up needed>"
  },
  "agent_errors": [<list of specific errors the agent made, e.g. "gave incorrect information", "failed to use available tool", "went off-topic", "asked customer to repeat themselves unnecessarily"> — empty list if no errors],
  "sentiment_start": "<customer sentiment at the START of the call: positive | neutral | negative>",
  "sentiment_end": "<customer sentiment at the END of the call: positive | neutral | negative>",
  "summary": "<2-3 sentences: what happened, what was resolved, and the outcome>"
}

Scoring guide:
- 10: Goal fully achieved, no errors, customer satisfied
- 8-9: Goal achieved with minor issues
- 6-7: Partial success or avoidable inefficiency
- 4-5: Goal not achieved but agent tried correctly
- 1-3: Agent made significant errors or failed completely

Return ONLY the JSON object. No markdown, no explanation."""


def run_post_call_analysis(call_id: str, turns: list[dict]) -> dict:
    """
    Run GPT-4o-mini analysis on call transcript.
    Returns dict with all new analysis fields.
    Falls back gracefully when no OpenAI key is configured.
    """
    _FALLBACK = {
        "goal_completed": None,
        "goal_completion_reason": "",
        "call_outcome": None,
        "quality_score": None,
        "quality_reason": "",
        "customer_intent": [],
        "topic_category": None,
        "key_info": {"customer_issue": None, "resolution": None, "follow_up_required": False, "follow_up_action": None},
        "agent_errors": [],
        "sentiment_start": None,
        "sentiment_end": None,
        "summary": "",
    }

    if not turns:
        return {**_FALLBACK, "summary": "No conversation recorded."}

    openai_key = settings.openai_api_key
    if not openai_key:
        logger.warning("OpenAI API key not configured — skipping analysis for %s", call_id)
        return {**_FALLBACK, "summary": "Analysis unavailable — OpenAI API key not configured."}

    # Build transcript — skip system turns, include user + agent turns
    transcript_lines = []
    for t in turns:
        if t.get("speaker") in ("user", "agent") and t.get("text"):
            role = "Customer" if t["speaker"] == "user" else "Agent"
            transcript_lines.append(f"{role}: {t['text']}")
    transcript = "\n".join(transcript_lines)

    if not transcript.strip():
        return {**_FALLBACK, "summary": "No conversation turns recorded."}

    VALID_SENTIMENTS = {"positive", "neutral", "negative"}
    VALID_OUTCOMES   = {"resolved", "unresolved", "escalated", "abandoned"}
    VALID_CATEGORIES = {"billing", "technical", "complaint", "general", "inquiry", "other"}

    try:
        import openai
        client = openai.OpenAI(api_key=openai_key)
        response = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {"role": "system", "content": ANALYSIS_SYSTEM_PROMPT},
                {"role": "user",   "content": f"Call transcript:\n\n{transcript}"},
            ],
            response_format={"type": "json_object"},
            temperature=0.1,
            max_tokens=800,
        )
        raw = json.loads(response.choices[0].message.content)
        ki = raw.get("key_info") or {}

        return {
            "goal_completed":         bool(raw.get("goal_completed"))   if raw.get("goal_completed") is not None else None,
            "goal_completion_reason": str(raw.get("goal_completion_reason", "")),
            "call_outcome":           raw.get("call_outcome") if raw.get("call_outcome") in VALID_OUTCOMES else None,
            "quality_score":          int(raw["quality_score"]) if isinstance(raw.get("quality_score"), (int, float)) else None,
            "quality_reason":         str(raw.get("quality_reason", "")),
            "customer_intent":        [str(i) for i in raw.get("customer_intent", []) if i][:4],
            "topic_category":         raw.get("topic_category") if raw.get("topic_category") in VALID_CATEGORIES else "other",
            "key_info": {
                "customer_issue":    str(ki.get("customer_issue", "")) or None,
                "resolution":        str(ki.get("resolution", ""))     or None,
                "follow_up_required": bool(ki.get("follow_up_required", False)),
                "follow_up_action":  str(ki.get("follow_up_action", "")) or None,
            },
            "agent_errors":    [str(e) for e in raw.get("agent_errors", []) if e][:5],
            "sentiment_start": raw.get("sentiment_start") if raw.get("sentiment_start") in VALID_SENTIMENTS else "neutral",
            "sentiment_end":   raw.get("sentiment_end")   if raw.get("sentiment_end")   in VALID_SENTIMENTS else "neutral",
            "summary":         str(raw.get("summary", "")),
        }
    except Exception as exc:
        logger.error("GPT analysis failed for call %s: %s", call_id, exc)
        return {**_FALLBACK, "summary": f"Analysis failed: {exc}"}
```

- [ ] **Step 3: Commit**

```bash
cd backend && git add api/services/analysis_service.py && git commit -m "feat: rewrite analysis_service — goal completion, call outcome, quality score, agent errors, sentiment trajectory"
```

---

## Task 3: Update Celery task to write new fields

**Files:**
- Modify: `backend/api/tasks/analysis.py`

- [ ] **Step 1: Read the current file**

- [ ] **Step 2: Replace the entire file**

```python
import logging

from psycopg2.extras import Json as PgJson

from api.celery_app import celery_app
from shared.database import get_db

logger = logging.getLogger(__name__)


@celery_app.task(
    name="post_call_analysis",
    bind=True,
    max_retries=3,
    default_retry_delay=5,
)
def post_call_analysis(self, call_id: str, org_id: str) -> dict:
    """
    Post-call analysis Celery task:
    1. Fetch turns from call_turns table
    2. Run GPT-4o-mini analysis (new v2 fields)
    3. Write all new fields to call_analysis table
    """
    from api.services.analysis_service import run_post_call_analysis
    from api.services.calls_service import get_call_turns

    try:
        turns = get_call_turns(org_id, call_id)
        result = run_post_call_analysis(call_id, turns)
        ki = result.get("key_info") or {}

        with get_db() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                INSERT INTO call_analysis
                  (call_id,
                   summary, sentiment,
                   customer_intent,
                   goal_completed, goal_completion_reason,
                   call_outcome,
                   quality_score, quality_reason,
                   follow_up_required, follow_up_action,
                   agent_errors, key_info,
                   sentiment_start, sentiment_end,
                   topic_category)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (call_id) DO UPDATE SET
                  summary               = EXCLUDED.summary,
                  sentiment             = EXCLUDED.sentiment,
                  customer_intent       = EXCLUDED.customer_intent,
                  goal_completed        = EXCLUDED.goal_completed,
                  goal_completion_reason = EXCLUDED.goal_completion_reason,
                  call_outcome          = EXCLUDED.call_outcome,
                  quality_score         = EXCLUDED.quality_score,
                  quality_reason        = EXCLUDED.quality_reason,
                  follow_up_required    = EXCLUDED.follow_up_required,
                  follow_up_action      = EXCLUDED.follow_up_action,
                  agent_errors          = EXCLUDED.agent_errors,
                  key_info              = EXCLUDED.key_info,
                  sentiment_start       = EXCLUDED.sentiment_start,
                  sentiment_end         = EXCLUDED.sentiment_end,
                  topic_category        = EXCLUDED.topic_category
                """,
                (
                    call_id,
                    result["summary"],
                    result["sentiment_end"] or "neutral",    # keep sentiment col = final sentiment
                    PgJson(result["customer_intent"]),
                    result["goal_completed"],
                    result["goal_completion_reason"],
                    result["call_outcome"],
                    result["quality_score"],
                    result["quality_reason"],
                    ki.get("follow_up_required", False),
                    ki.get("follow_up_action"),
                    PgJson(result["agent_errors"]),
                    PgJson({
                        "customer_issue": ki.get("customer_issue"),
                        "resolution":     ki.get("resolution"),
                    }),
                    result["sentiment_start"],
                    result["sentiment_end"],
                    result["topic_category"],
                ),
            )

        logger.info(
            "Analysis v2 complete for call %s: outcome=%s goal=%s score=%s",
            call_id, result["call_outcome"], result["goal_completed"], result["quality_score"]
        )
        return {"call_id": call_id, "status": "complete", **result}

    except Exception as exc:
        import psycopg2
        if isinstance(exc, psycopg2.IntegrityError):
            logger.error("Non-retryable DB error for call %s: %s", call_id, exc)
            raise
        logger.error("Analysis failed for call %s: %s", call_id, exc, exc_info=True)
        raise self.retry(exc=exc, countdown=60)
```

- [ ] **Step 3: Commit**

```bash
cd backend && git add api/tasks/analysis.py && git commit -m "feat: analysis Celery task v2 — writes all 10 new fields to call_analysis"
```

---

## Task 4: Update backend schema + frontend types

**Files:**
- Modify: `backend/shared/schemas/analysis.py`
- Modify: `smax_frontend/lib/api.ts`

- [ ] **Step 1: Read both files**

- [ ] **Step 2: Replace shared/schemas/analysis.py**

```python
from pydantic import BaseModel, ConfigDict
from datetime import datetime
from typing import Any


class CallAnalysisResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    call_id: str
    summary: str | None = None
    sentiment: str | None = None            # legacy: final sentiment

    # New v2 fields
    customer_intent: list[str] = []
    goal_completed: bool | None = None
    goal_completion_reason: str | None = None
    call_outcome: str | None = None         # resolved|unresolved|escalated|abandoned
    quality_score: int | None = None
    quality_reason: str | None = None
    follow_up_required: bool = False
    follow_up_action: str | None = None
    agent_errors: list[str] = []
    key_info: dict[str, Any] = {}
    sentiment_start: str | None = None
    sentiment_end: str | None = None
    topic_category: str | None = None

    created_at: datetime
```

- [ ] **Step 3: Update CallAnalysisResponse in lib/api.ts**

Find the existing `CallAnalysisResponse` interface and replace it:

```typescript
export interface CallAnalysisResponse {
  id: string;
  call_id: string;
  summary: string | null;
  sentiment: string | null;

  // v2 fields
  customer_intent: string[];
  goal_completed: boolean | null;
  goal_completion_reason: string | null;
  call_outcome: "resolved" | "unresolved" | "escalated" | "abandoned" | null;
  quality_score: number | null;
  quality_reason: string | null;
  follow_up_required: boolean;
  follow_up_action: string | null;
  agent_errors: string[];
  key_info: {
    customer_issue: string | null;
    resolution: string | null;
  };
  sentiment_start: string | null;
  sentiment_end: string | null;
  topic_category: string | null;

  created_at: string;
}
```

- [ ] **Step 4: Update get_call_analysis service to return new fields**

Read `backend/api/services/calls_service.py`. Find `get_call_analysis`. Update the SELECT to include all new columns:

```python
def get_call_analysis(org_id: str, call_id: str) -> dict | None:
    """Get post-call analysis for a call."""
    call = get_call(org_id, call_id)
    if not call:
        return None
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT id, call_id, summary, sentiment,
                   customer_intent, goal_completed, goal_completion_reason,
                   call_outcome, quality_score, quality_reason,
                   follow_up_required, follow_up_action,
                   agent_errors, key_info,
                   sentiment_start, sentiment_end, topic_category,
                   created_at
            FROM call_analysis WHERE call_id = %s
            """,
            (call_id,),
        )
        row = cur.fetchone()
    if not row:
        return None
    r = dict(row)
    r["id"] = str(r["id"])
    r["call_id"] = str(r["call_id"])
    # Ensure list/dict fields are never None
    r["customer_intent"] = r["customer_intent"] or []
    r["agent_errors"]    = r["agent_errors"] or []
    r["key_info"]        = r["key_info"] or {}
    return r
```

- [ ] **Step 5: TypeScript check**

Run: `cd smax_frontend && npx tsc --noEmit`
Expected: 0 errors.

- [ ] **Step 6: Commit both**

```bash
cd backend && git add shared/schemas/analysis.py api/services/calls_service.py && git commit -m "feat: CallAnalysisResponse v2 schema with all new fields"
cd smax_frontend && git add lib/api.ts && git commit -m "feat: CallAnalysisResponse TypeScript interface v2"
```

---

## Task 5: Redesign SummaryTab in transcripts page

**Files:**
- Modify: `smax_frontend/app/dashboard/transcripts/page.tsx`

- [ ] **Step 1: Read the file — find the SummaryTab function**

- [ ] **Step 2: Replace SummaryTab entirely**

Find `function SummaryTab` and replace it with:

```tsx
function SummaryTab({ analysis }: { analysis: CallAnalysisResponse | null }) {
  if (!analysis) {
    return <p className="text-xs text-center py-12" style={{ color: "#525252" }}>No analysis available. Analysis runs automatically after the call ends.</p>;
  }

  // Outcome config
  const outcomeCfg: Record<string, { color: string; bg: string; label: string }> = {
    resolved:   { color: "#1DB884", bg: "rgba(29,184,132,0.12)",  label: "✓ Resolved"   },
    unresolved: { color: "#E24B4A", bg: "rgba(226,75,74,0.12)",   label: "✗ Unresolved" },
    escalated:  { color: "#EF9F27", bg: "rgba(239,159,39,0.12)",  label: "↑ Escalated"  },
    abandoned:  { color: "#767676", bg: "rgba(255,255,255,0.06)", label: "– Abandoned"  },
  };
  const outcome = analysis.call_outcome ? outcomeCfg[analysis.call_outcome] : null;

  // Sentiment arrow
  const sentimentColor = (s: string | null) =>
    s === "positive" ? "#1DB884" : s === "negative" ? "#E24B4A" : "#767676";
  const sentimentLabel = (s: string | null) =>
    s === "positive" ? "Positive 😊" : s === "negative" ? "Negative 😟" : "Neutral 😐";

  // Quality score color
  const scoreColor = analysis.quality_score == null ? "#525252"
    : analysis.quality_score >= 8 ? "#1DB884"
    : analysis.quality_score >= 5 ? "#EF9F27"
    : "#E24B4A";

  return (
    <div className="space-y-4">

      {/* Top row: Outcome + Goal + Score */}
      <div className="grid grid-cols-3 gap-2">
        {/* Call Outcome */}
        <div className="rounded-xl px-3 py-2.5"
          style={{ backgroundColor: outcome?.bg ?? "rgba(255,255,255,0.04)", border: `1px solid ${outcome?.color ?? "rgba(255,255,255,0.08)"}30` }}>
          <p className="text-[9px] uppercase tracking-widest mb-1" style={{ color: "#525252" }}>Outcome</p>
          <p className="text-sm font-bold" style={{ color: outcome?.color ?? "#767676" }}>
            {outcome?.label ?? "—"}
          </p>
        </div>
        {/* Goal completed */}
        <div className="rounded-xl px-3 py-2.5"
          style={{ backgroundColor: "#1A1A1A", border: "1px solid rgba(255,255,255,0.08)" }}>
          <p className="text-[9px] uppercase tracking-widest mb-1" style={{ color: "#525252" }}>Goal</p>
          <p className="text-sm font-bold"
            style={{ color: analysis.goal_completed == null ? "#767676" : analysis.goal_completed ? "#1DB884" : "#E24B4A" }}>
            {analysis.goal_completed == null ? "—" : analysis.goal_completed ? "✓ Achieved" : "✗ Not achieved"}
          </p>
        </div>
        {/* Quality score */}
        <div className="rounded-xl px-3 py-2.5"
          style={{ backgroundColor: "#1A1A1A", border: "1px solid rgba(255,255,255,0.08)" }}>
          <p className="text-[9px] uppercase tracking-widest mb-1" style={{ color: "#525252" }}>Quality</p>
          <p className="text-sm font-bold" style={{ color: scoreColor }}>
            {analysis.quality_score != null ? `${analysis.quality_score}/10` : "—"}
          </p>
        </div>
      </div>

      {/* Goal reason + Quality reason */}
      {(analysis.goal_completion_reason || analysis.quality_reason) && (
        <div className="space-y-1.5">
          {analysis.goal_completion_reason && (
            <p className="text-[11px] leading-relaxed" style={{ color: "#A0A0A0" }}>
              <span style={{ color: "#525252" }}>Goal: </span>{analysis.goal_completion_reason}
            </p>
          )}
          {analysis.quality_reason && (
            <p className="text-[11px] leading-relaxed" style={{ color: "#A0A0A0" }}>
              <span style={{ color: "#525252" }}>Score: </span>{analysis.quality_reason}
            </p>
          )}
        </div>
      )}

      {/* Summary */}
      {analysis.summary && (
        <div className="rounded-lg p-3" style={{ backgroundColor: "rgba(255,255,255,0.03)", border: "1px solid rgba(255,255,255,0.06)" }}>
          <p className="text-[9px] uppercase tracking-widest mb-1.5" style={{ color: "#525252" }}>Summary</p>
          <p className="text-xs leading-relaxed" style={{ color: "#A0A0A0" }}>{analysis.summary}</p>
        </div>
      )}

      {/* Sentiment trajectory */}
      {(analysis.sentiment_start || analysis.sentiment_end) && (
        <div className="flex items-center gap-2">
          <p className="text-[9px] uppercase tracking-widest" style={{ color: "#525252" }}>Sentiment</p>
          <span className="text-[11px] font-medium" style={{ color: sentimentColor(analysis.sentiment_start) }}>
            {sentimentLabel(analysis.sentiment_start)}
          </span>
          <span style={{ color: "#525252" }}>→</span>
          <span className="text-[11px] font-medium" style={{ color: sentimentColor(analysis.sentiment_end) }}>
            {sentimentLabel(analysis.sentiment_end)}
          </span>
        </div>
      )}

      {/* Key info */}
      {(analysis.key_info?.customer_issue || analysis.key_info?.resolution) && (
        <div className="space-y-1.5">
          {analysis.key_info.customer_issue && (
            <div className="flex gap-2 text-[11px]">
              <span style={{ color: "#525252", flexShrink: 0 }}>Issue:</span>
              <span style={{ color: "#A0A0A0" }}>{analysis.key_info.customer_issue}</span>
            </div>
          )}
          {analysis.key_info.resolution && (
            <div className="flex gap-2 text-[11px]">
              <span style={{ color: "#525252", flexShrink: 0 }}>Resolution:</span>
              <span style={{ color: "#A0A0A0" }}>{analysis.key_info.resolution}</span>
            </div>
          )}
        </div>
      )}

      {/* Follow-up */}
      {analysis.follow_up_required && (
        <div className="rounded-lg px-3 py-2"
          style={{ backgroundColor: "rgba(239,159,39,0.08)", border: "1px solid rgba(239,159,39,0.2)" }}>
          <p className="text-[9px] uppercase tracking-widest mb-0.5" style={{ color: "#EF9F27" }}>Follow-up required</p>
          <p className="text-[11px]" style={{ color: "#A0A0A0" }}>{analysis.follow_up_action ?? "Human review needed"}</p>
        </div>
      )}

      {/* Agent errors */}
      {analysis.agent_errors.length > 0 && (
        <div>
          <p className="text-[9px] uppercase tracking-widest mb-2" style={{ color: "#525252" }}>Agent Issues</p>
          <div className="space-y-1">
            {analysis.agent_errors.map((err, i) => (
              <div key={i} className="flex items-start gap-2 text-[11px]">
                <span style={{ color: "#E24B4A", flexShrink: 0 }}>✗</span>
                <span style={{ color: "#A0A0A0" }}>{err}</span>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Intents + category */}
      {(analysis.customer_intent.length > 0 || analysis.topic_category) && (
        <div>
          <p className="text-[9px] uppercase tracking-widest mb-2" style={{ color: "#525252" }}>Classification</p>
          <div className="flex flex-wrap gap-1.5">
            {analysis.topic_category && (
              <span className="text-[10px] px-2 py-0.5 rounded-full font-semibold"
                style={{ backgroundColor: "rgba(196,125,229,0.12)", color: "#C47DE5" }}>
                {analysis.topic_category}
              </span>
            )}
            {analysis.customer_intent.map(intent => (
              <span key={intent} className="text-[10px] px-2 py-0.5 rounded-full"
                style={{ backgroundColor: "rgba(255,255,255,0.06)", border: "1px solid rgba(255,255,255,0.1)", color: "#A0A0A0" }}>
                {intent}
              </span>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
```

- [ ] **Step 3: TypeScript check**

Run: `cd smax_frontend && npx tsc --noEmit`
Expected: 0 errors.

- [ ] **Step 4: Commit**

```bash
cd smax_frontend && git add app/dashboard/transcripts/page.tsx && git commit -m "feat: SummaryTab v2 — goal completion, outcome, quality score, sentiment trajectory, agent errors, follow-up"
```

---

## Self-Review

### Spec Coverage

| Requirement | Task |
|---|---|
| Remove `key_topics`, `llm_traces` | Task 1 (migration DROP) |
| Rename `intent_tags` → `customer_intent` | Task 1 (RENAME) |
| Add `goal_completed`, `goal_completion_reason` | Tasks 1, 2, 3, 4 |
| Add `call_outcome` (enum) | Tasks 1, 2, 3, 4 |
| Add `quality_score`, `quality_reason` | Tasks 1, 2, 3, 4 |
| Add `follow_up_required`, `follow_up_action` | Tasks 1, 2, 3, 4 |
| Add `agent_errors` | Tasks 1, 2, 3, 4 |
| Add `key_info` (issue + resolution) | Tasks 1, 2, 3, 4 |
| Add `sentiment_start`, `sentiment_end` | Tasks 1, 2, 3, 4 |
| Add `topic_category` | Tasks 1, 2, 3, 4 |
| New GPT prompt with scoring guide | Task 2 |
| Pydantic schema updated | Task 4 |
| TypeScript interface updated | Task 4 |
| SummaryTab redesigned | Task 5 |
| `get_call_analysis` SELECT updated | Task 4 |

### Placeholder Scan
No TBD, TODO, or incomplete blocks. All SQL, Python, TypeScript code is complete.

### Type Consistency
- `run_post_call_analysis()` returns `customer_intent: list[str]` → Celery task writes `PgJson(result["customer_intent"])` → schema `customer_intent: list[str] = []` → TypeScript `customer_intent: string[]`. Consistent.
- `call_outcome` validated against `VALID_OUTCOMES = {"resolved","unresolved","escalated","abandoned"}` in service → DB CHECK constraint matches → TypeScript union type matches. Consistent.
- `key_info` stored as `{"customer_issue": ..., "resolution": ...}` in task → `key_info: dict[str, Any]` in schema → `key_info: { customer_issue: string | null; resolution: string | null }` in TypeScript → `analysis.key_info.customer_issue` in SummaryTab. Consistent.
