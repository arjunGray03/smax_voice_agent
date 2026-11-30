"""
Pre-warmed OpenAI Realtime WebSocket connection pool.

Keeps one idle WebSocket connection per model ready so that
handle_realtime_stream can skip the ~1.5s handshake + session.created wait.

Usage:
    from app.core.realtime_prewarm import start_warmup, claim_warm_connection

    # At server startup:
    start_warmup("gpt-realtime-2", api_key)

    # In the call handler:
    ws = await claim_warm_connection("gpt-realtime-2", api_key)
    # ws is None on cold-start or pool-empty — fall back gracefully

NOTE (2026-05-12): OpenAI deprecated and removed the Realtime Beta API.
  - The `OpenAI-Beta: realtime=v1` header must NOT be sent — the server
    closes the connection with code 4000 / beta_api_shape_disabled.
  - The GA session handshake no longer sends `session.created`; it sends
    `session.created` only on fresh GA connections.  We wait for either
    `session.created` OR `session.updated` so the pool works whether OpenAI
    sends one or both events on connect.
  - Use `gpt-realtime-2` (or `gpt-realtime-mini`) instead of the deprecated
    `gpt-4o-realtime-preview` / `gpt-realtime-1.5` model names.
"""
import asyncio
import json
import logging

logger = logging.getLogger(__name__)

# model_name → open WebSocket object (websockets library)
_pool: dict[str, object] = {}

# model_name → background drainer task keeping the idle ws alive
_drainer_tasks: dict[str, asyncio.Task] = {}

# Models currently being warmed — prevents double-warm races
_warming: set[str] = set()

# GA API: events that signal the session is ready for use
_SESSION_READY_EVENTS = {"session.created", "session.updated"}


async def _drain_idle(model: str, ws) -> None:
    """Keep reading from an idle pooled connection so ping/pong is handled.

    The websockets library only auto-responds to server pings when the receive
    loop is active.  Without this, OpenAI's keepalive pings time out (~30s) and
    kill the connection before it is ever claimed.

    This coroutine runs until cancelled (on claim) or until the connection closes.
    """
    try:
        async for _ in ws:
            pass  # discard all server-sent events while idle
    except asyncio.CancelledError:
        pass  # normal path: connection was claimed, drainer cancelled
    except Exception as exc:
        logger.debug("[Prewarm] Idle drainer exiting (model=%s): %s", model, exc)
    finally:
        # If we exit naturally (ws closed) without being claimed, evict from pool
        if _pool.get(model) is ws:
            _pool.pop(model, None)
            logger.warning("[Prewarm] Idle connection closed before claim (model=%s)", model)


async def _warm(model: str, api_key: str) -> None:
    """Establish one OpenAI Realtime GA connection and store it in the pool."""
    if model in _warming:
        return
    _warming.add(model)
    try:
        from websockets.asyncio.client import connect as ws_connect

        url = f"wss://api.openai.com/v1/realtime?model={model}"
        # GA API: Authorization only — do NOT include OpenAI-Beta header.
        headers = {
            "Authorization": f"Bearer {api_key}",
        }
        ws = await asyncio.wait_for(
            ws_connect(url, additional_headers=headers),
            timeout=15,
        )
        # Drain incoming events until OpenAI signals the session is ready.
        # GA sends `session.created` on fresh connect (same as beta), but we
        # also accept `session.updated` as a safety net.
        async for raw in ws:
            evt_type = json.loads(raw).get("type", "")
            if evt_type in _SESSION_READY_EVENTS:
                logger.debug("[Prewarm] Session ready event received: %s (model=%s)", evt_type, model)
                break
            if evt_type == "error":
                data = json.loads(raw)
                raise RuntimeError(
                    f"OpenAI error during prewarm: {data.get('error', {}).get('message', raw)}"
                )

        _pool[model] = ws
        # Keep a background reader so the ws library can respond to pings.
        task = asyncio.create_task(_drain_idle(model, ws))
        _drainer_tasks[model] = task
        logger.info("[Prewarm] OpenAI Realtime connection ready (model=%s)", model)
    except Exception as exc:
        logger.warning(
            "[Prewarm] Failed to pre-warm OpenAI connection (model=%s): %s", model, exc
        )
    finally:
        _warming.discard(model)


def start_warmup(model: str, api_key: str) -> None:
    """Fire-and-forget: start warming a connection if one isn't already ready/in-progress."""
    if model not in _pool and model not in _warming:
        asyncio.create_task(_warm(model, api_key))


async def claim_warm_connection(model: str, api_key: str):
    """Return the pre-warmed WebSocket for *model*, or None if not ready.

    Cancels the idle drainer task and immediately starts a replacement warm
    connection in the background so the next call also gets a warm path.
    """
    ws = _pool.pop(model, None)

    # Cancel the drainer for the connection we just claimed
    drainer = _drainer_tasks.pop(model, None)
    if drainer is not None:
        drainer.cancel()

    # Replenish regardless of whether we got a connection
    start_warmup(model, api_key)

    if ws is not None:
        # Health check: WebSocket must still be open
        try:
            if ws.close_code is not None:
                logger.warning(
                    "[Prewarm] Stale connection discarded (model=%s, close_code=%s)",
                    model, ws.close_code,
                )
                return None
        except Exception:
            return None
        logger.info("[Prewarm] Warm connection claimed (model=%s)", model)

    return ws