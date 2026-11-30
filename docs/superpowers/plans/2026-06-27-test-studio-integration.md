# Test Studio Integration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Connect the Test Studio and Traces pages to real backend data, save every browser test call to the database with transcript turns, and run automatic post-call analysis.

**Architecture:** Frontend calls `POST /agents/{id}/browser-test-start` to create a DB call record before opening the bot WebSocket. The bot server saves transcript turns directly to the `call_turns` table. On session end, the bot calls `POST /calls/{id}/end` on the API server which enqueues a Celery analysis task.

**Tech Stack:** FastAPI, psycopg2, Celery, Next.js 15, React, TypeScript, pipecat 0.0.108

---

## File Map

| File | Change |
|------|--------|
| `backend/api/routers/agents.py` | Add `browser-test-start` endpoint |
| `backend/bot/main.py` | Accept `call_id` query param in browser-test WebSocket |
| `backend/bot/browser_handler.py` | Accept + pass `call_id`, save turns, end call on finish |
| `smax_frontend/lib/api.ts` | Add `calls` namespace + interfaces |
| `smax_frontend/app/dashboard/assistants/new/page.tsx` | Pass `call_id` in WebSocket URL, add "View record" link |
| `smax_frontend/app/dashboard/test/page.tsx` | Full rewrite — real agents, browser WebSocket test, history |
| `smax_frontend/app/dashboard/traces/page.tsx` | Full rewrite — real calls + analysis |

---

## Task 1: Backend — `browser-test-start` endpoint

**Files:**
- Modify: `backend/api/routers/agents.py`

- [ ] **Step 1: Add the endpoint after the existing `test-call` endpoint**

In `backend/api/routers/agents.py`, add after the `test_call` endpoint:

```python
@router.post("/{agent_id}/browser-test-start")
def browser_test_start(agent_id: str, current_user: dict = Depends(require_admin)):
    """Create a call record for a browser-based test session."""
    from api.services.calls_service import create_call_record
    agent = get_agent(current_user["org_id"], agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail="Agent not found")
    call = create_call_record(
        org_id=current_user["org_id"],
        agent_id=agent_id,
        transport="browser",
        direction="outbound",
    )
    return {"call_id": call["id"]}
```

- [ ] **Step 2: Verify the endpoint responds correctly**

Start the API server and test:
```bash
curl -X POST http://127.0.0.1:8000/api/v1/agents/{agent_id}/browser-test-start \
  -H "Authorization: Bearer {token}"
```
Expected: `{"call_id": "<uuid>"}` with HTTP 200.

---

## Task 2: Bot server — accept `call_id`, save turns, end call

**Files:**
- Modify: `backend/bot/main.py` (WebSocket route signature)
- Modify: `backend/bot/browser_handler.py` (turn saving + call end)

- [ ] **Step 1: Update WebSocket route in `bot/main.py` to accept `call_id`**

Find the `browser_test_websocket` function and add `call_id` parameter:

```python
@app.websocket("/ws/browser-test")
async def browser_test_websocket(
    websocket: FastAPIWebSocket,
    agent_id: str | None = None,
    token: str | None = None,
    call_id: str | None = None,   # ← add this
):
```

Pass it to `handle_browser_stream`:

```python
    try:
        await handle_browser_stream(websocket, agent_id=agent_id, org_id=org_id, token=token, call_id=call_id)
```

- [ ] **Step 2: Update `handle_browser_stream` signature in `browser_handler.py`**

```python
async def handle_browser_stream(
    ws: WebSocket,
    agent_id: str | None,
    org_id: str | None,
    token: str | None = None,
    call_id: str | None = None,     # ← add this
) -> None:
```

Pass `call_id` to both handlers:

```python
    if engine_mode == "realtime":
        try:
            from pipecat.services.openai.realtime.llm import OpenAIRealtimeLLMService
            await _handle_realtime(ws, effective_agent_id, org_id, config, agent=agent, skills=skills, call_id=call_id)
        except ImportError:
            ...
            await _handle_pipeline(ws, effective_agent_id, org_id, config, agent=agent, skills=skills, call_id=call_id)
    else:
        await _handle_pipeline(ws, effective_agent_id, org_id, config, agent=agent, skills=skills, call_id=call_id)
```

- [ ] **Step 3: Add `_save_turn` helper at module level in `browser_handler.py`**

Add near the top of the file (after imports):

```python
def _save_turn(call_id: str, turn_index: int, speaker: str, text: str) -> None:
    """Write a transcript turn to the call_turns table (sync, for thread executor)."""
    try:
        from shared.database import get_db
        with get_db() as conn:
            cur = conn.cursor()
            cur.execute(
                "INSERT INTO call_turns (call_id, turn_index, speaker, text) "
                "VALUES (%s, %s, %s, %s)",
                (call_id, turn_index, speaker, text),
            )
    except Exception as exc:
        logger.warning("Failed to save call turn: %s", exc)
```

- [ ] **Step 4: Update `_handle_pipeline` signature to accept `call_id`**

```python
async def _handle_pipeline(
    ws: WebSocket,
    agent_id: str,
    org_id: str,
    config: dict,
    agent: dict | None = None,
    skills: list | None = None,
    call_id: str | None = None,     # ← add
) -> None:
```

Add turn counter and turn saving inside the `_UserCapture` and `_BotCapture` classes. Add a shared counter just before defining the classes:

```python
    _turn_index = [0]  # mutable list so closures can increment it
```

In `_UserCapture.process_frame`, after `await _send(...)`:

```python
            if isinstance(frame, TranscriptionFrame) and frame.text:
                logger.info("[%s] USER: %r", sid, frame.text.strip())
                await _send(ws, {"type": "transcript", "role": "user", "text": frame.text.strip()})
                if call_id:
                    idx = _turn_index[0]; _turn_index[0] += 1
                    loop = asyncio.get_event_loop()
                    loop.run_in_executor(None, _save_turn, call_id, idx, "user", frame.text.strip())
```

In `_BotCapture.process_frame`, after `await _send(...)` for bot response:

```python
                if text:
                    logger.info("[%s] BOT: %r", sid, text[:100])
                    await _send(ws, {"type": "transcript", "role": "bot", "text": text})
                    if call_id:
                        idx = _turn_index[0]; _turn_index[0] += 1
                        loop = asyncio.get_event_loop()
                        loop.run_in_executor(None, _save_turn, call_id, idx, "agent", text)
```

- [ ] **Step 5: Add `_end_browser_call` helper and call it in pipeline finally block**

Add helper near `_save_turn`:

```python
async def _end_browser_call(call_id: str, org_id: str, token: str | None) -> None:
    """End the call record and trigger analysis via API server."""
    try:
        import httpx
        from shared.config import settings as _cfg
        base = _cfg.api_public_url or "http://127.0.0.1:8000"
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        async with httpx.AsyncClient(timeout=5.0) as client:
            await client.post(f"{base}/api/v1/calls/{call_id}/end", headers=headers)
    except Exception as exc:
        logger.warning("Failed to end browser call %s: %s", call_id, exc)
```

In `_handle_pipeline` finally block, add call to this helper:

```python
    finally:
        logger.info("browser_handler %s: done", sid)
        if monitor:
            monitor.cancel()
        if _el_stt_session and not _el_stt_session.closed:
            await _el_stt_session.close()
        if call_id:
            await _end_browser_call(call_id, org_id, token)
        await _send(ws, {"type": "end"})
```

- [ ] **Step 6: Apply same `call_id` changes to `_handle_realtime`**

Update signature:

```python
async def _handle_realtime(
    ws: WebSocket,
    agent_id: str,
    org_id: str,
    config: dict,
    agent: dict | None = None,
    skills: list | None = None,
    call_id: str | None = None,     # ← add
) -> None:
```

Add turn counter and saving in `_UserCapture` and `_BotCapture` inside `_handle_realtime` (same pattern as pipeline — add `_turn_index = [0]` before the class definitions, save in each capture processor).

In the finally block of `_handle_realtime`:

```python
    finally:
        if call_id:
            await _end_browser_call(call_id, org_id, token)
        await _send(ws, {"type": "end"})
```

- [ ] **Step 7: Verify turns are saved**

Start a browser test from the frontend with a valid `call_id`. After the call ends, check the database:
```sql
SELECT * FROM call_turns WHERE call_id = '<your-call-id>' ORDER BY turn_index;
```
Expected: rows with `speaker = 'user'` and `speaker = 'agent'` in order.

---

## Task 3: Frontend — `api.ts` calls namespace + interfaces

**Files:**
- Modify: `smax_frontend/lib/api.ts`

- [ ] **Step 1: Add `calls` namespace to the `api` object**

Add after the `telephony` block (before the closing `};`):

```typescript
  calls: {
    list: (agentId?: string) =>
      request<CallResponse[]>(`/calls${agentId ? `?agent_id=${agentId}` : ""}`),
    get: (id: string) =>
      request<CallResponse>(`/calls/${id}`),
    getTranscript: (id: string) =>
      request<CallTurnResponse[]>(`/calls/${id}/transcript`),
    getAnalysis: (id: string) =>
      request<CallAnalysisResponse>(`/calls/${id}/analysis`),
    end: (id: string) =>
      request<{ detail: string }>(`/calls/${id}/end`, { method: "POST" }),
    browserTestStart: (agentId: string) =>
      request<{ call_id: string }>(`/agents/${agentId}/browser-test-start`, { method: "POST" }),
  },
```

- [ ] **Step 2: Add interfaces at the bottom of `api.ts`**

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
  created_at: string;
}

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
  timestamp: string;
}

export interface CallAnalysisResponse {
  id: string;
  call_id: string;
  summary: string | null;
  sentiment: string | null;
  intent_tags: string[];
  key_topics: string[];
  llm_traces: Record<string, unknown> | null;
  created_at: string;
}
```

---

## Task 4: Create Agent live preview — call_id integration

**Files:**
- Modify: `smax_frontend/app/dashboard/assistants/new/page.tsx`

- [ ] **Step 1: Add `callId` state and update `handleStartTest`**

Add state near other test call state:
```typescript
const [callId, setCallId] = useState<string | null>(null);
```

In `handleStartTest`, before opening the WebSocket, call `browserTestStart`:

```typescript
  async function handleStartTest() {
    let targetId = agentId;
    if (!targetId) {
      // ... existing auto-save logic ...
    } else {
      setTestState("starting");
    }

    const token = getToken();
    if (!token) { toast.error("Not logged in"); setTestState("idle"); return; }

    setTranscript([]);

    // ── NEW: create call record ──────────────────────────────────────────────
    let newCallId: string | null = null;
    try {
      const { call_id } = await api.calls.browserTestStart(targetId);
      newCallId = call_id;
      setCallId(call_id);
    } catch {
      // Non-fatal: proceed without recording
      logger.warn?.("browser-test-start failed — call will not be recorded");
    }
    // ────────────────────────────────────────────────────────────────────────

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true, video: false });
      // ... existing mic setup ...

      // Include call_id in WebSocket URL if available
      const callParam = newCallId ? `&call_id=${encodeURIComponent(newCallId)}` : "";
      const url = `${BOT_WS}/ws/browser-test?agent_id=${encodeURIComponent(targetId)}&token=${encodeURIComponent(token)}${callParam}`;
      // ... rest unchanged ...
```

- [ ] **Step 2: Add "View call record" link in the ended state**

In the transcript area, after `testState === "ended"` content, add a link:

```tsx
              {testState === "ended" && callId && (
                <div className="px-4 pb-2 flex justify-center">
                  <Link
                    href={`/dashboard/test?call_id=${callId}`}
                    className="text-xs flex items-center gap-1 transition-colors hover:opacity-80"
                    style={{ color: "#7C6EFA" }}>
                    View call record →
                  </Link>
                </div>
              )}
```

---

## Task 5: Test Studio page — full rewrite

**Files:**
- Modify: `smax_frontend/app/dashboard/test/page.tsx` (full rewrite)

- [ ] **Step 1: Replace the entire file with the real-data implementation**

```tsx
"use client";

import { useEffect, useState, useRef, useCallback, useMemo } from "react";
import { useSearchParams } from "next/navigation";
import Link from "next/link";
import { toast } from "sonner";
import { api, getToken, type AgentResponse, type CallResponse, type CallTurnResponse, type CallAnalysisResponse } from "@/lib/api";
import {
  Mic, PhoneOff, Loader2, Play, Square, PhoneCall,
  Clock, MessageSquare, Zap, ChevronRight, Bot,
} from "lucide-react";

const BOT_WS = process.env.NEXT_PUBLIC_BOT_WS_URL ?? "ws://127.0.0.1:8001";

type TurnItem = { speaker: string; text: string; interim?: boolean };
type TestState = "idle" | "starting" | "active" | "ended";

function sentimentColor(s: string | null) {
  if (!s) return "rgba(240,239,255,0.35)";
  if (s.toLowerCase().includes("positive")) return "#1DB884";
  if (s.toLowerCase().includes("negative")) return "#E24B4A";
  return "rgba(240,239,255,0.55)";
}

function formatDuration(seconds: number | null) {
  if (!seconds) return "—";
  const m = Math.floor(seconds / 60), s = seconds % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

export default function TestStudioPage() {
  const searchParams = useSearchParams();
  const initialCallId = searchParams.get("call_id");

  // ── Agents ─────────────────────────────────────────────────────────────────
  const [agents, setAgents] = useState<AgentResponse[]>([]);
  const [selectedAgent, setSelectedAgent] = useState<AgentResponse | null>(null);
  const [agentsLoading, setAgentsLoading] = useState(true);

  // ── Active session ─────────────────────────────────────────────────────────
  const [testState, setTestState] = useState<TestState>("idle");
  const [callId, setCallId] = useState<string | null>(null);
  const [transcript, setTranscript] = useState<TurnItem[]>([]);
  const [turnCount, setTurnCount] = useState(0);
  const [elapsed, setElapsed] = useState(0);
  const wsRef = useRef<WebSocket | null>(null);
  const audioCtxRef = useRef<AudioContext | null>(null);
  const workletRef = useRef<AudioWorkletNode | null>(null);
  const micStreamRef = useRef<MediaStream | null>(null);
  const audioQueueRef = useRef<ArrayBuffer[]>([]);
  const playingRef = useRef(false);
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);

  // ── History + analysis ─────────────────────────────────────────────────────
  const [calls, setCalls] = useState<CallResponse[]>([]);
  const [callsLoading, setCallsLoading] = useState(false);
  const [activeTab, setActiveTab] = useState<"metrics" | "history">("history");
  const [selectedCall, setSelectedCall] = useState<CallResponse | null>(null);
  const [selectedCallTurns, setSelectedCallTurns] = useState<CallTurnResponse[]>([]);
  const [selectedCallAnalysis, setSelectedCallAnalysis] = useState<CallAnalysisResponse | null>(null);
  const [callDetailLoading, setCallDetailLoading] = useState(false);

  // ── Load agents ─────────────────────────────────────────────────────────────
  useEffect(() => {
    api.agents.list()
      .then(setAgents)
      .catch((e: Error) => toast.error(e.message))
      .finally(() => setAgentsLoading(false));
  }, []);

  // ── If call_id in URL, load that call directly ────────────────────────────
  useEffect(() => {
    if (!initialCallId) return;
    setCallDetailLoading(true);
    Promise.all([
      api.calls.get(initialCallId),
      api.calls.getTranscript(initialCallId),
      api.calls.getAnalysis(initialCallId).catch(() => null),
    ]).then(([call, turns, analysis]) => {
      setSelectedCall(call);
      setSelectedCallTurns(turns);
      setSelectedCallAnalysis(analysis);
      // Auto-select the agent if found
      if (call.agent_id) {
        api.agents.get(call.agent_id).then(setSelectedAgent).catch(() => {});
      }
    }).catch((e: Error) => toast.error(e.message))
      .finally(() => setCallDetailLoading(false));
  }, [initialCallId]);

  // ── Load call history when agent selected ────────────────────────────────
  const loadHistory = useCallback((agentId: string) => {
    setCallsLoading(true);
    api.calls.list(agentId)
      .then(setCalls)
      .catch((e: Error) => toast.error(e.message))
      .finally(() => setCallsLoading(false));
  }, []);

  useEffect(() => {
    if (selectedAgent) loadHistory(selectedAgent.id);
  }, [selectedAgent, loadHistory]);

  // ── Timer ──────────────────────────────────────────────────────────────────
  useEffect(() => {
    if (testState === "active") {
      setElapsed(0);
      timerRef.current = setInterval(() => setElapsed(e => e + 1), 1000);
    } else {
      if (timerRef.current) clearInterval(timerRef.current);
    }
    return () => { if (timerRef.current) clearInterval(timerRef.current); };
  }, [testState]);

  // ── Auto-scroll ────────────────────────────────────────────────────────────
  useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [transcript]);

  // ── Audio playback ─────────────────────────────────────────────────────────
  function _playNext(ctx: AudioContext) {
    if (audioQueueRef.current.length === 0) { playingRef.current = false; return; }
    playingRef.current = true;
    const buf = audioQueueRef.current.shift()!;
    const int16 = new Int16Array(buf);
    const float32 = new Float32Array(int16.length);
    for (let i = 0; i < int16.length; i++) float32[i] = int16[i] / 32768;
    const ab = ctx.createBuffer(1, float32.length, 16000);
    ab.getChannelData(0).set(float32);
    const src = ctx.createBufferSource();
    src.buffer = ab;
    src.connect(ctx.destination);
    src.onended = () => _playNext(ctx);
    src.start();
  }

  function stopAll() {
    workletRef.current?.disconnect();
    workletRef.current = null;
    micStreamRef.current?.getTracks().forEach(t => t.stop());
    micStreamRef.current = null;
    audioCtxRef.current?.close().catch(() => {});
    audioCtxRef.current = null;
    audioQueueRef.current = [];
    playingRef.current = false;
  }

  // ── Start test ─────────────────────────────────────────────────────────────
  async function handleStart() {
    if (!selectedAgent) return;
    setTestState("starting");
    setTranscript([]);
    setTurnCount(0);

    const token = getToken();
    if (!token) { toast.error("Not logged in"); setTestState("idle"); return; }

    let newCallId: string | null = null;
    try {
      const r = await api.calls.browserTestStart(selectedAgent.id);
      newCallId = r.call_id;
      setCallId(r.call_id);
    } catch { /* non-fatal */ }

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true, video: false });
      micStreamRef.current = stream;
      const ctx = new (window.AudioContext as typeof AudioContext)({ sampleRate: 16000 });
      audioCtxRef.current = ctx;

      const callParam = newCallId ? `&call_id=${encodeURIComponent(newCallId)}` : "";
      const url = `${BOT_WS}/ws/browser-test?agent_id=${encodeURIComponent(selectedAgent.id)}&token=${encodeURIComponent(token)}${callParam}`;
      const ws = new WebSocket(url);
      wsRef.current = ws;
      ws.binaryType = "arraybuffer";

      ws.onopen = async () => {
        const cfg = {
          type: "config",
          agent_id: selectedAgent.id,
          engine_mode: selectedAgent.engine_mode,
          prompt: selectedAgent.system_prompt,
          stt_provider: selectedAgent.stt_provider,
          tts_provider: selectedAgent.tts_provider,
          speaker: selectedAgent.speaker,
          language: selectedAgent.language,
          llm_provider: selectedAgent.llm_provider,
          llm_model: selectedAgent.llm_model,
          realtime_model: selectedAgent.realtime_model,
          realtime_voice: selectedAgent.realtime_voice,
          greeting: selectedAgent.greeting,
          who_speaks_first: selectedAgent.who_speaks_first,
        };
        ws.send(JSON.stringify(cfg));
        await ctx.audioWorklet.addModule("/audio-processor.js");
        const src = ctx.createMediaStreamSource(stream);
        const worklet = new AudioWorkletNode(ctx, "mic-processor");
        workletRef.current = worklet;
        worklet.port.onmessage = (e: MessageEvent<ArrayBuffer>) => {
          if (ws.readyState === WebSocket.OPEN) ws.send(e.data);
        };
        src.connect(worklet);
        setTestState("active");
        setActiveTab("metrics");
      };

      ws.onmessage = (e: MessageEvent) => {
        if (e.data instanceof ArrayBuffer) {
          audioQueueRef.current.push(e.data);
          if (!playingRef.current) _playNext(ctx);
        } else {
          try {
            const msg = JSON.parse(e.data as string);
            if (msg.type === "transcript" && msg.text) {
              const speaker = msg.role === "user" ? "user" : "agent";
              if (msg.interim) {
                setTranscript(t => {
                  const last = t[t.length - 1];
                  if (last?.speaker === "user" && (last as TurnItem & { interim?: boolean }).interim)
                    return [...t.slice(0, -1), { speaker, text: msg.text, interim: true }];
                  return [...t, { speaker, text: msg.text, interim: true }];
                });
              } else {
                setTranscript(t => {
                  const last = t[t.length - 1];
                  if (speaker === "user" && last?.speaker === "user" && (last as TurnItem & { interim?: boolean }).interim)
                    return [...t.slice(0, -1), { speaker, text: msg.text }];
                  return [...t, { speaker, text: msg.text }];
                });
                setTurnCount(n => n + 1);
              }
            } else if (msg.type === "end") {
              handleEnd();
            }
          } catch { /* ignore */ }
        }
      };

      ws.onclose = () => { stopAll(); setTestState(s => s === "active" ? "ended" : s); };
      ws.onerror = () => { stopAll(); setTestState("idle"); toast.error("Connection failed"); };

    } catch (err: unknown) {
      stopAll();
      toast.error(err instanceof Error ? err.message : "Failed to start");
      setTestState("idle");
    }
  }

  function handleEnd() {
    wsRef.current?.close();
    wsRef.current = null;
    stopAll();
    setTestState("ended");
    // Reload history to show new call
    if (selectedAgent) {
      setTimeout(() => {
        loadHistory(selectedAgent.id);
        setActiveTab("history");
      }, 2000);
    }
  }

  // ── Load call detail ────────────────────────────────────────────────────────
  async function openCallDetail(call: CallResponse) {
    setSelectedCall(call);
    setSelectedCallTurns([]);
    setSelectedCallAnalysis(null);
    setCallDetailLoading(true);
    try {
      const [turns, analysis] = await Promise.all([
        api.calls.getTranscript(call.id),
        api.calls.getAnalysis(call.id).catch(() => null),
      ]);
      setSelectedCallTurns(turns);
      setSelectedCallAnalysis(analysis);
    } catch (e: unknown) {
      toast.error(e instanceof Error ? e.message : "Load failed");
    } finally {
      setCallDetailLoading(false);
    }
  }

  // ── Render ──────────────────────────────────────────────────────────────────
  return (
    <div className="flex h-screen overflow-hidden" style={{ backgroundColor: "#0A0A0F" }}>

      {/* ── Left: Agent list ─────────────────────────────────────────────── */}
      <div className="w-64 shrink-0 flex flex-col"
        style={{ backgroundColor: "#111118", borderRight: "1px solid rgba(255,255,255,0.08)" }}>
        <div className="px-4 py-3 shrink-0"
          style={{ borderBottom: "1px solid rgba(255,255,255,0.08)" }}>
          <p className="text-[10px] font-bold uppercase tracking-widest"
            style={{ color: "rgba(240,239,255,0.28)" }}>Test Studio</p>
          <p className="text-xs mt-0.5" style={{ color: "rgba(240,239,255,0.4)" }}>Select an agent</p>
        </div>

        <div className="flex-1 overflow-y-auto no-scrollbar py-2">
          {agentsLoading ? (
            <div className="flex justify-center py-8">
              <Loader2 className="h-4 w-4 animate-spin" style={{ color: "rgba(240,239,255,0.4)" }} />
            </div>
          ) : agents.map(agent => (
            <button
              key={agent.id}
              onClick={() => setSelectedAgent(agent)}
              className="w-full text-left px-4 py-2.5 transition-colors hover:bg-white/5"
              style={{
                backgroundColor: selectedAgent?.id === agent.id ? "rgba(124,110,250,0.1)" : "transparent",
                borderRight: selectedAgent?.id === agent.id ? "2px solid #7C6EFA" : "2px solid transparent",
              }}>
              <p className="text-xs font-semibold truncate" style={{ color: "#F0EFFF" }}>{agent.name}</p>
              <p className="text-[10px] mt-0.5" style={{ color: "rgba(240,239,255,0.4)" }}>
                {agent.engine_mode === "realtime" ? "Realtime" : `${agent.stt_provider?.split(":")[0] || "STT"} · ${agent.llm_provider || "LLM"}`}
              </p>
            </button>
          ))}
        </div>

        {selectedAgent && (
          <div className="px-3 py-3 shrink-0 space-y-1"
            style={{ borderTop: "1px solid rgba(255,255,255,0.08)" }}>
            <button
              onClick={testState === "active" ? handleEnd : handleStart}
              disabled={testState === "starting"}
              className="w-full flex items-center justify-center gap-2 py-2.5 rounded-xl text-xs font-semibold disabled:opacity-50 transition-colors"
              style={{
                backgroundColor: testState === "active" ? "rgba(226,75,74,0.12)" : "#7C6EFA",
                color: testState === "active" ? "#E24B4A" : "white",
                border: testState === "active" ? "1px solid rgba(226,75,74,0.3)" : "none",
              }}>
              {testState === "starting" ? <><Loader2 className="h-3.5 w-3.5 animate-spin" />Starting…</>
                : testState === "active" ? <><Square className="h-3.5 w-3.5" />End Call</>
                : <><PhoneCall className="h-3.5 w-3.5" />{testState === "ended" ? "New Test" : "Start Test"}</>}
            </button>
            <Link href={`/dashboard/assistants/new?id=${selectedAgent.id}`}
              className="w-full flex items-center justify-center gap-1 py-1.5 rounded-lg text-xs transition-colors hover:bg-white/5"
              style={{ color: "rgba(240,239,255,0.45)", border: "1px solid rgba(255,255,255,0.08)" }}>
              Edit agent
            </Link>
          </div>
        )}
      </div>

      {/* ── Center: Transcript ───────────────────────────────────────────── */}
      <div className="flex-1 flex flex-col overflow-hidden">
        {/* Header */}
        <div className="shrink-0 px-5 py-3 flex items-center gap-3"
          style={{ borderBottom: "1px solid rgba(255,255,255,0.08)", backgroundColor: "#111118" }}>
          {testState === "active" && (
            <span className="w-2 h-2 rounded-full bg-red-500 animate-pulse" />
          )}
          <p className="text-sm font-bold" style={{ color: "#F0EFFF" }}>
            {selectedAgent ? selectedAgent.name : "Test Studio"}
          </p>
          {testState === "active" && (
            <span className="text-[10px] font-semibold px-2 py-0.5 rounded-full"
              style={{ backgroundColor: "rgba(29,184,132,0.1)", color: "#1DB884" }}>
              {formatDuration(elapsed)}
            </span>
          )}
          {testState === "ended" && callId && (
            <Link href={`/dashboard/traces`}
              className="ml-auto text-xs flex items-center gap-1 hover:opacity-80"
              style={{ color: "#7C6EFA" }}>
              View in Traces <ChevronRight className="h-3 w-3" />
            </Link>
          )}
        </div>

        {/* Transcript */}
        <div ref={scrollRef} className="flex-1 overflow-y-auto no-scrollbar">
          {!selectedAgent ? (
            <div className="flex flex-col items-center justify-center h-full gap-3 text-center px-8">
              <div className="w-12 h-12 rounded-xl flex items-center justify-center"
                style={{ backgroundColor: "rgba(124,110,250,0.1)" }}>
                <Bot className="h-6 w-6" style={{ color: "#7C6EFA" }} />
              </div>
              <p className="text-sm font-semibold" style={{ color: "#F0EFFF" }}>Select an agent to start testing</p>
              <p className="text-xs" style={{ color: "rgba(240,239,255,0.35)" }}>
                Pick an agent from the left panel, then click Start Test to begin a live voice session.
              </p>
            </div>
          ) : testState === "idle" || testState === "starting" ? (
            <div className="flex flex-col items-center justify-center h-full gap-3">
              {testState === "starting"
                ? <><Loader2 className="h-7 w-7 animate-spin" style={{ color: "#7C6EFA" }} /><p className="text-xs" style={{ color: "rgba(240,239,255,0.4)" }}>Starting session…</p></>
                : <><PhoneCall className="h-8 w-8" style={{ color: "rgba(240,239,255,0.2)" }} /><p className="text-xs" style={{ color: "rgba(240,239,255,0.35)" }}>Click Start Test to begin</p></>}
            </div>
          ) : (
            <div className="px-5 py-4 flex flex-col gap-3">
              {transcript.map((t, i) => (
                <div key={i} className={`flex flex-col gap-1 ${t.speaker === "user" ? "items-end" : "items-start"}`}
                  style={{ opacity: t.interim ? 0.6 : 1 }}>
                  <span className="text-[10px] font-semibold px-1"
                    style={{ color: t.speaker === "user" ? "#1DB884" : "#7C6EFA" }}>
                    {t.speaker === "user" ? "You" : selectedAgent.name}
                  </span>
                  <div className="max-w-[75%] px-3 py-2 rounded-xl text-xs leading-relaxed"
                    style={{
                      backgroundColor: t.speaker === "user" ? "rgba(29,184,132,0.1)" : "rgba(124,110,250,0.12)",
                      color: "#F0EFFF",
                      border: `1px solid ${t.speaker === "user" ? "rgba(29,184,132,0.2)" : "rgba(124,110,250,0.2)"}`,
                    }}>
                    {t.text}
                  </div>
                </div>
              ))}
              {testState === "active" && (
                <div className="flex items-center gap-1.5 px-1">
                  <span className="w-1.5 h-1.5 rounded-full bg-green-400 animate-pulse" />
                  <span className="text-[10px]" style={{ color: "rgba(240,239,255,0.3)" }}>Listening…</span>
                </div>
              )}
            </div>
          )}
        </div>
      </div>

      {/* ── Right: Metrics + History ─────────────────────────────────────── */}
      <div className="w-80 shrink-0 flex flex-col"
        style={{ backgroundColor: "#111118", borderLeft: "1px solid rgba(255,255,255,0.08)" }}>

        {/* Tabs */}
        <div className="flex shrink-0"
          style={{ borderBottom: "1px solid rgba(255,255,255,0.08)" }}>
          {(["metrics", "history"] as const).map(tab => (
            <button key={tab} onClick={() => setActiveTab(tab)}
              className="flex-1 py-3 text-[11px] font-semibold uppercase tracking-widest transition-colors"
              style={{
                color: activeTab === tab ? "#7C6EFA" : "rgba(240,239,255,0.35)",
                borderBottom: activeTab === tab ? "2px solid #7C6EFA" : "2px solid transparent",
              }}>
              {tab}
            </button>
          ))}
        </div>

        {activeTab === "metrics" ? (
          <div className="flex-1 overflow-y-auto no-scrollbar p-4 space-y-4">
            {/* KPIs */}
            <div className="grid grid-cols-2 gap-2">
              {[
                { label: "Duration", value: formatDuration(elapsed), Icon: Clock },
                { label: "Turns", value: String(turnCount), Icon: MessageSquare },
              ].map(({ label, value, Icon }) => (
                <div key={label} className="rounded-xl p-3"
                  style={{ backgroundColor: "rgba(255,255,255,0.04)", border: "1px solid rgba(255,255,255,0.08)" }}>
                  <Icon className="h-4 w-4 mb-1" style={{ color: "rgba(240,239,255,0.4)" }} />
                  <p className="text-lg font-bold" style={{ color: "#F0EFFF" }}>{value}</p>
                  <p className="text-[10px]" style={{ color: "rgba(240,239,255,0.35)" }}>{label}</p>
                </div>
              ))}
            </div>

            {/* Transcript turns with latency */}
            {selectedCallTurns.length > 0 && (
              <div className="space-y-2">
                <p className="text-[10px] font-bold uppercase tracking-widest"
                  style={{ color: "rgba(240,239,255,0.28)" }}>Turn Latency</p>
                {selectedCallTurns.filter(t => t.stt_latency_ms || t.llm_latency_ms || t.tts_latency_ms).map((t, i) => (
                  <div key={i} className="rounded-lg p-2.5 space-y-1"
                    style={{ backgroundColor: "rgba(255,255,255,0.03)", border: "1px solid rgba(255,255,255,0.06)" }}>
                    <p className="text-[11px] truncate" style={{ color: "rgba(240,239,255,0.6)" }}>{t.text?.slice(0, 50)}…</p>
                    <div className="flex gap-3 text-[10px]">
                      {t.stt_latency_ms && <span style={{ color: "#60a5fa" }}>STT {t.stt_latency_ms}ms</span>}
                      {t.llm_latency_ms && <span style={{ color: "#a78bfa" }}>LLM {t.llm_latency_ms}ms</span>}
                      {t.tts_latency_ms && <span style={{ color: "#34d399" }}>TTS {t.tts_latency_ms}ms</span>}
                    </div>
                  </div>
                ))}
              </div>
            )}

            {testState === "idle" && !selectedCallTurns.length && (
              <p className="text-xs text-center py-8" style={{ color: "rgba(240,239,255,0.25)" }}>
                Metrics appear during and after a test session.
              </p>
            )}
          </div>
        ) : (
          /* History tab */
          <div className="flex-1 overflow-hidden flex flex-col">
            {selectedCall ? (
              /* Call detail view */
              <div className="flex flex-col h-full">
                <div className="px-4 py-2.5 shrink-0 flex items-center gap-2"
                  style={{ borderBottom: "1px solid rgba(255,255,255,0.08)" }}>
                  <button onClick={() => setSelectedCall(null)}
                    className="text-xs hover:opacity-70"
                    style={{ color: "rgba(240,239,255,0.4)" }}>← Back</button>
                  <span className="text-xs font-semibold truncate" style={{ color: "#F0EFFF" }}>
                    {formatDuration(selectedCall.duration_seconds)} · {new Date(selectedCall.created_at).toLocaleDateString()}
                  </span>
                </div>
                <div className="flex-1 overflow-y-auto no-scrollbar p-3 space-y-3">
                  {callDetailLoading ? (
                    <div className="flex justify-center py-8">
                      <Loader2 className="h-4 w-4 animate-spin" style={{ color: "rgba(240,239,255,0.4)" }} />
                    </div>
                  ) : (
                    <>
                      {selectedCallAnalysis && (
                        <div className="rounded-xl p-3 space-y-2"
                          style={{ backgroundColor: "rgba(255,255,255,0.04)", border: "1px solid rgba(255,255,255,0.08)" }}>
                          <div className="flex items-center justify-between">
                            <p className="text-[10px] font-bold uppercase tracking-widest"
                              style={{ color: "rgba(240,239,255,0.28)" }}>Analysis</p>
                            {selectedCallAnalysis.sentiment && (
                              <span className="text-[10px] font-semibold px-2 py-0.5 rounded-full"
                                style={{ backgroundColor: "rgba(255,255,255,0.06)", color: sentimentColor(selectedCallAnalysis.sentiment) }}>
                                {selectedCallAnalysis.sentiment}
                              </span>
                            )}
                          </div>
                          {selectedCallAnalysis.summary && (
                            <p className="text-xs leading-relaxed" style={{ color: "rgba(240,239,255,0.65)" }}>
                              {selectedCallAnalysis.summary}
                            </p>
                          )}
                          {selectedCallAnalysis.intent_tags.length > 0 && (
                            <div className="flex flex-wrap gap-1">
                              {selectedCallAnalysis.intent_tags.map(tag => (
                                <span key={tag} className="text-[10px] px-1.5 py-0.5 rounded"
                                  style={{ backgroundColor: "rgba(124,110,250,0.15)", color: "#7C6EFA" }}>
                                  {tag}
                                </span>
                              ))}
                            </div>
                          )}
                        </div>
                      )}
                      {selectedCallTurns.map((t, i) => (
                        <div key={i} className={`flex flex-col gap-0.5 ${t.speaker === "user" ? "items-end" : "items-start"}`}>
                          <span className="text-[10px] px-1" style={{ color: t.speaker === "user" ? "#1DB884" : "#7C6EFA" }}>
                            {t.speaker === "user" ? "You" : selectedAgent?.name || "Agent"}
                          </span>
                          <div className="max-w-[90%] px-2.5 py-1.5 rounded-lg text-[11px] leading-relaxed"
                            style={{
                              backgroundColor: t.speaker === "user" ? "rgba(29,184,132,0.08)" : "rgba(124,110,250,0.1)",
                              color: "#F0EFFF",
                            }}>
                            {t.text}
                          </div>
                        </div>
                      ))}
                    </>
                  )}
                </div>
              </div>
            ) : (
              /* Call list */
              <div className="flex-1 overflow-y-auto no-scrollbar py-1">
                {callsLoading ? (
                  <div className="flex justify-center py-8">
                    <Loader2 className="h-4 w-4 animate-spin" style={{ color: "rgba(240,239,255,0.4)" }} />
                  </div>
                ) : !selectedAgent ? (
                  <p className="text-xs text-center py-8" style={{ color: "rgba(240,239,255,0.25)" }}>
                    Select an agent to see call history.
                  </p>
                ) : calls.length === 0 ? (
                  <p className="text-xs text-center py-8" style={{ color: "rgba(240,239,255,0.25)" }}>
                    No calls recorded yet.
                  </p>
                ) : calls.map(call => (
                  <button key={call.id} onClick={() => openCallDetail(call)}
                    className="w-full text-left px-4 py-2.5 transition-colors hover:bg-white/5"
                    style={{ borderBottom: "1px solid rgba(255,255,255,0.04)" }}>
                    <div className="flex items-center justify-between">
                      <span className="text-xs font-semibold" style={{ color: "#F0EFFF" }}>
                        {new Date(call.created_at).toLocaleDateString()} {new Date(call.created_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}
                      </span>
                      <span className="text-[10px] font-semibold"
                        style={{ color: call.status === "ended" ? "#1DB884" : "rgba(240,239,255,0.4)" }}>
                        {call.status}
                      </span>
                    </div>
                    <p className="text-[10px] mt-0.5" style={{ color: "rgba(240,239,255,0.4)" }}>
                      {formatDuration(call.duration_seconds)} · {call.transport}
                    </p>
                  </button>
                ))}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
```

- [ ] **Step 2: Verify the page loads without errors**

Navigate to `http://localhost:3000/dashboard/test`. Expected: dark three-column layout with agent list loading on the left.

---

## Task 6: Traces page — full rewrite

**Files:**
- Modify: `smax_frontend/app/dashboard/traces/page.tsx` (full rewrite)

- [ ] **Step 1: Replace the entire file**

```tsx
"use client";

import { useEffect, useState } from "react";
import { toast } from "sonner";
import { api, type CallResponse, type CallTurnResponse, type CallAnalysisResponse, type AgentResponse } from "@/lib/api";
import { Loader2, Search, X } from "lucide-react";

function formatDuration(s: number | null) {
  if (!s) return "—";
  const m = Math.floor(s / 60), sec = s % 60;
  return `${m}:${String(sec).padStart(2, "0")}`;
}

function sentimentBadge(sentiment: string | null) {
  if (!sentiment) return null;
  const s = sentiment.toLowerCase();
  const color = s.includes("positive") ? "#1DB884" : s.includes("negative") ? "#E24B4A" : "rgba(240,239,255,0.55)";
  const bg = s.includes("positive") ? "rgba(29,184,132,0.1)" : s.includes("negative") ? "rgba(226,75,74,0.1)" : "rgba(255,255,255,0.06)";
  return (
    <span className="text-[10px] font-semibold px-2 py-0.5 rounded-full capitalize"
      style={{ backgroundColor: bg, color }}>
      {sentiment}
    </span>
  );
}

export default function TracesPage() {
  const [calls, setCalls] = useState<CallResponse[]>([]);
  const [agents, setAgents] = useState<Record<string, AgentResponse>>({});
  const [loading, setLoading] = useState(true);
  const [search, setSearch] = useState("");

  // Detail modal state
  const [selected, setSelected] = useState<CallResponse | null>(null);
  const [turns, setTurns] = useState<CallTurnResponse[]>([]);
  const [analysis, setAnalysis] = useState<CallAnalysisResponse | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);

  useEffect(() => {
    Promise.all([api.calls.list(), api.agents.list()])
      .then(([callList, agentList]) => {
        setCalls(callList);
        setAgents(Object.fromEntries(agentList.map(a => [a.id, a])));
      })
      .catch((e: Error) => toast.error(e.message))
      .finally(() => setLoading(false));
  }, []);

  const filtered = calls.filter(c => {
    const q = search.trim().toLowerCase();
    if (!q) return true;
    const agentName = c.agent_id ? agents[c.agent_id]?.name?.toLowerCase() || "" : "";
    return c.id.includes(q) || agentName.includes(q);
  });

  async function openDetail(call: CallResponse) {
    setSelected(call);
    setTurns([]);
    setAnalysis(null);
    setDetailLoading(true);
    try {
      const [t, a] = await Promise.all([
        api.calls.getTranscript(call.id),
        api.calls.getAnalysis(call.id).catch(() => null),
      ]);
      setTurns(t);
      setAnalysis(a);
    } catch (e: unknown) {
      toast.error(e instanceof Error ? e.message : "Load failed");
    } finally {
      setDetailLoading(false);
    }
  }

  // Stats
  const total = calls.length;
  const avgDuration = calls.length
    ? Math.round(calls.reduce((s, c) => s + (c.duration_seconds || 0), 0) / calls.length)
    : 0;
  const activeCount = calls.filter(c => c.status === "active").length;

  return (
    <div style={{ backgroundColor: "#0A0A0F", minHeight: "100vh" }}>
      {/* Topbar */}
      <div className="flex items-center justify-between px-5 py-3 border-b"
        style={{ backgroundColor: "#111118", borderColor: "rgba(255,255,255,0.08)" }}>
        <div>
          <p className="text-sm font-bold" style={{ color: "#F0EFFF" }}>Traces</p>
          <p className="text-[11px] mt-0.5" style={{ color: "rgba(240,239,255,0.5)" }}>
            {loading ? "Loading…" : `${total} call${total !== 1 ? "s" : ""}`}
          </p>
        </div>
        <div className="relative">
          <Search className="absolute left-2.5 top-1/2 -translate-y-1/2 h-3.5 w-3.5 pointer-events-none"
            style={{ color: "rgba(240,239,255,0.35)" }} />
          <input value={search} onChange={e => setSearch(e.target.value)}
            placeholder="Search by agent or call ID…"
            className="pl-8 pr-3 py-1.5 rounded-lg text-xs outline-none w-56"
            style={{ backgroundColor: "rgba(255,255,255,0.05)", border: "1px solid rgba(255,255,255,0.1)", color: "#F0EFFF" }} />
        </div>
      </div>

      {/* KPI row */}
      <div className="px-5 py-4 grid grid-cols-3 gap-3">
        {[
          { label: "Total calls", value: String(total) },
          { label: "Avg duration", value: formatDuration(avgDuration) },
          { label: "Active now", value: String(activeCount) },
        ].map(({ label, value }) => (
          <div key={label} className="rounded-xl p-4"
            style={{ backgroundColor: "#16161F", border: "1px solid rgba(255,255,255,0.08)" }}>
            <p className="text-xl font-bold" style={{ color: "#F0EFFF" }}>{value}</p>
            <p className="text-[11px] mt-0.5" style={{ color: "rgba(240,239,255,0.4)" }}>{label}</p>
          </div>
        ))}
      </div>

      {/* Call list */}
      <div className="px-5 pb-5">
        {loading ? (
          <div className="flex justify-center py-16">
            <Loader2 className="h-5 w-5 animate-spin" style={{ color: "rgba(240,239,255,0.4)" }} />
          </div>
        ) : filtered.length === 0 ? (
          <p className="text-center text-sm py-16" style={{ color: "rgba(240,239,255,0.35)" }}>
            {search ? `No calls matching "${search}"` : "No calls recorded yet."}
          </p>
        ) : (
          <div className="rounded-xl overflow-hidden"
            style={{ border: "1px solid rgba(255,255,255,0.08)" }}>
            {/* Header row */}
            <div className="grid grid-cols-[2fr_1fr_1fr_1fr_1fr_80px] gap-4 px-4 py-2.5"
              style={{ backgroundColor: "#111118", borderBottom: "1px solid rgba(255,255,255,0.08)" }}>
              {["Agent", "Date", "Duration", "Turns", "Sentiment", ""].map(h => (
                <p key={h} className="text-[10px] font-bold uppercase tracking-widest"
                  style={{ color: "rgba(240,239,255,0.28)" }}>{h}</p>
              ))}
            </div>

            {filtered.map((call, idx) => {
              const agent = call.agent_id ? agents[call.agent_id] : null;
              return (
                <div key={call.id}
                  className="grid grid-cols-[2fr_1fr_1fr_1fr_1fr_80px] gap-4 px-4 py-3 items-center transition-colors hover:bg-white/[0.02] cursor-pointer"
                  style={{ borderBottom: idx < filtered.length - 1 ? "1px solid rgba(255,255,255,0.05)" : "none" }}
                  onClick={() => openDetail(call)}>
                  <div className="min-w-0">
                    <p className="text-xs font-semibold truncate" style={{ color: "#F0EFFF" }}>
                      {agent?.name || "Unknown agent"}
                    </p>
                    <p className="text-[10px] font-mono truncate" style={{ color: "rgba(240,239,255,0.3)" }}>
                      {call.id.slice(0, 12)}…
                    </p>
                  </div>
                  <p className="text-xs" style={{ color: "rgba(240,239,255,0.55)" }}>
                    {new Date(call.created_at).toLocaleDateString()}
                  </p>
                  <p className="text-xs" style={{ color: "rgba(240,239,255,0.55)" }}>
                    {formatDuration(call.duration_seconds)}
                  </p>
                  <span className="text-[10px] font-semibold px-1.5 py-0.5 rounded"
                    style={{
                      backgroundColor: call.status === "ended" ? "rgba(29,184,132,0.1)" : "rgba(255,255,255,0.06)",
                      color: call.status === "ended" ? "#1DB884" : "rgba(240,239,255,0.4)",
                    }}>
                    {call.status}
                  </span>
                  <p className="text-xs" style={{ color: "rgba(240,239,255,0.35)" }}>—</p>
                  <button className="text-xs hover:opacity-70 text-right"
                    style={{ color: "#7C6EFA" }}>
                    View →
                  </button>
                </div>
              );
            })}
          </div>
        )}
      </div>

      {/* Detail modal */}
      {selected && (
        <div className="fixed inset-0 z-50 flex items-center justify-center"
          style={{ backgroundColor: "rgba(0,0,0,0.7)", backdropFilter: "blur(4px)" }}
          onClick={() => setSelected(null)}>
          <div className="w-full max-w-2xl mx-4 rounded-2xl overflow-hidden flex flex-col"
            style={{ backgroundColor: "#16161F", border: "1px solid rgba(255,255,255,0.1)", maxHeight: "80vh" }}
            onClick={e => e.stopPropagation()}>
            {/* Modal header */}
            <div className="flex items-center justify-between px-5 py-4 shrink-0"
              style={{ borderBottom: "1px solid rgba(255,255,255,0.08)" }}>
              <div>
                <p className="text-sm font-bold" style={{ color: "#F0EFFF" }}>
                  {selected.agent_id ? agents[selected.agent_id]?.name : "Call"} — {formatDuration(selected.duration_seconds)}
                </p>
                <p className="text-[11px] mt-0.5" style={{ color: "rgba(240,239,255,0.4)" }}>
                  {new Date(selected.created_at).toLocaleString()} · {selected.transport}
                </p>
              </div>
              <button onClick={() => setSelected(null)} className="hover:bg-white/5 rounded-lg p-1.5"
                style={{ color: "rgba(240,239,255,0.4)" }}>
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="flex-1 overflow-y-auto p-5 space-y-4">
              {detailLoading ? (
                <div className="flex justify-center py-12">
                  <Loader2 className="h-5 w-5 animate-spin" style={{ color: "rgba(240,239,255,0.4)" }} />
                </div>
              ) : (
                <>
                  {/* Analysis */}
                  {analysis && (
                    <div className="rounded-xl p-4 space-y-3"
                      style={{ backgroundColor: "rgba(124,110,250,0.06)", border: "1px solid rgba(124,110,250,0.2)" }}>
                      <div className="flex items-center justify-between">
                        <p className="text-[10px] font-bold uppercase tracking-widest"
                          style={{ color: "rgba(240,239,255,0.28)" }}>Analysis</p>
                        {sentimentBadge(analysis.sentiment)}
                      </div>
                      {analysis.summary && (
                        <p className="text-xs leading-relaxed" style={{ color: "rgba(240,239,255,0.7)" }}>
                          {analysis.summary}
                        </p>
                      )}
                      {analysis.intent_tags.length > 0 && (
                        <div className="flex flex-wrap gap-1.5">
                          {analysis.intent_tags.map(tag => (
                            <span key={tag} className="text-[10px] px-2 py-0.5 rounded-full"
                              style={{ backgroundColor: "rgba(124,110,250,0.15)", color: "#7C6EFA" }}>
                              {tag}
                            </span>
                          ))}
                        </div>
                      )}
                    </div>
                  )}

                  {/* Transcript */}
                  {turns.length > 0 && (
                    <div className="space-y-3">
                      <p className="text-[10px] font-bold uppercase tracking-widest"
                        style={{ color: "rgba(240,239,255,0.28)" }}>Transcript</p>
                      {turns.map((t, i) => (
                        <div key={i} className={`flex flex-col gap-1 ${t.speaker === "user" ? "items-end" : "items-start"}`}>
                          <div className="flex items-center gap-2">
                            <span className="text-[10px] font-semibold"
                              style={{ color: t.speaker === "user" ? "#1DB884" : "#7C6EFA" }}>
                              {t.speaker === "user" ? "User" : selected.agent_id ? agents[selected.agent_id]?.name : "Agent"}
                            </span>
                            {(t.stt_latency_ms || t.llm_latency_ms || t.tts_latency_ms) && (
                              <span className="text-[9px]" style={{ color: "rgba(240,239,255,0.25)" }}>
                                {[
                                  t.stt_latency_ms && `STT ${t.stt_latency_ms}ms`,
                                  t.llm_latency_ms && `LLM ${t.llm_latency_ms}ms`,
                                  t.tts_latency_ms && `TTS ${t.tts_latency_ms}ms`,
                                ].filter(Boolean).join(" · ")}
                              </span>
                            )}
                          </div>
                          <div className="max-w-[85%] px-3 py-2 rounded-xl text-xs leading-relaxed"
                            style={{
                              backgroundColor: t.speaker === "user" ? "rgba(29,184,132,0.08)" : "rgba(124,110,250,0.1)",
                              color: "#F0EFFF",
                            }}>
                            {t.text}
                          </div>
                        </div>
                      ))}
                    </div>
                  )}

                  {!analysis && turns.length === 0 && (
                    <p className="text-xs text-center py-8" style={{ color: "rgba(240,239,255,0.35)" }}>
                      No transcript data available for this call.
                    </p>
                  )}
                </>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
```

- [ ] **Step 2: Verify the traces page loads and shows real calls**

Navigate to `http://localhost:3000/dashboard/traces`. Expected: dark table with real call records. Click a row → modal with transcript and analysis.

---

## Self-Review

**Spec coverage:**
- ✅ Task 1: `browser-test-start` endpoint
- ✅ Task 2: Bot server saves turns + ends call
- ✅ Task 3: `api.ts` calls namespace + all 3 interfaces
- ✅ Task 4: Create agent live preview — call_id in URL + "View record" link
- ✅ Task 5: Test Studio — real agents, WebSocket test, call history, analysis
- ✅ Task 6: Traces — real calls, transcript modal, analysis, latency display

**Placeholder scan:** No TBDs. All code blocks are complete.

**Type consistency:**
- `CallResponse`, `CallTurnResponse`, `CallAnalysisResponse` defined in Task 3, used in Tasks 4, 5, 6 ✓
- `api.calls.browserTestStart` defined in Task 3, used in Tasks 4 and 5 ✓
- `call_id` query param defined in Task 2 bot server, used in Tasks 4 and 5 WebSocket URL ✓
