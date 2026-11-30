# Analytics Screen Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a real analytics screen on the Reports page — replacing dummy data with 6 live API endpoints that aggregate call metrics from the existing `calls` + `agents` tables, displayed as stat cards and recharts charts in the ElevenLabs dark theme.

**Architecture:** New `analytics_service.py` runs 6 SQL aggregations against the existing schema (no migrations needed). A new `analytics.py` router exposes them under `/api/v1/analytics/*`. The existing `reports/page.tsx` is fully rewritten to fetch real data and render it with recharts — keeping the current Tab structure (Call History table + Analytics view). All queries accept `days` (int) and optional `agent_id` filter.

**Tech Stack:** Python/FastAPI/psycopg2, PostgreSQL, Next.js 15, TypeScript, recharts (already installed)

---

## Color reference (ElevenLabs palette for charts)
- Background cards: `#1A1A1A`
- Purple / primary: `#C47DE5`
- Teal / success: `#1DB884`
- Warning: `#EF9F27`
- Danger: `#E24B4A`
- Blue / LLM: `#378ADD`
- Text muted: `#767676`, hint: `#525252`

---

## File Map

| File | Action | Responsibility |
|---|---|---|
| `backend/api/services/analytics_service.py` | Create | All 6 SQL aggregation functions |
| `backend/api/routers/analytics.py` | Create | 6 GET endpoints under `/analytics/*` |
| `backend/api/main.py` | Modify | Import + register analytics router |
| `smax_frontend/lib/api.ts` | Modify | Add 6 `api.analytics.*` methods + 6 TypeScript interfaces |
| `smax_frontend/app/dashboard/reports/page.tsx` | Rewrite | Real analytics screen with charts |

---

## Task 1: Backend analytics service — 6 SQL aggregation functions

**Files:**
- Create: `backend/api/services/analytics_service.py`

- [ ] **Step 1: Create the service file**

Write `backend/api/services/analytics_service.py` with this complete content:

```python
"""
Analytics service — real-time aggregations from the calls + agents tables.
All functions accept org_id (required) and optional days/agent_id filters.
"""
from shared.database import get_db


def _date_filter(days: int | None, alias: str = "c") -> str:
    if days:
        return f"AND {alias}.created_at >= NOW() - INTERVAL '{days} days'"
    return ""


def _agent_filter(agent_id: str | None, alias: str = "c") -> tuple[str, list]:
    if agent_id:
        return f"AND {alias}.agent_id = %s", [agent_id]
    return "", []


def get_summary(org_id: str, days: int | None = 30, agent_id: str | None = None) -> dict:
    """8 stat cards for the top of the analytics screen."""
    df = _date_filter(days)
    af, params = _agent_filter(agent_id)
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute(
            f"""
            SELECT
                COUNT(*)                                                 AS total_calls,
                COUNT(*) FILTER (WHERE status = 'ended')                AS completed_calls,
                COUNT(*) FILTER (WHERE status = 'failed')               AS failed_calls,
                ROUND(AVG(duration_seconds) FILTER (
                    WHERE duration_seconds IS NOT NULL), 1)              AS avg_duration_seconds,
                ROUND(AVG(avg_response_latency_ms) FILTER (
                    WHERE avg_response_latency_ms IS NOT NULL))          AS avg_response_latency_ms,
                COALESCE(SUM(total_prompt_tokens), 0)                   AS total_prompt_tokens,
                COALESCE(SUM(total_completion_tokens), 0)               AS total_completion_tokens,
                COALESCE(SUM(total_tts_chars), 0)                       AS total_tts_chars,
                ROUND(AVG(call_turns_count) FILTER (
                    WHERE call_turns_count IS NOT NULL), 1)              AS avg_turns_per_call,
                COUNT(*) FILTER (WHERE recording_url IS NOT NULL)        AS calls_with_recording
            FROM calls c
            WHERE org_id = %s {df} {af}
            """,
            [org_id] + params,
        )
        row = dict(cur.fetchone())
    total = row["total_calls"] or 1
    row["completion_rate"] = round((row["completed_calls"] / total) * 100, 1)
    row["failure_rate"]    = round((row["failed_calls"]    / total) * 100, 1)
    return row


def get_calls_by_day(org_id: str, days: int = 14, agent_id: str | None = None) -> list[dict]:
    """Call volume per day — bar chart data."""
    af, params = _agent_filter(agent_id)
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute(
            f"""
            SELECT
                DATE(created_at)                                          AS date,
                COUNT(*)                                                  AS total,
                COUNT(*) FILTER (WHERE status = 'ended')                 AS ended,
                COUNT(*) FILTER (WHERE status = 'failed')                AS failed,
                COUNT(*) FILTER (WHERE status = 'active')                AS active
            FROM calls c
            WHERE org_id = %s
              AND created_at >= NOW() - INTERVAL '{days} days'
              {af}
            GROUP BY DATE(created_at)
            ORDER BY date ASC
            """,
            [org_id] + params,
        )
        rows = [dict(r) for r in cur.fetchall()]
    for r in rows:
        r["date"] = r["date"].isoformat()
    return rows


def get_latency_trend(org_id: str, days: int = 14, agent_id: str | None = None) -> list[dict]:
    """Average E2E and LLM latency per day — line chart."""
    af, params = _agent_filter(agent_id)
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute(
            f"""
            SELECT
                DATE(created_at)                                          AS date,
                ROUND(AVG(avg_response_latency_ms) FILTER (
                    WHERE avg_response_latency_ms IS NOT NULL))           AS avg_e2e_ms,
                ROUND(AVG(avg_llm_ttfb_ms) FILTER (
                    WHERE avg_llm_ttfb_ms IS NOT NULL))                   AS avg_llm_ms,
                ROUND(AVG(avg_tts_ttfb_ms) FILTER (
                    WHERE avg_tts_ttfb_ms IS NOT NULL))                   AS avg_tts_ms
            FROM calls c
            WHERE org_id = %s
              AND created_at >= NOW() - INTERVAL '{days} days'
              {af}
            GROUP BY DATE(created_at)
            ORDER BY date ASC
            """,
            [org_id] + params,
        )
        rows = [dict(r) for r in cur.fetchall()]
    for r in rows:
        r["date"] = r["date"].isoformat()
        r["avg_e2e_ms"] = int(r["avg_e2e_ms"]) if r["avg_e2e_ms"] else None
        r["avg_llm_ms"] = int(r["avg_llm_ms"]) if r["avg_llm_ms"] else None
        r["avg_tts_ms"] = int(r["avg_tts_ms"]) if r["avg_tts_ms"] else None
    return rows


def get_token_usage(org_id: str, days: int = 14, agent_id: str | None = None) -> list[dict]:
    """Prompt + completion tokens per day — stacked bar."""
    af, params = _agent_filter(agent_id)
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute(
            f"""
            SELECT
                DATE(created_at)                                          AS date,
                COALESCE(SUM(total_prompt_tokens), 0)                    AS prompt_tokens,
                COALESCE(SUM(total_completion_tokens), 0)                AS completion_tokens,
                COALESCE(SUM(total_tts_chars), 0)                        AS tts_chars
            FROM calls c
            WHERE org_id = %s
              AND created_at >= NOW() - INTERVAL '{days} days'
              {af}
            GROUP BY DATE(created_at)
            ORDER BY date ASC
            """,
            [org_id] + params,
        )
        rows = [dict(r) for r in cur.fetchall()]
    for r in rows:
        r["date"] = r["date"].isoformat()
        r["prompt_tokens"]     = int(r["prompt_tokens"])
        r["completion_tokens"] = int(r["completion_tokens"])
        r["tts_chars"]         = int(r["tts_chars"])
    return rows


def get_agent_breakdown(org_id: str, days: int | None = 30) -> list[dict]:
    """Calls + avg latency per agent — horizontal bar."""
    df = _date_filter(days)
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute(
            f"""
            SELECT
                a.id                                                       AS agent_id,
                a.name                                                     AS agent_name,
                a.engine_mode,
                COUNT(c.id)                                                AS call_count,
                ROUND(AVG(c.duration_seconds) FILTER (
                    WHERE c.duration_seconds IS NOT NULL), 1)              AS avg_duration_seconds,
                ROUND(AVG(c.avg_response_latency_ms) FILTER (
                    WHERE c.avg_response_latency_ms IS NOT NULL))          AS avg_latency_ms,
                ROUND(
                    COUNT(c.id) FILTER (WHERE c.status = 'ended') * 100.0
                    / NULLIF(COUNT(c.id), 0), 1
                )                                                          AS completion_rate
            FROM agents a
            LEFT JOIN calls c ON c.agent_id = a.id AND c.org_id = a.org_id {df}
            WHERE a.org_id = %s
            GROUP BY a.id, a.name, a.engine_mode
            ORDER BY call_count DESC
            LIMIT 10
            """,
            [org_id],
        )
        rows = [dict(r) for r in cur.fetchall()]
    for r in rows:
        r["agent_id"] = str(r["agent_id"])
        r["avg_latency_ms"]    = int(r["avg_latency_ms"])    if r["avg_latency_ms"] else None
        r["avg_duration_seconds"] = float(r["avg_duration_seconds"]) if r["avg_duration_seconds"] else None
    return rows


def get_duration_distribution(org_id: str, days: int | None = 30, agent_id: str | None = None) -> list[dict]:
    """Call duration histogram — 5 buckets."""
    df = _date_filter(days)
    af, params = _agent_filter(agent_id)
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute(
            f"""
            SELECT
                CASE
                    WHEN duration_seconds < 30  THEN '0–30s'
                    WHEN duration_seconds < 60  THEN '30–60s'
                    WHEN duration_seconds < 120 THEN '1–2 min'
                    WHEN duration_seconds < 300 THEN '2–5 min'
                    ELSE '5+ min'
                END AS bucket,
                COUNT(*) AS count
            FROM calls c
            WHERE org_id = %s
              AND duration_seconds IS NOT NULL
              {df} {af}
            GROUP BY bucket
            ORDER BY MIN(duration_seconds)
            """,
            [org_id] + params,
        )
        rows = [dict(r) for r in cur.fetchall()]
    # Ensure all 5 buckets always present
    buckets = ["0–30s", "30–60s", "1–2 min", "2–5 min", "5+ min"]
    counts  = {r["bucket"]: r["count"] for r in rows}
    return [{"bucket": b, "count": counts.get(b, 0)} for b in buckets]
```

- [ ] **Step 2: Verify the import works**

```python
# Run from backend directory with Python at C:\Users\USER\anaconda3\envs\backend\python.exe
import sys; sys.path.insert(0, 'C:/Users/USER/Desktop/VIT_PROJECT/smax/backend')
from api.services.analytics_service import get_summary, get_calls_by_day, get_latency_trend
from api.services.analytics_service import get_token_usage, get_agent_breakdown, get_duration_distribution
print("All 6 functions imported OK")
```

- [ ] **Step 3: Commit**

```bash
cd backend && git add api/services/analytics_service.py && git commit -m "feat: analytics_service — 6 SQL aggregation functions for analytics screen"
```

---

## Task 2: Backend analytics router — 6 endpoints

**Files:**
- Create: `backend/api/routers/analytics.py`
- Modify: `backend/api/main.py`

- [ ] **Step 1: Create the router file**

Write `backend/api/routers/analytics.py`:

```python
from fastapi import APIRouter, Depends, Query
from api.dependencies import require_admin
from api.services.analytics_service import (
    get_summary, get_calls_by_day, get_latency_trend,
    get_token_usage, get_agent_breakdown, get_duration_distribution,
)

router = APIRouter(prefix="/analytics", tags=["analytics"])


@router.get("/summary")
def analytics_summary(
    days: int = Query(30, ge=1, le=365),
    agent_id: str | None = Query(None),
    current_user: dict = Depends(require_admin),
):
    return get_summary(current_user["org_id"], days=days, agent_id=agent_id)


@router.get("/calls-by-day")
def analytics_calls_by_day(
    days: int = Query(14, ge=1, le=90),
    agent_id: str | None = Query(None),
    current_user: dict = Depends(require_admin),
):
    return get_calls_by_day(current_user["org_id"], days=days, agent_id=agent_id)


@router.get("/latency-trend")
def analytics_latency_trend(
    days: int = Query(14, ge=1, le=90),
    agent_id: str | None = Query(None),
    current_user: dict = Depends(require_admin),
):
    return get_latency_trend(current_user["org_id"], days=days, agent_id=agent_id)


@router.get("/token-usage")
def analytics_token_usage(
    days: int = Query(14, ge=1, le=90),
    agent_id: str | None = Query(None),
    current_user: dict = Depends(require_admin),
):
    return get_token_usage(current_user["org_id"], days=days, agent_id=agent_id)


@router.get("/agent-breakdown")
def analytics_agent_breakdown(
    days: int = Query(30, ge=1, le=365),
    current_user: dict = Depends(require_admin),
):
    return get_agent_breakdown(current_user["org_id"], days=days)


@router.get("/duration-distribution")
def analytics_duration_distribution(
    days: int = Query(30, ge=1, le=365),
    agent_id: str | None = Query(None),
    current_user: dict = Depends(require_admin),
):
    return get_duration_distribution(current_user["org_id"], days=days, agent_id=agent_id)
```

- [ ] **Step 2: Register the router in main.py**

Read `backend/api/main.py`. Add `analytics` to the import line and register the router:

Change:
```python
from api.routers import auth, org, keys, provider_keys, agents, skills, knowledge_bases, calls, ws, phone_numbers, webhooks, reports, telephony
```
To:
```python
from api.routers import auth, org, keys, provider_keys, agents, skills, knowledge_bases, calls, ws, phone_numbers, webhooks, reports, telephony, analytics
```

Add after `app.include_router(reports.router, prefix="/api/v1")`:
```python
app.include_router(analytics.router, prefix="/api/v1")
```

- [ ] **Step 3: Commit**

```bash
cd backend && git add api/routers/analytics.py api/main.py && git commit -m "feat: analytics router — 6 GET endpoints under /api/v1/analytics/*"
```

---

## Task 3: Frontend api.ts — types and methods

**Files:**
- Modify: `smax_frontend/lib/api.ts`

- [ ] **Step 1: Read lib/api.ts**

- [ ] **Step 2: Add 6 interfaces and api.analytics object**

At the end of the interfaces section (after the last export interface), add:

```typescript
// ── Analytics ─────────────────────────────────────────────────────────────────

export interface AnalyticsSummary {
  total_calls: number;
  completed_calls: number;
  failed_calls: number;
  avg_duration_seconds: number | null;
  avg_response_latency_ms: number | null;
  total_prompt_tokens: number;
  total_completion_tokens: number;
  total_tts_chars: number;
  avg_turns_per_call: number | null;
  calls_with_recording: number;
  completion_rate: number;
  failure_rate: number;
}

export interface CallsByDay {
  date: string;
  total: number;
  ended: number;
  failed: number;
  active: number;
}

export interface LatencyTrend {
  date: string;
  avg_e2e_ms: number | null;
  avg_llm_ms: number | null;
  avg_tts_ms: number | null;
}

export interface TokenUsageDay {
  date: string;
  prompt_tokens: number;
  completion_tokens: number;
  tts_chars: number;
}

export interface AgentBreakdown {
  agent_id: string;
  agent_name: string;
  engine_mode: string;
  call_count: number;
  avg_duration_seconds: number | null;
  avg_latency_ms: number | null;
  completion_rate: number | null;
}

export interface DurationBucket {
  bucket: string;
  count: number;
}
```

In the `api` object, add after the `traces` block:

```typescript
  analytics: {
    summary: (days = 30, agentId?: string) =>
      request<AnalyticsSummary>(`/analytics/summary?days=${days}${agentId ? `&agent_id=${agentId}` : ""}`),
    callsByDay: (days = 14, agentId?: string) =>
      request<CallsByDay[]>(`/analytics/calls-by-day?days=${days}${agentId ? `&agent_id=${agentId}` : ""}`),
    latencyTrend: (days = 14, agentId?: string) =>
      request<LatencyTrend[]>(`/analytics/latency-trend?days=${days}${agentId ? `&agent_id=${agentId}` : ""}`),
    tokenUsage: (days = 14, agentId?: string) =>
      request<TokenUsageDay[]>(`/analytics/token-usage?days=${days}${agentId ? `&agent_id=${agentId}` : ""}`),
    agentBreakdown: (days = 30) =>
      request<AgentBreakdown[]>(`/analytics/agent-breakdown?days=${days}`),
    durationDistribution: (days = 30, agentId?: string) =>
      request<DurationBucket[]>(`/analytics/duration-distribution?days=${days}${agentId ? `&agent_id=${agentId}` : ""}`),
  },
```

- [ ] **Step 3: TypeScript check**

Run: `cd smax_frontend && npx tsc --noEmit`
Expected: 0 errors.

- [ ] **Step 4: Commit**

```bash
cd smax_frontend && git add lib/api.ts && git commit -m "feat: add 6 analytics TypeScript interfaces and api.analytics.* methods"
```

---

## Task 4: Frontend — rewrite reports page with real analytics

**Files:**
- Rewrite: `smax_frontend/app/dashboard/reports/page.tsx`

- [ ] **Step 1: Read the current file to understand existing imports**

- [ ] **Step 2: Write the complete new file**

Replace the entire content of `smax_frontend/app/dashboard/reports/page.tsx` with:

```tsx
"use client";

import { useEffect, useState, useCallback } from "react";
import { toast } from "sonner";
import {
  api,
  type AgentResponse,
  type AnalyticsSummary,
  type CallsByDay,
  type LatencyTrend,
  type TokenUsageDay,
  type AgentBreakdown,
  type DurationBucket,
} from "@/lib/api";
import {
  BarChart, Bar, XAxis, YAxis, Tooltip, ResponsiveContainer,
  CartesianGrid, LineChart, Line, PieChart, Pie, Cell,
  Legend,
} from "recharts";
import { Loader2, RefreshCw } from "lucide-react";

// ── Helpers ───────────────────────────────────────────────────────────────────

function fmtMs(ms: number | null): string {
  if (ms == null) return "—";
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)}s` : `${Math.round(ms)}ms`;
}

function fmtK(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1_000)     return `${(n / 1_000).toFixed(1)}k`;
  return String(n);
}

function fmtDate(iso: string): string {
  return new Date(iso).toLocaleDateString("en-IN", { day: "2-digit", month: "short" });
}

// ── Chart theme ───────────────────────────────────────────────────────────────

const CHART_STYLE = {
  backgroundColor: "#1A1A1A",
  border: "1px solid rgba(255,255,255,0.06)",
  borderRadius: 8,
  fontSize: 11,
  color: "#A0A0A0",
};

const AXIS_STYLE = { fontSize: 10, fill: "#525252" };
const GRID_STYLE = { stroke: "rgba(255,255,255,0.05)" };
const TOOLTIP_STYLE = {
  contentStyle: { background: "#1A1A1A", border: "1px solid rgba(255,255,255,0.1)", borderRadius: 8, fontSize: 11 },
  labelStyle: { color: "#A0A0A0" },
};

// ── Stat card ─────────────────────────────────────────────────────────────────

function StatCard({ label, value, sub, color = "#FFFFFF" }: {
  label: string; value: string; sub?: string; color?: string;
}) {
  return (
    <div className="flex flex-col justify-between rounded-xl px-4 py-3"
      style={{ backgroundColor: "#1A1A1A", border: "1px solid rgba(255,255,255,0.08)", minHeight: 72 }}>
      <p className="text-[10px] uppercase tracking-widest" style={{ color: "#525252" }}>{label}</p>
      <div>
        <p className="text-xl font-bold leading-none mt-1" style={{ color }}>{value}</p>
        {sub && <p className="text-[10px] mt-0.5" style={{ color: "#525252" }}>{sub}</p>}
      </div>
    </div>
  );
}

// ── Chart card ────────────────────────────────────────────────────────────────

function ChartCard({ title, children, className = "" }: {
  title: string; children: React.ReactNode; className?: string;
}) {
  return (
    <div className={`rounded-xl p-4 ${className}`}
      style={{ backgroundColor: "#111111", border: "1px solid rgba(255,255,255,0.08)" }}>
      <p className="text-[10px] font-semibold uppercase tracking-widest mb-4" style={{ color: "#525252" }}>
        {title}
      </p>
      {children}
    </div>
  );
}

// ── Main page ─────────────────────────────────────────────────────────────────

const PERIOD_OPTIONS = [
  { label: "Last 7 days",  value: 7  },
  { label: "Last 14 days", value: 14 },
  { label: "Last 30 days", value: 30 },
  { label: "All time",     value: 365 },
];

export default function ReportsPage() {
  const [days, setDays]           = useState(30);
  const [agentId, setAgentId]     = useState<string | undefined>(undefined);
  const [agents, setAgents]       = useState<AgentResponse[]>([]);
  const [loading, setLoading]     = useState(true);

  const [summary, setSummary]     = useState<AnalyticsSummary | null>(null);
  const [byDay, setByDay]         = useState<CallsByDay[]>([]);
  const [latency, setLatency]     = useState<LatencyTrend[]>([]);
  const [tokens, setTokens]       = useState<TokenUsageDay[]>([]);
  const [agentBk, setAgentBk]     = useState<AgentBreakdown[]>([]);
  const [duration, setDuration]   = useState<DurationBucket[]>([]);

  const loadAll = useCallback(() => {
    setLoading(true);
    Promise.all([
      api.analytics.summary(days, agentId),
      api.analytics.callsByDay(Math.min(days, 30), agentId),
      api.analytics.latencyTrend(Math.min(days, 30), agentId),
      api.analytics.tokenUsage(Math.min(days, 30), agentId),
      api.analytics.agentBreakdown(days),
      api.analytics.durationDistribution(days, agentId),
      api.agents.list(),
    ])
      .then(([s, b, l, t, a, d, ag]) => {
        setSummary(s); setByDay(b); setLatency(l);
        setTokens(t); setAgentBk(a); setDuration(d);
        setAgents(ag);
      })
      .catch((e: Error) => toast.error(e.message))
      .finally(() => setLoading(false));
  }, [days, agentId]);

  useEffect(() => { loadAll(); }, [loadAll]);

  // Status breakdown for donut
  const statusData = summary ? [
    { name: "Completed", value: summary.completed_calls,                                      fill: "#1DB884" },
    { name: "Failed",    value: summary.failed_calls,                                         fill: "#E24B4A" },
    { name: "Other",     value: summary.total_calls - summary.completed_calls - summary.failed_calls, fill: "#525252" },
  ].filter(d => d.value > 0) : [];

  return (
    <div style={{ backgroundColor: "#000000", minHeight: "100vh" }}>

      {/* Topbar */}
      <div className="flex items-center justify-between px-5 py-3 sticky top-0 z-10"
        style={{ backgroundColor: "#111111", borderBottom: "1px solid rgba(255,255,255,0.08)" }}>
        <div>
          <p className="text-sm font-bold" style={{ color: "#FFFFFF" }}>Reports</p>
          <p className="text-[11px]" style={{ color: "#767676" }}>Voice call analytics</p>
        </div>
        <div className="flex items-center gap-2">
          {/* Period filter */}
          <select value={days} onChange={e => setDays(Number(e.target.value))}
            className="px-3 py-1.5 rounded-lg text-xs outline-none"
            style={{ backgroundColor: "rgba(255,255,255,0.05)", border: "1px solid rgba(255,255,255,0.1)", color: "#A0A0A0" }}>
            {PERIOD_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
          </select>
          {/* Agent filter */}
          <select value={agentId ?? ""} onChange={e => setAgentId(e.target.value || undefined)}
            className="px-3 py-1.5 rounded-lg text-xs outline-none"
            style={{ backgroundColor: "rgba(255,255,255,0.05)", border: "1px solid rgba(255,255,255,0.1)", color: "#A0A0A0" }}>
            <option value="">All agents</option>
            {agents.map(a => <option key={a.id} value={a.id}>{a.name}</option>)}
          </select>
          <button onClick={loadAll}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs transition-colors hover:bg-white/5"
            style={{ border: "1px solid rgba(255,255,255,0.1)", color: "#A0A0A0" }}>
            <RefreshCw className="h-3.5 w-3.5" />Refresh
          </button>
        </div>
      </div>

      {loading ? (
        <div className="flex justify-center py-32">
          <Loader2 className="h-6 w-6 animate-spin" style={{ color: "#525252" }} />
        </div>
      ) : (
        <div className="p-5 space-y-5">

          {/* ── Stat strip ── */}
          <div className="grid grid-cols-4 gap-3 md:grid-cols-8">
            <StatCard label="Total Calls"     value={String(summary?.total_calls ?? 0)} />
            <StatCard label="Completed"       value={`${summary?.completion_rate ?? 0}%`} color="#1DB884" />
            <StatCard label="Failed"          value={`${summary?.failure_rate ?? 0}%`}   color={summary?.failure_rate ? "#E24B4A" : "#525252"} />
            <StatCard label="Avg Duration"    value={summary?.avg_duration_seconds ? `${Math.round(summary.avg_duration_seconds)}s` : "—"} />
            <StatCard label="Avg Latency"     value={fmtMs(summary?.avg_response_latency_ms ?? null)} color="#378ADD" />
            <StatCard label="Total Tokens"    value={fmtK((summary?.total_prompt_tokens ?? 0) + (summary?.total_completion_tokens ?? 0))} color="#C47DE5" />
            <StatCard label="TTS Chars"       value={fmtK(summary?.total_tts_chars ?? 0)} color="#1DB884" />
            <StatCard label="Avg Turns"       value={summary?.avg_turns_per_call ? `${summary.avg_turns_per_call}` : "—"} />
          </div>

          {/* ── Row 1: Call Volume + Status Donut ── */}
          <div className="grid grid-cols-3 gap-4">
            <ChartCard title={`Call Volume — Last ${Math.min(days, 30)} days`} className="col-span-2">
              <ResponsiveContainer width="100%" height={200}>
                <BarChart data={byDay} margin={{ top: 4, right: 4, bottom: 0, left: -20 }}>
                  <CartesianGrid strokeDasharray="3 3" {...GRID_STYLE} />
                  <XAxis dataKey="date" tickFormatter={fmtDate} tick={AXIS_STYLE} />
                  <YAxis tick={AXIS_STYLE} />
                  <Tooltip {...TOOLTIP_STYLE} />
                  <Legend iconSize={8} wrapperStyle={{ fontSize: 10, color: "#767676" }} />
                  <Bar dataKey="ended"  name="Ended"  stackId="a" fill="#1DB884" radius={[0,0,0,0]} />
                  <Bar dataKey="failed" name="Failed" stackId="a" fill="#E24B4A" radius={[0,0,0,0]} />
                  <Bar dataKey="active" name="Active" stackId="a" fill="#C47DE5" radius={[3,3,0,0]} />
                </BarChart>
              </ResponsiveContainer>
            </ChartCard>

            <ChartCard title="Status Breakdown">
              <ResponsiveContainer width="100%" height={200}>
                <PieChart>
                  <Pie data={statusData} dataKey="value" nameKey="name"
                    cx="50%" cy="50%" innerRadius={55} outerRadius={80} paddingAngle={2}>
                    {statusData.map((entry, i) => <Cell key={i} fill={entry.fill} />)}
                  </Pie>
                  <Legend iconSize={8} wrapperStyle={{ fontSize: 10, color: "#767676" }} />
                  <Tooltip {...TOOLTIP_STYLE} />
                </PieChart>
              </ResponsiveContainer>
            </ChartCard>
          </div>

          {/* ── Row 2: Latency Trend ── */}
          <ChartCard title={`Avg Response Latency Trend — Last ${Math.min(days, 30)} days`}>
            <ResponsiveContainer width="100%" height={180}>
              <LineChart data={latency} margin={{ top: 4, right: 16, bottom: 0, left: -20 }}>
                <CartesianGrid strokeDasharray="3 3" {...GRID_STYLE} />
                <XAxis dataKey="date" tickFormatter={fmtDate} tick={AXIS_STYLE} />
                <YAxis tick={AXIS_STYLE} tickFormatter={v => `${v}ms`} />
                <Tooltip {...TOOLTIP_STYLE} formatter={(v: number) => [`${v}ms`]} />
                <Legend iconSize={8} wrapperStyle={{ fontSize: 10, color: "#767676" }} />
                <Line type="monotone" dataKey="avg_e2e_ms" name="E2E" stroke="#E24B4A"    strokeWidth={2} dot={false} connectNulls />
                <Line type="monotone" dataKey="avg_llm_ms" name="LLM" stroke="#378ADD"    strokeWidth={2} dot={false} connectNulls />
                <Line type="monotone" dataKey="avg_tts_ms" name="TTS" stroke="#1DB884"    strokeWidth={2} dot={false} connectNulls />
              </LineChart>
            </ResponsiveContainer>
          </ChartCard>

          {/* ── Row 3: Token Usage + Agent Breakdown ── */}
          <div className="grid grid-cols-2 gap-4">
            <ChartCard title={`Token Usage / Day — Last ${Math.min(days, 30)} days`}>
              <ResponsiveContainer width="100%" height={200}>
                <BarChart data={tokens} margin={{ top: 4, right: 4, bottom: 0, left: -20 }}>
                  <CartesianGrid strokeDasharray="3 3" {...GRID_STYLE} />
                  <XAxis dataKey="date" tickFormatter={fmtDate} tick={AXIS_STYLE} />
                  <YAxis tick={AXIS_STYLE} tickFormatter={v => fmtK(v)} />
                  <Tooltip {...TOOLTIP_STYLE} formatter={(v: number) => [fmtK(v)]} />
                  <Legend iconSize={8} wrapperStyle={{ fontSize: 10, color: "#767676" }} />
                  <Bar dataKey="prompt_tokens"     name="Prompt"     stackId="t" fill="#C47DE5" />
                  <Bar dataKey="completion_tokens" name="Completion" stackId="t" fill="#378ADD" radius={[3,3,0,0]} />
                </BarChart>
              </ResponsiveContainer>
            </ChartCard>

            <ChartCard title="Calls by Agent">
              <ResponsiveContainer width="100%" height={200}>
                <BarChart data={agentBk} layout="vertical" margin={{ top: 4, right: 16, bottom: 0, left: 4 }}>
                  <XAxis type="number" tick={AXIS_STYLE} />
                  <YAxis type="category" dataKey="agent_name" tick={AXIS_STYLE} width={70} />
                  <Tooltip {...TOOLTIP_STYLE} />
                  <Bar dataKey="call_count" name="Calls" radius={[0,3,3,0]}
                    fill="#C47DE5"
                    label={{ position: "right", fontSize: 10, fill: "#767676" }} />
                </BarChart>
              </ResponsiveContainer>
            </ChartCard>
          </div>

          {/* ── Row 4: Duration Distribution + Agent Table ── */}
          <div className="grid grid-cols-2 gap-4">
            <ChartCard title="Call Duration Distribution">
              <ResponsiveContainer width="100%" height={180}>
                <BarChart data={duration} margin={{ top: 4, right: 4, bottom: 0, left: -20 }}>
                  <CartesianGrid strokeDasharray="3 3" {...GRID_STYLE} />
                  <XAxis dataKey="bucket" tick={AXIS_STYLE} />
                  <YAxis tick={AXIS_STYLE} />
                  <Tooltip {...TOOLTIP_STYLE} />
                  <Bar dataKey="count" name="Calls" fill="#EF9F27" radius={[3,3,0,0]} />
                </BarChart>
              </ResponsiveContainer>
            </ChartCard>

            <ChartCard title="Agent Performance Table">
              <div className="overflow-hidden rounded-lg" style={{ border: "1px solid rgba(255,255,255,0.06)" }}>
                <table className="w-full text-xs">
                  <thead>
                    <tr style={{ backgroundColor: "#0A0A0A" }}>
                      {["Agent", "Mode", "Calls", "Avg Latency", "Completion"].map(h => (
                        <th key={h} className="px-3 py-2 text-left font-semibold uppercase tracking-widest"
                          style={{ color: "#525252", fontSize: 9 }}>{h}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {agentBk.map((a, i) => (
                      <tr key={a.agent_id}
                        style={{ borderTop: i > 0 ? "1px solid rgba(255,255,255,0.05)" : "none" }}>
                        <td className="px-3 py-2 font-semibold" style={{ color: "#FFFFFF" }}>{a.agent_name}</td>
                        <td className="px-3 py-2">
                          <span className="px-1.5 py-0.5 rounded text-[9px] font-semibold"
                            style={{
                              backgroundColor: a.engine_mode === "realtime" ? "rgba(29,184,132,0.12)" : "rgba(196,125,229,0.12)",
                              color: a.engine_mode === "realtime" ? "#1DB884" : "#C47DE5",
                            }}>
                            {a.engine_mode === "realtime" ? "RT" : "PL"}
                          </span>
                        </td>
                        <td className="px-3 py-2 tabular-nums" style={{ color: "#A0A0A0" }}>{a.call_count}</td>
                        <td className="px-3 py-2 tabular-nums font-mono"
                          style={{ color: a.avg_latency_ms && a.avg_latency_ms >= 1200 ? "#E24B4A" : a.avg_latency_ms && a.avg_latency_ms >= 500 ? "#EF9F27" : "#1DB884" }}>
                          {a.avg_latency_ms ? fmtMs(a.avg_latency_ms) : "—"}
                        </td>
                        <td className="px-3 py-2 tabular-nums"
                          style={{ color: (a.completion_rate ?? 0) >= 90 ? "#1DB884" : (a.completion_rate ?? 0) >= 70 ? "#EF9F27" : "#E24B4A" }}>
                          {a.completion_rate != null ? `${a.completion_rate}%` : "—"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </ChartCard>
          </div>

        </div>
      )}
    </div>
  );
}
```

- [ ] **Step 3: TypeScript check**

Run: `cd smax_frontend && npx tsc --noEmit`
Expected: 0 errors. Fix any type errors before committing.

- [ ] **Step 4: Commit**

```bash
cd smax_frontend && git add app/dashboard/reports/page.tsx && git commit -m "feat: real analytics screen — 8 stat cards, 6 charts, agent performance table, period+agent filters"
```

---

## Self-Review

### Spec Coverage

| Chart / metric | Task that delivers it |
|---|---|
| 8 stat cards (total, completed%, failed%, avg duration, avg latency, tokens, TTS chars, avg turns) | Tasks 1 + 4 |
| Call Volume per day (stacked bar: ended/failed/active) | Tasks 1 + 4 |
| Status breakdown donut | Tasks 1 + 4 (uses summary data, no extra endpoint) |
| Avg Response Latency trend (line: E2E, LLM, TTS) | Tasks 1 + 4 |
| Token Usage per day (stacked bar: prompt+completion) | Tasks 1 + 4 |
| Calls by Agent (horizontal bar) | Tasks 1 + 4 |
| Call Duration Distribution (histogram) | Tasks 1 + 4 |
| Agent Performance Table (name, mode, calls, latency, completion%) | Tasks 1 + 4 |
| Period filter (7/14/30/365 days) | Task 4 (`days` state) |
| Agent filter (All / specific agent) | Task 4 (`agentId` state) |
| No migrations needed | ✅ uses existing schema |

### Placeholder Scan
All 6 service functions have complete SQL. All 6 TypeScript interfaces have all fields. The page component loads all 6 endpoints in parallel with `Promise.all`. No TBDs.

### Type Consistency
- `AnalyticsSummary.completion_rate: number` → used as `${summary.completion_rate}%` in Task 4. ✅
- `AgentBreakdown.avg_latency_ms: number | null` → guarded with `a.avg_latency_ms ?` in table. ✅
- `api.analytics.summary(days, agentId)` returns `AnalyticsSummary` → `setSummary(s)` typed correctly. ✅
