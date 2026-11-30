# Test Studio UI Restore + Enhancements

**Date:** 2026-06-27
**Scope:** `smax_frontend/app/dashboard/test/page.tsx`, `smax_frontend/public/audio-processor.js`, `backend/bot/browser_handler.py`

---

## Goal

Restore the original Test Studio UI design (call controls, agent details, waveform, Logs tab, Settings tab) while keeping the real-data integration already implemented. Add live log events from the bot server, and save call audio recordings to Supabase Storage.

---

## Section 1 — Overall UI Structure

Three-panel layout:

**Left (260px)** — Agent picker + agent details
- Agent list: name + engine mode badge, click to select
- Selected agent shows config summary below its row: STT provider, LLM model, TTS provider, voice, language (derived from `AgentResponse` fields — no extra API call)
- Start/End Call button + Edit agent link pinned at bottom

**Center (flex-1)** — Live session
- Header: agent name, live timer, LIVE badge
- Transcript area: chat bubbles with `HH:MM:SS` timestamps on each message (from `Date.now()` at message arrival)
- Call controls bar pinned at bottom: Mute, Pause, Mic indicator, End Call

**Right (320px)** — Four tabs: **Metrics / Logs / History / Settings**

---

## Section 2 — Call Controls + Agent Details

### Call Controls Bar

| Control | Behavior |
|---|---|
| **Mute** | Toggles `micStreamRef.current.getTracks()[0].enabled`. `MicOff` icon + amber tint when muted |
| **Pause** | Sets `pausedRef` flag; audio play loop checks it before playing next buffer. `Play` icon when paused |
| **Mic indicator** | Pulsing red `Mic` icon — visible when active and not muted |
| **End Call** | Calls `handleEnd()`, red destructive styling |

Controls visible only when `testState === "active" || testState === "ended"`.

### Agent Details (left panel, below selected agent row)

```
STT     {stt_provider}
LLM     {llm_model} ({llm_provider})
TTS     {tts_provider} · {speaker}
Voice   {language}
Mode    Pipeline | Realtime
```

### Timestamps

`TurnItem` type extended: `{ speaker: string; text: string; ts: string; interim?: boolean }`

`ts` = `new Date().toLocaleTimeString()` captured at `ws.onmessage` time.

---

## Section 3 — Live Log Events

### Bot Server Changes (`browser_handler.py`)

New log events sent via `_send()` alongside transcript events:

```json
{"type": "log", "kind": "stt",  "label": "Speech recognized", "ms": 320}
{"type": "log", "kind": "llm",  "label": "LLM responded",      "ms": 440}
{"type": "log", "kind": "tts",  "label": "TTS generated",      "ms": 190}
{"type": "log", "kind": "turn", "label": "Turn complete",       "turn": 3}
```

**Additions to `_BotCapture`** (both `_handle_pipeline` and `_handle_realtime`):
- Add `_llm_start: float = 0.0` field
- On `LLMFullResponseStartFrame`: record `asyncio.get_event_loop().time()`
- On `LLMFullResponseEndFrame`: compute ms elapsed, send `llm` log event
- Add `_tts_start: float = 0.0` field  
- On `TTSStartedFrame`: record time (import `TTSStartedFrame` from `pipecat.frames.frames`)
- On `TTSStoppedFrame`: compute ms elapsed, send `tts` log event

**Additions to `_UserCapture`**:
- On `TranscriptionFrame`: send `stt` log event (ms = 0 if timing unknown)

### Frontend Logs Tab

**During call** — scrolling real-time event list:
- Each row: colored icon (🎙 blue=stt, 🤖 purple=llm, 🔊 green=tts) + label + `{ms}ms` badge + timestamp
- Auto-scrolls to latest

**After call** — switches to per-turn latency table from `api.calls.getTranscript(callId)`:
- Columns: Turn # · Speaker · Text (50 chars) · STT ms · LLM ms · TTS ms
- Only rows with at least one latency value shown

---

## Section 4 — Audio Waveform + Settings Tab

### Audio Waveform (Metrics tab)

- `<canvas>` element: 100% wide × 48px tall
- Amplitude data: `mic-processor` AudioWorklet posts `{ pcm: ArrayBuffer, rms: number }` each frame
- Frontend stores last 60 RMS samples in a ring buffer
- `requestAnimationFrame` draws 60 scrolling bars, colored green→amber→red by level
- Flat line when muted, idle, or `testState !== "active"`

**Change to `public/audio-processor.js`:**
```js
// After computing `out` (Int16Array):
let sum = 0;
for (let i = 0; i < outLen; i++) sum += (out[i] / 32768) ** 2;
const rms = Math.sqrt(sum / Math.max(outLen, 1));
this.port.postMessage({ pcm: out.buffer, rms }, [out.buffer]);
```

Frontend `worklet.port.onmessage` handles both old `ArrayBuffer` format and new `{ pcm, rms }` object for backward compatibility.

### Settings Tab (local state only, no API calls)

| Setting | Default | State var | Effect |
|---|---|---|---|
| Show timestamps | On | `showTimestamps` | Hides/shows HH:MM:SS on bubbles |
| Auto-scroll | On | `autoScroll` | Enables/disables scroll-to-bottom |
| Show latency badges | Off | `showLatency` | Shows STT/LLM/TTS ms under bot bubbles |
| Mute on start | Off | `muteOnStart` | Starts call muted |

---

## Section 5 — Call Audio Recording (Supabase Storage)

### Bot Server Changes (`browser_handler.py`)

The `CallRecorder` class (`bot/processors/audio_recorder.py`) already handles Supabase Storage upload. Wire it into the browser pipeline:

**At session start** (when `call_id` is available):
```python
from bot.processors.audio_recorder import CallRecorder
recorder = CallRecorder(call_id, org_id) if call_id else None
```

Add `recorder.processor` to pipeline **before** `transport.output()`.

**In the finally block**, after `_end_browser_call`:
```python
if recorder:
    loop = asyncio.get_running_loop()
    url = await loop.run_in_executor(None, recorder.upload)
    if url:
        await loop.run_in_executor(None, _save_recording_url, call_id, org_id, url)
```

**New `_save_recording_url` helper** (module-level sync function):
```python
def _save_recording_url(call_id: str, org_id: str, url: str) -> None:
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

### Frontend (Metrics tab, after call ends)

After `testState === "ended"`, poll `api.calls.get(callId)` once after 3 seconds. If `recording_url` is set, show an audio player:

```
🎙 Recording ready   ▶ Play   ⬇ Download
```

Native `<audio controls>` element with `src={recording_url}`. Download link uses `download` attribute.

### Prerequisite

Create a `recordings` bucket in the Supabase Storage dashboard with **public access** enabled.

---

## Files Changed

| File | Change |
|---|---|
| `smax_frontend/app/dashboard/test/page.tsx` | Full rewrite restoring original UI + all new features |
| `smax_frontend/public/audio-processor.js` | Add RMS postMessage |
| `backend/bot/browser_handler.py` | Add log events, `CallRecorder`, `_save_recording_url` |

---

## Out of Scope

- Recording playback in the Traces page (separate feature)
- LLM traces tab
- Outbound test calls via Twilio
