"""
Skill flow executor.

Walks the node graph of a saved skill and executes each step:
  Trigger → HTTP Request → (Transform / Condition / SetVar) → Respond to AI

Returns a plain-text string that gets fed back to the LLM as the tool result.
"""
import json
import logging
import re

import httpx

logger = logging.getLogger(__name__)


def _render(template: str, ctx: dict) -> str:
    """Replace {{key}} / {{nested.key}} tokens in a string."""
    def _get(keys: list[str], obj):
        for k in keys:
            if isinstance(obj, dict):
                obj = obj.get(k, "")
            else:
                return ""
        return str(obj) if obj is not None else ""

    def replace(m: re.Match) -> str:
        return _get(m.group(1).strip().split("."), ctx)

    return re.sub(r"\{\{(.+?)\}\}", replace, template)


def _safe_eval(expr: str, data, params: dict):
    """Evaluate a JS-style expression (return ...) in a restricted Python context."""
    code = expr.strip()
    if code.startswith("return "):
        code = code[7:]
    try:
        return eval(code, {"__builtins__": {}, "json": json}, {"data": data, "params": params})
    except Exception as exc:
        logger.warning("[Skill] eval error: %s", exc)
        return None


def _tool_name(skill: dict) -> str | None:
    trigger = next((n for n in skill.get("nodes", []) if n["type"] == "trigger"), None)
    return trigger["data"].get("toolName") if trigger else None


def skill_to_openai_tool(skill: dict) -> dict | None:
    trigger = next((n for n in skill.get("nodes", []) if n["type"] == "trigger"), None)
    if not trigger:
        return None
    d = trigger.get("data", {})
    params = d.get("params", [])
    props = {p["name"]: {"type": p.get("type", "string")} for p in params if p.get("name")}
    return {
        "type": "function",
        "function": {
            "name": d.get("toolName", "unknown_tool"),
            "description": d.get("description", ""),
            "parameters": {
                "type": "object",
                "properties": props,
                "required": list(props.keys()),
            },
        },
    }


def skill_to_realtime_tool(skill: dict) -> dict | None:
    """Flat format required by the OpenAI Realtime API."""
    trigger = next((n for n in skill.get("nodes", []) if n["type"] == "trigger"), None)
    if not trigger:
        return None
    d = trigger.get("data", {})
    params = d.get("params", [])
    props = {p["name"]: {"type": p.get("type", "string")} for p in params if p.get("name")}
    return {
        "type": "function",
        "name": d.get("toolName", "unknown_tool"),
        "description": d.get("description", ""),
        "parameters": {
            "type": "object",
            "properties": props,
            "required": list(props.keys()),
        },
    }


def skill_to_claude_tool(skill: dict) -> dict | None:
    trigger = next((n for n in skill.get("nodes", []) if n["type"] == "trigger"), None)
    if not trigger:
        return None
    d = trigger.get("data", {})
    params = d.get("params", [])
    props = {p["name"]: {"type": p.get("type", "string")} for p in params if p.get("name")}
    return {
        "name": d.get("toolName", "unknown_tool"),
        "description": d.get("description", ""),
        "input_schema": {
            "type": "object",
            "properties": props,
            "required": list(props.keys()),
        },
    }


async def execute_skill(skill: dict, tool_args: dict) -> str:
    """Execute a skill flow and return the result text for the LLM."""
    nodes = {n["id"]: n for n in skill.get("nodes", [])}
    edges = skill.get("edges", [])

    # adjacency: node_id → { output_port → target_node_id }
    adj: dict[str, dict[str, str]] = {}
    for e in edges:
        adj.setdefault(e["from"], {})[e.get("fp", "out")] = e["to"]

    trigger = next((n for n in skill.get("nodes", []) if n["type"] == "trigger"), None)
    if not trigger:
        return "Skill error: no trigger node."

    ctx = {"params": tool_args}
    data = {}
    current_id = adj.get(trigger["id"], {}).get("out")
    steps = 0

    while current_id and steps < 15:
        steps += 1
        node = nodes.get(current_id)
        if not node:
            break
        ntype = node["type"]
        nd = node.get("data", {})

        if ntype == "http":
            method = nd.get("method", "GET")
            url = _render(nd.get("url", ""), {**ctx, "data": data})
            headers: dict = {}
            if nd.get("headers"):
                try:
                    headers = json.loads(_render(nd["headers"], {**ctx, "data": data}))
                except Exception:
                    pass
            body = None
            if nd.get("body") and method in ("POST", "PUT", "PATCH"):
                try:
                    body = json.loads(_render(nd["body"], {**ctx, "data": data}))
                except Exception:
                    body = _render(nd["body"], {**ctx, "data": data})
            try:
                async with httpx.AsyncClient(timeout=10) as client:
                    resp = await client.request(method, url, headers=headers, json=body if isinstance(body, dict) else None)
                    resp.raise_for_status()
                    try:
                        data = resp.json()
                    except Exception:
                        data = {"text": resp.text, "status_code": resp.status_code}
                ctx["data"] = data
                logger.info("[Skill] HTTP %s %s → %d", method, url, resp.status_code)
                current_id = adj.get(current_id, {}).get("success")
            except Exception as exc:
                logger.error("[Skill] HTTP error: %s", exc)
                data = {"error": str(exc)}
                ctx["data"] = data
                current_id = adj.get(current_id, {}).get("error")

        elif ntype == "transform":
            result = _safe_eval(nd.get("expression", "return data"), data, tool_args)
            if result is not None:
                data = result
                ctx["data"] = data
            current_id = adj.get(current_id, {}).get("out")

        elif ntype == "setvar":
            var_name = nd.get("varName", "")
            if var_name:
                ctx[var_name] = _render(nd.get("value", ""), {**ctx, "data": data})
            current_id = adj.get(current_id, {}).get("out")

        elif ntype == "condition":
            result = _safe_eval(nd.get("expression", "return false"), data, tool_args)
            port = "true" if result else "false"
            current_id = adj.get(current_id, {}).get(port)

        elif ntype == "respond":
            return _render(nd.get("template", ""), {**ctx, "data": data})

        else:
            break

    return "The action completed but no response was configured."
