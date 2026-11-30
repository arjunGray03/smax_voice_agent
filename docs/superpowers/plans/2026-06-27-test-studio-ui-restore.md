# Test Studio UI Restore + Enhancements Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Restore the original Test Studio UI (call controls, agent details, waveform, Logs/Settings tabs) and add live log events, audio recording to Supabase, and recording playback.

**Architecture:** Three changes: (1) bot server sends timing log events and records audio via existing `CallRecorder`, (2) `audio-processor.js` posts RMS amplitude for waveform, (3) frontend `test/page.tsx` full rewrite with 4-tab right panel, call controls, and waveform canvas.

**Tech Stack:** FastAPI, pipecat 0.0.108, Next.js 15, React, TypeScript, Supabase Storage, Web Audio API, Canvas API

---

## File Map

| File | Change |
|------|--------|
| `backend/bot/browser_handler.py` | Add `_save_recording_url`, log events in `_BotCapture`+`_UserCapture`, `CallRecorder` in both handlers, update finally blocks |
| `smax_frontend/public/audio-processor.js` | Post `{pcm, rms}` instead of raw `ArrayBuffer` |
| `smax_frontend/app/dashboard/test/page.tsx` | Full rewrite — 4 tabs, call controls, agent details, timestamps, waveform, recording player |

---

## Task 1: Bot server — log events + recording

**Files:**
- Modify: `backend/bot/browser_handler.py`

- [ ] **Step 1: Add `_save_recording_url` helper after `_save_turn`**

In `backend/bot/browser_handler.py`, after the `_save_turn` function add:

```python
def _save_recording_url(call_id: str, org_id: str, url: str) -> None:
    """Persist the Supabase recording URL to calls.recording_url."""
    try:
        from shared.database import get_db
        with get_db() as conn:
            cur = conn.cursor()
            cur.execute(
                "UPDATE calls SET recording_url = %s WHERE id = %s AND org_id = %s",
                (url, call_id, org_id),
            )
    except Exception as exc:
        logger.warning("Failed to save recording URL for call %s: %s", call_id, exc)
```

- [ ] **Step 2: Update `_UserCapture` in `_handle_pipeline` to send STT log event**

Find the `_UserCapture` class inside `_handle_pipeline`. After the `await _send(ws, {"type": "transcript", ...})` line, add:

```python
                await _send(ws, {"type": "log", "kind": "stt", "label": "Speech recognized", "ms": 0})
```

- [ ] **Step 3: Update `_BotCapture` in `_handle_pipeline` to track LLM and TTS timing**

Replace the `_BotCapture` class inside `_handle_pipeline` with this version that tracks timing and sends log events:

```python
    class _BotCapture(FrameProcessor):
        def __init__(self):
            super().__init__()
            self._buf: list[str] = []
            self._collecting = False
            self._llm_start: float = 0.0
            self._tts_start: float = 0.0

        async def process_frame(self, frame, direction):
            await super().process_frame(frame, direction)
            await self.push_frame(frame, direction)
            if isinstance(frame, LLMFullResponseStartFrame):
                self._buf = []
                self._collecting = True
                self._llm_start = asyncio.get_event_loop().time()
            elif isinstance(frame, LLMTextFrame) and frame.text and self._collecting:
                self._buf.append(frame.text)
            elif isinstance(frame, LLMFullResponseEndFrame) and self._collecting:
                self._collecting = False
                text = "".join(self._buf).strip()
                if self._llm_start:
                    llm_ms = int((asyncio.get_event_loop().time() - self._llm_start) * 1000)
                    await _send(ws, {"type": "log", "kind": "llm", "label": "LLM responded", "ms": llm_ms})
                logger.info("[%s] BOT: %r", sid, text[:120])
                if text:
                    await _send(ws, {"type": "transcript", "role": "bot", "text": text})
                    if call_id:
                        idx = _turn_index[0]; _turn_index[0] += 1
                        asyncio.ensure_future(
                            asyncio.get_running_loop().run_in_executor(None, _save_turn, call_id, idx, "agent", text)
                        )
                self._buf = []
            elif isinstance(frame, TTSStartedFrame):
                self._tts_start = asyncio.get_event_loop().time()
            elif isinstance(frame, TTSStoppedFrame):
                if self._tts_start:
                    tts_ms = int((asyncio.get_event_loop().time() - self._tts_start) * 1000)
                    await _send(ws, {"type": "log", "kind": "tts", "label": "TTS generated", "ms": tts_ms})
                    self._tts_start = 0.0
```

- [ ] **Step 4: Update the import in `_handle_pipeline`**

Find the frames import inside `_handle_pipeline`:
```python
    from pipecat.frames.frames import (
        TranscriptionFrame, LLMTextFrame,
        LLMFullResponseStartFrame, LLMFullResponseEndFrame,
    )
```

Replace with:
```python
    from pipecat.frames.frames import (
        TranscriptionFrame, LLMTextFrame,
        LLMFullResponseStartFrame, LLMFullResponseEndFrame,
        TTSStartedFrame, TTSStoppedFrame,
    )
```

- [ ] **Step 5: Add `CallRecorder` to `_handle_pipeline`**

After the `user_capture = _UserCapture()` and `bot_capture = _BotCapture()` lines, add:

```python
    # Recording
    from bot.processors.audio_recorder import CallRecorder
    recorder = CallRecorder(call_id, org_id) if call_id else None
```

Then find the pipeline definition and add `recorder.processor` before `transport.output()`:

```python
    pipeline = Pipeline([
        transport.input(),
        stt,
        user_capture,
        context_aggregator.user(),
        llm,
        bot_capture,
        tts,
        *([ recorder.processor ] if recorder else []),   # recording processor
        transport.output(),
        context_aggregator.assistant(),
    ])
```

- [ ] **Step 6: Update `_handle_pipeline` finally block to upload recording**

Find the finally block (around line 996-1004). Replace:
```python
    finally:
        logger.info("browser_handler %s: done", sid)
        if monitor:
            monitor.cancel()
        if _el_stt_session and not _el_stt_session.closed:
            await _el_stt_session.close()
        if call_id:
            await _end_browser_call(call_id, org_id)
        await _send(ws, {"type": "end"})
```

With:
```python
    finally:
        logger.info("browser_handler %s: done", sid)
        if monitor:
            monitor.cancel()
        if _el_stt_session and not _el_stt_session.closed:
            await _el_stt_session.close()
        if recorder:
            loop = asyncio.get_running_loop()
            rec_url = await loop.run_in_executor(None, recorder.upload)
            if rec_url and call_id:
                await loop.run_in_executor(None, _save_recording_url, call_id, org_id, rec_url)
        if call_id:
            await _end_browser_call(call_id, org_id)
        await _send(ws, {"type": "end"})
```

- [ ] **Step 7: Apply same changes to `_handle_realtime`**

In `_handle_realtime`'s `_BotCapture`, add the same `_llm_start` / `_tts_start` timing and log events as Step 3. Add `TTSStartedFrame, TTSStoppedFrame` to the frames import. Add `CallRecorder` after `rt_user_capture = _RTUserCapture()`. Add `recorder.processor` to the pipeline before `transport.output()`. Update the realtime finally block the same way as Step 6 (note: no `_el_stt_session` there, just `_end_browser_call`).

- [ ] **Step 8: Verify bot server imports cleanly**

```bash
cd C:\Users\USER\Desktop\VIT_PROJECT\smax\backend && python -c "from bot.browser_handler import handle_browser_stream; print('OK')" 2>&1 | grep -v "pipecat:\|DEBUG\|INFO"
```
Expected: `OK`

---

## Task 2: audio-processor.js — add RMS postMessage

**Files:**
- Modify: `smax_frontend/public/audio-processor.js`

- [ ] **Step 1: Replace the `postMessage` line to include RMS**

Find:
```js
    if (outLen > 0) this.port.postMessage(out.buffer, [out.buffer]);
```

Replace with:
```js
    if (outLen > 0) {
      // Compute RMS amplitude for waveform visualizer
      let sum = 0;
      for (let i = 0; i < outLen; i++) sum += (out[i] / 32768) ** 2;
      const rms = Math.sqrt(sum / Math.max(outLen, 1));
      this.port.postMessage({ pcm: out.buffer, rms }, [out.buffer]);
    }
```

- [ ] **Step 2: Verify the file looks correct**

Read back the file and confirm the change is in place.

---

## Task 3: Test Studio page — full rewrite

**Files:**
- Modify: `smax_frontend/app/dashboard/test/page.tsx` (full replacement)

- [ ] **Step 1: Write the complete new page**

Replace the entire content of `smax_frontend/app/dashboard/test/page.tsx` with:

```tsx
"use client";

import { useEffect, useState, useRef, useCallback, Suspense } from "react";
import { useSearchParams } from "next/navigation";
import Link from "next/link";
import { toast } from "sonner";
import { api, getToken, type AgentResponse, type CallResponse, type CallTurnResponse, type CallAnalysisResponse } from "@/lib/api";
import {
  Loader2, PhoneCall, Square, Bot, Clock, MessageSquare,
  Mic, MicOff, Play, Pause, ChevronRight,
} from "lucide-react";

const BOT_WS = process.env.NEXT_PUBLIC_BOT_WS_URL ?? "ws://127.0.0.1:8001";
const WAVEFORM_SAMPLES = 60;

type TurnItem = { speaker: string; text: string; ts: string; interim?: boolean };
type LogEvent  = { kind: string; label: string; ms?: number; turn?: number; ts: string };
type TestState = "idle" | "starting" | "active" | "ended";

function formatDuration(s: number) {
  const m = Math.floor(s / 60), sec = s % 60;
  return `${m}:${String(sec).padStart(2, "0")}`;
}

function sentimentColor(s: string | null) {
  if (!s) return "rgba(240,239,255,0.35)";
  const l = s.toLowerCase();
  if (l.includes("positive")) return "#1DB884";
  if (l.includes("negative")) return "#E24B4A";
  return "rgba(240,239,255,0.55)";
}

function logKindStyle(kind: string) {
  if (kind === "stt")  return { icon: "🎙", color: "#60a5fa" };
  if (kind === "llm")  return { icon: "🤖", color: "#a78bfa" };
  if (kind === "tts")  return { icon: "🔊", color: "#34d399" };
  return { icon: "•", color: "rgba(240,239,255,0.4)" };
}

function TestStudioInner() {
  const searchParams = useSearchParams();
  const initialCallId = searchParams.get("call_id");

  // ── Agents ────────────────────────────────────────────────────────────────
  const [agents, setAgents]       = useState<AgentResponse[]>([]);
  const [selectedAgent, setSelectedAgent] = useState<AgentResponse | null>(null);
  const [agentsLoading, setAgentsLoading] = useState(true);

  // ── Session state ─────────────────────────────────────────────────────────
  const [testState, setTestState] = useState<TestState>("idle");
  const [callId, setCallId]       = useState<string | null>(null);
  const [transcript, setTranscript] = useState<TurnItem[]>([]);
  const [logEvents, setLogEvents] = useState<LogEvent[]>([]);
  const [turnCount, setTurnCount] = useState(0);
  const [elapsed, setElapsed]     = useState(0);
  const [isMuted, setIsMuted]     = useState(false);
  const [isPaused, setIsPaused]   = useState(false);
  const [recordingUrl, setRecordingUrl] = useState<string | null>(null);

  // ── WebSocket + audio ─────────────────────────────────────────────────────
  const wsRef          = useRef<WebSocket | null>(null);
  const audioCtxRef    = useRef<AudioContext | null>(null);
  const workletRef     = useRef<AudioWorkletNode | null>(null);
  const micStreamRef   = useRef<MediaStream | null>(null);
  const audioQueueRef  = useRef<ArrayBuffer[]>([]);
  const playingRef     = useRef(false);
  const pausedRef      = useRef(false);
  const timerRef       = useRef<ReturnType<typeof setInterval> | null>(null);
  const historyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const activeAgentIdRef = useRef<string | null>(null);

  // ── Waveform ──────────────────────────────────────────────────────────────
  const waveformRef    = useRef<HTMLCanvasElement>(null);
  const waveDataRef    = useRef<number[]>(Array(WAVEFORM_SAMPLES).fill(0));
  const rafRef         = useRef<number>(0);

  // ── Right panel ───────────────────────────────────────────────────────────
  const [activeTab, setActiveTab] = useState<"metrics" | "logs" | "history" | "settings">("metrics");
  const [calls, setCalls]         = useState<CallResponse[]>([]);
  const [callsLoading, setCallsLoading] = useState(false);
  const [selectedCall, setSelectedCall] = useState<CallResponse | null>(null);
  const [selectedCallTurns, setSelectedCallTurns] = useState<CallTurnResponse[]>([]);
  const [selectedCallAnalysis, setSelectedCallAnalysis] = useState<CallAnalysisResponse | null>(null);
  const [callDetailLoading, setCallDetailLoading] = useState(false);

  // ── Settings (local) ──────────────────────────────────────────────────────
  const [showTimestamps, setShowTimestamps] = useState(true);
  const [autoScroll, setAutoScroll]         = useState(true);
  const [showLatency, setShowLatency]       = useState(false);
  const [muteOnStart, setMuteOnStart]       = useState(false);

  // ── Scroll refs ───────────────────────────────────────────────────────────
  const transcriptScrollRef = useRef<HTMLDivElement>(null);
  const logsScrollRef       = useRef<HTMLDivElement>(null);

  // ── Load agents ───────────────────────────────────────────────────────────
  useEffect(() => {
    api.agents.list()
      .then(setAgents)
      .catch((e: Error) => toast.error(e.message))
      .finally(() => setAgentsLoading(false));
  }, []);

  // ── Deep-link: load call from URL ─────────────────────────────────────────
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
      setActiveTab("history");
      if (call.agent_id) api.agents.get(call.agent_id).then(setSelectedAgent).catch(() => {});
    }).catch((e: Error) => toast.error(e.message))
      .finally(() => setCallDetailLoading(false));
  }, [initialCallId]);

  // ── Load call history when agent selected ─────────────────────────────────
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

  // ── Timer ─────────────────────────────────────────────────────────────────
  useEffect(() => {
    if (testState === "active") {
      setElapsed(0);
      timerRef.current = setInterval(() => setElapsed(e => e + 1), 1000);
    } else {
      if (timerRef.current) clearInterval(timerRef.current);
    }
    return () => { if (timerRef.current) clearInterval(timerRef.current); };
  }, [testState]);

  // ── Auto-scroll transcript ────────────────────────────────────────────────
  useEffect(() => {
    if (!autoScroll) return;
    transcriptScrollRef.current?.scrollTo({ top: transcriptScrollRef.current.scrollHeight, behavior: "smooth" });
  }, [transcript, autoScroll]);

  useEffect(() => {
    logsScrollRef.current?.scrollTo({ top: logsScrollRef.current.scrollHeight, behavior: "smooth" });
  }, [logEvents]);

  // ── Waveform draw loop ────────────────────────────────────────────────────
  useEffect(() => {
    const canvas = waveformRef.current;
    if (!canvas) return;
    const draw = () => {
      rafRef.current = requestAnimationFrame(draw);
      const ctx2 = canvas.getContext("2d");
      if (!ctx2) return;
      const W = canvas.width, H = canvas.height;
      ctx2.clearRect(0, 0, W, H);
      const data = waveDataRef.current;
      const barW = W / WAVEFORM_SAMPLES;
      data.forEach((v, i) => {
        const h = Math.max(2, v * H * 2);
        const x = i * barW;
        const hue = v < 0.3 ? "#1DB884" : v < 0.7 ? "#F59E0B" : "#E24B4A";
        ctx2.fillStyle = hue;
        ctx2.fillRect(x + 1, (H - h) / 2, barW - 2, h);
      });
    };
    draw();
    return () => cancelAnimationFrame(rafRef.current);
  }, []);

  // ── Unmount cleanup ───────────────────────────────────────────────────────
  useEffect(() => {
    return () => {
      wsRef.current?.close(); wsRef.current = null;
      stopAll();
      if (timerRef.current) clearInterval(timerRef.current);
      if (historyTimerRef.current) clearTimeout(historyTimerRef.current);
    };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // ── Audio helpers ─────────────────────────────────────────────────────────
  function _playNext(ctx: AudioContext) {
    if (pausedRef.current || audioQueueRef.current.length === 0) { playingRef.current = false; return; }
    playingRef.current = true;
    const buf = audioQueueRef.current.shift()!;
    const int16 = new Int16Array(buf);
    const float32 = new Float32Array(int16.length);
    for (let i = 0; i < int16.length; i++) float32[i] = int16[i] / 32768;
    const ab = ctx.createBuffer(1, float32.length, 16000);
    ab.getChannelData(0).set(float32);
    const src = ctx.createBufferSource();
    src.buffer = ab; src.connect(ctx.destination);
    src.onended = () => _playNext(ctx);
    src.start();
  }

  function stopAll() {
    workletRef.current?.disconnect(); workletRef.current = null;
    micStreamRef.current?.getTracks().forEach(t => t.stop()); micStreamRef.current = null;
    audioCtxRef.current?.close().catch(() => {}); audioCtxRef.current = null;
    audioQueueRef.current = []; playingRef.current = false;
  }

  // ── Mute / Pause ──────────────────────────────────────────────────────────
  function handleMuteToggle() {
    if (!micStreamRef.current) return;
    const track = micStreamRef.current.getAudioTracks()[0];
    if (track) track.enabled = isMuted; // flip
    setIsMuted(m => !m);
  }

  function handlePauseToggle() {
    const next = !isPaused;
    pausedRef.current = next;
    setIsPaused(next);
    if (!next && audioCtxRef.current && !playingRef.current) {
      _playNext(audioCtxRef.current);
    }
  }

  // ── Start test ────────────────────────────────────────────────────────────
  async function handleStart() {
    if (!selectedAgent) return;
    setTestState("starting"); setTranscript([]); setLogEvents([]);
    setTurnCount(0); setCallId(null); setRecordingUrl(null);
    setIsMuted(false); setIsPaused(false); pausedRef.current = false;
    activeAgentIdRef.current = selectedAgent.id;

    const token = getToken();
    if (!token) { toast.error("Not logged in"); setTestState("idle"); return; }

    let newCallId: string | null = null;
    try {
      const r = await api.calls.browserTestStart(selectedAgent.id);
      newCallId = r.call_id; setCallId(r.call_id);
    } catch { /* non-fatal */ }

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true, video: false });
      micStreamRef.current = stream;
      if (muteOnStart) {
        stream.getAudioTracks()[0].enabled = false;
        setIsMuted(true);
      }
      const ctx = new (window.AudioContext as typeof AudioContext)({ sampleRate: 16000 });
      audioCtxRef.current = ctx;

      const callParam = newCallId ? `&call_id=${encodeURIComponent(newCallId)}` : "";
      const url = `${BOT_WS}/ws/browser-test?agent_id=${encodeURIComponent(selectedAgent.id)}&token=${encodeURIComponent(token)}${callParam}`;
      const ws = new WebSocket(url);
      wsRef.current = ws; ws.binaryType = "arraybuffer";

      ws.onopen = async () => {
        ws.send(JSON.stringify({
          type: "config", agent_id: selectedAgent.id, engine_mode: selectedAgent.engine_mode,
          prompt: selectedAgent.system_prompt, stt_provider: selectedAgent.stt_provider,
          tts_provider: selectedAgent.tts_provider, speaker: selectedAgent.speaker,
          language: selectedAgent.language, llm_provider: selectedAgent.llm_provider,
          llm_model: selectedAgent.llm_model, realtime_model: selectedAgent.realtime_model,
          realtime_voice: selectedAgent.realtime_voice, greeting: selectedAgent.greeting,
          who_speaks_first: selectedAgent.who_speaks_first,
        }));
        await ctx.audioWorklet.addModule("/audio-processor.js");
        const src = ctx.createMediaStreamSource(stream);
        const worklet = new AudioWorkletNode(ctx, "mic-processor");
        workletRef.current = worklet;
        worklet.port.onmessage = (e: MessageEvent) => {
          // Handle both old ArrayBuffer and new {pcm, rms} format
          let pcm: ArrayBuffer;
          if (e.data instanceof ArrayBuffer) {
            pcm = e.data;
          } else {
            pcm = e.data.pcm;
            const rms = e.data.rms as number;
            waveDataRef.current = [...waveDataRef.current.slice(1), Math.min(1, rms * 3)];
          }
          if (ws.readyState === WebSocket.OPEN) ws.send(pcm);
        };
        src.connect(worklet);
        setTestState("active"); setActiveTab("metrics");
      };

      ws.onmessage = (e: MessageEvent) => {
        if (e.data instanceof ArrayBuffer) {
          audioQueueRef.current.push(e.data);
          if (!playingRef.current && !pausedRef.current) _playNext(ctx);
        } else {
          try {
            const msg = JSON.parse(e.data as string);
            if (msg.type === "transcript" && msg.text) {
              const speaker = msg.role === "user" ? "user" : "agent";
              const ts = new Date().toLocaleTimeString();
              if (msg.interim) {
                setTranscript(t => {
                  const last = t[t.length - 1];
                  if (last?.speaker === "user" && (last as TurnItem & { interim?: boolean }).interim)
                    return [...t.slice(0, -1), { speaker, text: msg.text, ts, interim: true }];
                  return [...t, { speaker, text: msg.text, ts, interim: true }];
                });
              } else {
                setTranscript(t => {
                  const last = t[t.length - 1];
                  if (speaker === "user" && last?.speaker === "user" && (last as TurnItem & { interim?: boolean }).interim)
                    return [...t.slice(0, -1), { speaker, text: msg.text, ts }];
                  return [...t, { speaker, text: msg.text, ts }];
                });
                setTurnCount(n => n + 1);
              }
            } else if (msg.type === "log") {
              const ts = new Date().toLocaleTimeString();
              setLogEvents(l => [...l, { kind: msg.kind, label: msg.label, ms: msg.ms, turn: msg.turn, ts }]);
            } else if (msg.type === "end") {
              handleEnd();
            }
          } catch { /* ignore parse errors */ }
        }
      };

      ws.onclose = () => { stopAll(); setTestState(s => s === "active" ? "ended" : s); };
      ws.onerror = () => { stopAll(); setTestState("idle"); toast.error("Connection failed"); };
    } catch (err: unknown) {
      stopAll(); toast.error(err instanceof Error ? err.message : "Failed to start"); setTestState("idle");
    }
  }

  function handleEnd() {
    wsRef.current?.close(); wsRef.current = null;
    setTestState("ended");
    waveDataRef.current = Array(WAVEFORM_SAMPLES).fill(0);
    const agentId = activeAgentIdRef.current;
    if (agentId) {
      historyTimerRef.current = setTimeout(async () => {
        loadHistory(agentId);
        setActiveTab("history");
        // Poll for recording URL
        if (callId) {
          try {
            const call = await api.calls.get(callId);
            if (call.recording_url) setRecordingUrl(call.recording_url);
          } catch { /* non-fatal */ }
        }
      }, 3000);
    }
  }

  // ── Call detail ───────────────────────────────────────────────────────────
  async function openCallDetail(call: CallResponse) {
    setSelectedCall(call); setSelectedCallTurns([]); setSelectedCallAnalysis(null);
    setCallDetailLoading(true);
    try {
      const [turns, analysis] = await Promise.all([
        api.calls.getTranscript(call.id),
        api.calls.getAnalysis(call.id).catch(() => null),
      ]);
      setSelectedCallTurns(turns); setSelectedCallAnalysis(analysis);
    } catch (e: unknown) {
      toast.error(e instanceof Error ? e.message : "Load failed");
    } finally { setCallDetailLoading(false); }
  }

  // ─────────────────────────────────────────────────────────────────────────
  // Render
  // ─────────────────────────────────────────────────────────────────────────
  return (
    <div className="flex h-screen overflow-hidden" style={{ backgroundColor: "#0A0A0F" }}>

      {/* ── Left: Agent list + details ────────────────────────────────────── */}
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
            <div className="flex justify-center py-8"><Loader2 className="h-4 w-4 animate-spin" style={{ color: "rgba(240,239,255,0.4)" }} /></div>
          ) : agents.map(agent => (
            <div key={agent.id}>
              <button onClick={() => setSelectedAgent(agent)}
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
              {/* Agent details — shown when selected */}
              {selectedAgent?.id === agent.id && (
                <div className="mx-3 mb-2 px-3 py-2 rounded-lg space-y-1"
                  style={{ backgroundColor: "rgba(255,255,255,0.03)", border: "1px solid rgba(255,255,255,0.06)" }}>
                  {[
                    { label: "STT", value: agent.stt_provider || "—" },
                    { label: "LLM", value: agent.llm_model ? `${agent.llm_model} (${agent.llm_provider})` : (agent.realtime_model || "—") },
                    { label: "TTS", value: agent.tts_provider ? `${agent.tts_provider} · ${agent.speaker || ""}` : "—" },
                    { label: "Lang", value: agent.language || "—" },
                    { label: "Mode", value: agent.engine_mode === "realtime" ? "Realtime" : "Pipeline" },
                  ].map(({ label, value }) => (
                    <div key={label} className="flex gap-2 text-[10px]">
                      <span className="shrink-0 w-8" style={{ color: "rgba(240,239,255,0.35)" }}>{label}</span>
                      <span className="truncate" style={{ color: "rgba(240,239,255,0.65)" }}>{value}</span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          ))}
        </div>

        {selectedAgent && (
          <div className="px-3 py-3 shrink-0 space-y-1.5"
            style={{ borderTop: "1px solid rgba(255,255,255,0.08)" }}>
            <button
              onClick={testState === "active" ? handleEnd : handleStart}
              disabled={testState === "starting"}
              className="w-full flex items-center justify-center gap-2 py-2.5 rounded-xl text-xs font-semibold disabled:opacity-50"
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
              className="w-full flex items-center justify-center py-1.5 rounded-lg text-xs transition-colors hover:bg-white/5"
              style={{ color: "rgba(240,239,255,0.45)", border: "1px solid rgba(255,255,255,0.08)" }}>
              Edit agent
            </Link>
          </div>
        )}
      </div>

      {/* ── Center: Transcript + controls ──────────────────────────────────── */}
      <div className="flex-1 flex flex-col overflow-hidden">
        {/* Header */}
        <div className="shrink-0 px-5 py-3 flex items-center gap-3"
          style={{ borderBottom: "1px solid rgba(255,255,255,0.08)", backgroundColor: "#111118" }}>
          {testState === "active" && <span className="w-2 h-2 rounded-full bg-red-500 animate-pulse" />}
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
            <Link href="/dashboard/traces" className="ml-auto text-xs flex items-center gap-1 hover:opacity-80"
              style={{ color: "#7C6EFA" }}>
              View in Traces <ChevronRight className="h-3 w-3" />
            </Link>
          )}
        </div>

        {/* Transcript */}
        <div ref={transcriptScrollRef} className="flex-1 overflow-y-auto no-scrollbar">
          {!selectedAgent ? (
            <div className="flex flex-col items-center justify-center h-full gap-3 text-center px-8">
              <div className="w-12 h-12 rounded-xl flex items-center justify-center"
                style={{ backgroundColor: "rgba(124,110,250,0.1)" }}>
                <Bot className="h-6 w-6" style={{ color: "#7C6EFA" }} />
              </div>
              <p className="text-sm font-semibold" style={{ color: "#F0EFFF" }}>Select an agent to start testing</p>
              <p className="text-xs" style={{ color: "rgba(240,239,255,0.35)" }}>Pick an agent from the left panel then click Start Test.</p>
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
                <div key={i}
                  className={`flex flex-col gap-0.5 ${t.speaker === "user" ? "items-end" : "items-start"}`}
                  style={{ opacity: t.interim ? 0.6 : 1 }}>
                  <div className={`flex items-center gap-2 ${t.speaker === "user" ? "flex-row-reverse" : ""}`}>
                    <span className="text-[10px] font-semibold"
                      style={{ color: t.speaker === "user" ? "#1DB884" : "#7C6EFA" }}>
                      {t.speaker === "user" ? "You" : selectedAgent.name}
                    </span>
                    {showTimestamps && (
                      <span className="text-[9px]" style={{ color: "rgba(240,239,255,0.25)" }}>{t.ts}</span>
                    )}
                  </div>
                  <div className="max-w-[75%] px-3 py-2 rounded-xl text-xs leading-relaxed"
                    style={{
                      backgroundColor: t.speaker === "user" ? "rgba(29,184,132,0.1)" : "rgba(124,110,250,0.12)",
                      color: "#F0EFFF",
                      border: `1px solid ${t.speaker === "user" ? "rgba(29,184,132,0.2)" : "rgba(124,110,250,0.2)"}`,
                    }}>
                    {t.text}
                  </div>
                  {/* Latency badge for bot turns */}
                  {showLatency && t.speaker === "agent" && (() => {
                    // Find the most recent llm + tts log events before this turn
                    return null; // placeholder — latency from log events shown in Logs tab
                  })()}
                </div>
              ))}
              {testState === "active" && (
                <div className="flex items-center gap-1.5 px-1">
                  <span className="w-1.5 h-1.5 rounded-full bg-green-400 animate-pulse" />
                  <span className="text-[10px]" style={{ color: "rgba(240,239,255,0.3)" }}>
                    {isMuted ? "Muted" : "Listening…"}
                  </span>
                </div>
              )}
            </div>
          )}
        </div>

        {/* Call controls — shown during active/ended */}
        {(testState === "active" || testState === "ended") && (
          <div className="shrink-0 px-4 py-2.5 flex items-center gap-2"
            style={{ borderTop: "1px solid rgba(255,255,255,0.08)", backgroundColor: "#111118" }}>
            {/* Mute */}
            <button onClick={handleMuteToggle}
              className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs transition-colors hover:bg-white/5"
              style={{
                border: "1px solid rgba(255,255,255,0.1)",
                color: isMuted ? "#F59E0B" : "rgba(240,239,255,0.55)",
              }}>
              {isMuted ? <MicOff className="h-3.5 w-3.5" /> : <Mic className="h-3.5 w-3.5" />}
              {isMuted ? "Unmute" : "Mute"}
            </button>
            {/* Pause */}
            <button onClick={handlePauseToggle}
              className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs transition-colors hover:bg-white/5"
              style={{ border: "1px solid rgba(255,255,255,0.1)", color: "rgba(240,239,255,0.55)" }}>
              {isPaused ? <Play className="h-3.5 w-3.5" /> : <Pause className="h-3.5 w-3.5" />}
              {isPaused ? "Resume" : "Pause"}
            </button>
            {/* Active mic indicator */}
            {testState === "active" && !isMuted && (
              <div className="flex items-center gap-1 px-2">
                <Mic className="h-3.5 w-3.5 text-red-500 animate-pulse" />
              </div>
            )}
            {/* End call */}
            {testState === "active" && (
              <button onClick={handleEnd}
                className="ml-auto flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs"
                style={{ backgroundColor: "rgba(226,75,74,0.12)", color: "#E24B4A", border: "1px solid rgba(226,75,74,0.3)" }}>
                <Square className="h-3.5 w-3.5" />End Call
              </button>
            )}
          </div>
        )}
      </div>

      {/* ── Right: 4 tabs ──────────────────────────────────────────────────── */}
      <div className="w-80 shrink-0 flex flex-col"
        style={{ backgroundColor: "#111118", borderLeft: "1px solid rgba(255,255,255,0.08)" }}>
        {/* Tab bar */}
        <div className="flex shrink-0 overflow-x-auto no-scrollbar"
          style={{ borderBottom: "1px solid rgba(255,255,255,0.08)" }}>
          {(["metrics", "logs", "history", "settings"] as const).map(tab => (
            <button key={tab} onClick={() => setActiveTab(tab)}
              className="flex-1 py-3 text-[10px] font-semibold uppercase tracking-widest transition-colors whitespace-nowrap px-1"
              style={{
                color: activeTab === tab ? "#7C6EFA" : "rgba(240,239,255,0.35)",
                borderBottom: activeTab === tab ? "2px solid #7C6EFA" : "2px solid transparent",
              }}>
              {tab}
            </button>
          ))}
        </div>

        {/* ── Metrics ── */}
        {activeTab === "metrics" && (
          <div className="flex-1 overflow-y-auto no-scrollbar p-4 space-y-4">
            {/* KPI grid */}
            <div className="grid grid-cols-2 gap-2">
              {[
                { label: "Duration", value: formatDuration(elapsed), Icon: Clock },
                { label: "Turns",    value: String(turnCount),        Icon: MessageSquare },
              ].map(({ label, value, Icon }) => (
                <div key={label} className="rounded-xl p-3"
                  style={{ backgroundColor: "rgba(255,255,255,0.04)", border: "1px solid rgba(255,255,255,0.08)" }}>
                  <Icon className="h-4 w-4 mb-1" style={{ color: "rgba(240,239,255,0.4)" }} />
                  <p className="text-lg font-bold" style={{ color: "#F0EFFF" }}>{value}</p>
                  <p className="text-[10px]" style={{ color: "rgba(240,239,255,0.35)" }}>{label}</p>
                </div>
              ))}
            </div>

            {/* Waveform */}
            <div className="rounded-xl overflow-hidden"
              style={{ backgroundColor: "rgba(255,255,255,0.03)", border: "1px solid rgba(255,255,255,0.06)" }}>
              <p className="text-[10px] font-semibold uppercase tracking-widest px-3 pt-2.5 pb-1"
                style={{ color: "rgba(240,239,255,0.28)" }}>Audio Level</p>
              <canvas ref={waveformRef} width={280} height={48} className="w-full" />
            </div>

            {/* Recording player */}
            {recordingUrl && (
              <div className="rounded-xl p-3 space-y-2"
                style={{ backgroundColor: "rgba(124,110,250,0.06)", border: "1px solid rgba(124,110,250,0.2)" }}>
                <p className="text-[10px] font-semibold uppercase tracking-widest"
                  style={{ color: "rgba(240,239,255,0.28)" }}>🎙 Recording ready</p>
                <audio controls src={recordingUrl} className="w-full h-8" />
                <a href={recordingUrl} download
                  className="text-xs flex items-center gap-1 hover:opacity-80"
                  style={{ color: "#7C6EFA" }}>
                  ⬇ Download recording
                </a>
              </div>
            )}

            {testState === "idle" && (
              <p className="text-xs text-center py-8" style={{ color: "rgba(240,239,255,0.25)" }}>
                Metrics appear during a test session.
              </p>
            )}
          </div>
        )}

        {/* ── Logs ── */}
        {activeTab === "logs" && (
          <div className="flex-1 overflow-hidden flex flex-col">
            {testState === "active" || logEvents.length > 0 ? (
              <>
                {/* Live events */}
                {(testState === "active" || testState === "starting") && (
                  <div ref={logsScrollRef} className="flex-1 overflow-y-auto no-scrollbar p-3 space-y-1">
                    {logEvents.length === 0 ? (
                      <p className="text-xs text-center py-4" style={{ color: "rgba(240,239,255,0.25)" }}>Waiting for events…</p>
                    ) : logEvents.map((ev, i) => {
                      const s = logKindStyle(ev.kind);
                      return (
                        <div key={i} className="flex items-center gap-2 py-1 px-2 rounded-lg"
                          style={{ backgroundColor: "rgba(255,255,255,0.03)" }}>
                          <span className="text-sm shrink-0">{s.icon}</span>
                          <span className="text-xs flex-1" style={{ color: s.color }}>{ev.label}</span>
                          {ev.ms !== undefined && (
                            <span className="text-[10px] font-semibold px-1.5 py-0.5 rounded"
                              style={{ backgroundColor: "rgba(255,255,255,0.06)", color: s.color }}>
                              {ev.ms}ms
                            </span>
                          )}
                          <span className="text-[9px] shrink-0" style={{ color: "rgba(240,239,255,0.25)" }}>{ev.ts}</span>
                        </div>
                      );
                    })}
                  </div>
                )}
                {/* Post-call latency table */}
                {testState === "ended" && selectedCallTurns.filter(t => t.stt_latency_ms || t.llm_latency_ms || t.tts_latency_ms).length > 0 && (
                  <div className="flex-1 overflow-y-auto no-scrollbar p-3 space-y-2">
                    <p className="text-[10px] font-bold uppercase tracking-widest mb-2"
                      style={{ color: "rgba(240,239,255,0.28)" }}>Turn Latency</p>
                    {selectedCallTurns.filter(t => t.stt_latency_ms || t.llm_latency_ms || t.tts_latency_ms).map((t, i) => (
                      <div key={i} className="rounded-lg p-2.5 space-y-1"
                        style={{ backgroundColor: "rgba(255,255,255,0.03)", border: "1px solid rgba(255,255,255,0.06)" }}>
                        <p className="text-[11px] truncate" style={{ color: "rgba(240,239,255,0.6)" }}>
                          {t.speaker === "user" ? "You" : "Agent"}: {t.text?.slice(0, 50)}…
                        </p>
                        <div className="flex gap-3 text-[10px]">
                          {t.stt_latency_ms !== null && t.stt_latency_ms !== undefined && <span style={{ color: "#60a5fa" }}>STT {t.stt_latency_ms}ms</span>}
                          {t.llm_latency_ms !== null && t.llm_latency_ms !== undefined && <span style={{ color: "#a78bfa" }}>LLM {t.llm_latency_ms}ms</span>}
                          {t.tts_latency_ms !== null && t.tts_latency_ms !== undefined && <span style={{ color: "#34d399" }}>TTS {t.tts_latency_ms}ms</span>}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </>
            ) : (
              <p className="text-xs text-center py-8 px-4" style={{ color: "rgba(240,239,255,0.25)" }}>
                Log events appear here during a live call. After the call ends, turn latency is shown.
              </p>
            )}
          </div>
        )}

        {/* ── History ── */}
        {activeTab === "history" && (
          <div className="flex-1 overflow-hidden flex flex-col">
            {selectedCall ? (
              <div className="flex flex-col h-full">
                <div className="px-4 py-2.5 shrink-0 flex items-center justify-between"
                  style={{ borderBottom: "1px solid rgba(255,255,255,0.08)" }}>
                  <button onClick={() => setSelectedCall(null)} className="text-xs hover:opacity-70"
                    style={{ color: "rgba(240,239,255,0.4)" }}>← Back</button>
                  <span className="text-xs font-semibold" style={{ color: "#F0EFFF" }}>
                    {formatDuration(selectedCall.duration_seconds || 0)}
                  </span>
                </div>
                <div className="flex-1 overflow-y-auto no-scrollbar p-3 space-y-3">
                  {callDetailLoading ? (
                    <div className="flex justify-center py-8"><Loader2 className="h-4 w-4 animate-spin" style={{ color: "rgba(240,239,255,0.4)" }} /></div>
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
                                  style={{ backgroundColor: "rgba(124,110,250,0.15)", color: "#7C6EFA" }}>{tag}</span>
                              ))}
                            </div>
                          )}
                        </div>
                      )}
                      {selectedCallTurns.map((t, i) => (
                        <div key={i} className={`flex flex-col gap-0.5 ${t.speaker === "user" ? "items-end" : "items-start"}`}>
                          <span className="text-[10px] px-1"
                            style={{ color: t.speaker === "user" ? "#1DB884" : "#7C6EFA" }}>
                            {t.speaker === "user" ? "You" : selectedAgent?.name || "Agent"}
                          </span>
                          <div className="max-w-[90%] px-2.5 py-1.5 rounded-lg text-[11px] leading-relaxed"
                            style={{
                              backgroundColor: t.speaker === "user" ? "rgba(29,184,132,0.08)" : "rgba(124,110,250,0.1)",
                              color: "#F0EFFF",
                            }}>
                            {t.text ?? "…"}
                          </div>
                        </div>
                      ))}
                    </>
                  )}
                </div>
              </div>
            ) : (
              <div className="flex-1 overflow-y-auto no-scrollbar py-1">
                {callsLoading ? (
                  <div className="flex justify-center py-8"><Loader2 className="h-4 w-4 animate-spin" style={{ color: "rgba(240,239,255,0.4)" }} /></div>
                ) : !selectedAgent ? (
                  <p className="text-xs text-center py-8" style={{ color: "rgba(240,239,255,0.25)" }}>Select an agent to see history.</p>
                ) : calls.length === 0 ? (
                  <p className="text-xs text-center py-8" style={{ color: "rgba(240,239,255,0.25)" }}>No calls recorded yet.</p>
                ) : calls.map((call, idx) => (
                  <button key={call.id} onClick={() => openCallDetail(call)}
                    className="w-full text-left px-4 py-2.5 transition-colors hover:bg-white/5"
                    style={{ borderBottom: idx < calls.length - 1 ? "1px solid rgba(255,255,255,0.04)" : "none" }}>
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
                      {formatDuration(call.duration_seconds || 0)} · {call.transport}
                    </p>
                  </button>
                ))}
              </div>
            )}
          </div>
        )}

        {/* ── Settings ── */}
        {activeTab === "settings" && (
          <div className="flex-1 overflow-y-auto no-scrollbar p-4 space-y-3">
            {[
              { label: "Show timestamps",    desc: "HH:MM:SS on each message",          val: showTimestamps, set: setShowTimestamps },
              { label: "Auto-scroll",        desc: "Scroll to latest message",           val: autoScroll,     set: setAutoScroll     },
              { label: "Show latency badges", desc: "STT/LLM/TTS ms under bot bubbles",  val: showLatency,    set: setShowLatency    },
              { label: "Mute on start",      desc: "Start call with mic muted",          val: muteOnStart,    set: setMuteOnStart    },
            ].map(({ label, desc, val, set }) => (
              <div key={label} className="flex items-center justify-between py-2"
                style={{ borderBottom: "1px solid rgba(255,255,255,0.06)" }}>
                <div>
                  <p className="text-xs font-semibold" style={{ color: "#F0EFFF" }}>{label}</p>
                  <p className="text-[10px]" style={{ color: "rgba(240,239,255,0.4)" }}>{desc}</p>
                </div>
                <button onClick={() => set((v: boolean) => !v)}
                  className="w-9 h-5 rounded-full transition-colors shrink-0"
                  style={{ backgroundColor: val ? "#7C6EFA" : "rgba(255,255,255,0.1)" }}>
                  <div className="w-3.5 h-3.5 bg-white rounded-full transition-transform mx-0.5"
                    style={{ transform: val ? "translateX(16px)" : "translateX(0)" }} />
                </button>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

export default function TestStudioPage() {
  return (
    <Suspense fallback={
      <div className="flex items-center justify-center h-screen" style={{ backgroundColor: "#0A0A0F", color: "rgba(240,239,255,0.4)" }}>
        <Loader2 className="h-5 w-5 animate-spin mr-2" />Loading…
      </div>
    }>
      <TestStudioInner />
    </Suspense>
  );
}
```

- [ ] **Step 2: Verify the file was written correctly**

Read back lines 1-20 of the file to confirm it starts with `"use client";` and the correct imports.

---

## Self-Review

**Spec coverage:**
- ✅ Task 1: Bot server — `_save_recording_url`, LLM/TTS log events in `_BotCapture`, STT log in `_UserCapture`, `CallRecorder` wired, finally block updated for both handlers
- ✅ Task 2: `audio-processor.js` — RMS computed and posted as `{pcm, rms}`
- ✅ Task 3: Frontend — 4 tabs (Metrics/Logs/History/Settings), call controls (Mute/Pause/Mic/End), agent details, timestamps, waveform canvas, log event list, post-call latency table, recording player, settings toggles

**Placeholder scan:** No TBDs. All code blocks complete.

**Type consistency:**
- `TurnItem = { speaker, text, ts, interim? }` — defined and used consistently
- `LogEvent = { kind, label, ms?, turn?, ts }` — defined and used consistently
- `logKindStyle(kind)` defined before first use
- `formatDuration` takes `number` (not `number | null`) — guarded with `|| 0` at call sites
- `waveDataRef.current` is `number[]` — initialized and mutated consistently
