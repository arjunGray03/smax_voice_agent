"""
Skills API — CRUD for skill/tool flow definitions.
"""
import json
import logging

from anthropic import AsyncAnthropic
from fastapi import APIRouter, Depends, HTTPException
from app.core.auth_deps import require_admin, require_viewer
from pydantic import BaseModel

from app.config import settings
from app.services.db import create_skill, delete_skill, get_skill, list_skills, update_skill

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/skills", tags=["skills"])

_GENERATE_SYSTEM = """You are an expert at building skill node graphs for a voice AI platform.

A skill is a tool the AI calls mid-conversation. It is defined as a JSON graph of nodes and edges.

NODE TYPES and their `data` fields:
- trigger: { toolName (snake_case, no spaces), description (what the tool does — the LLM reads this), params: [{name, type}] }
- http:    { method (GET/POST/PUT/DELETE), url (supports {{params.x}} and {{data.x}} tokens), headers (JSON string or ""), body (JSON string or "") }
- transform: { expression (Python expression, use `data` dict and `params` dict, e.g. `data.get("result")`) }
- setvar:  { varName, value (template string with {{tokens}}) }
- condition: { expression (Python bool expression, e.g. `data.get("status") == "ok"`) }
- respond: { template (plain text with {{data.field}} and {{params.x}} tokens — returned to LLM) }

EDGE format: { "id": "e1", "from": "<node_id>", "fp": "<output_port>", "to": "<node_id>", "tp": "in" }
Output port names:
- trigger → "out"
- http → "success" (on 2xx) or "error" (on HTTP error)
- transform, setvar → "out"
- condition → "true" or "false"
- respond → terminal, no outputs

Node layout: assign x positions stepping by 300 left-to-right starting at 80, y=200 for main path, y=500 for error branches.

Rules:
- Every skill MUST start with exactly one trigger node.
- Every path MUST end with a respond node.
- Use Python syntax in expressions (== not ===, data.get("key") not data.key).
- toolName must be snake_case with no spaces.
- Keep the graph simple — prefer: trigger → http → respond for basic API calls.

Return ONLY valid JSON in this exact shape:
{
  "name": "<human-readable skill name>",
  "nodes": [ { "id": "n1", "type": "...", "x": 80, "y": 200, "data": {...} }, ... ],
  "edges": [ { "id": "e1", "from": "n1", "fp": "out", "to": "n2", "tp": "in" }, ... ]
}
No explanation, no markdown fences, just the JSON object."""


class SkillBody(BaseModel):
    name: str
    nodes: list
    edges: list


@router.get("")
async def get_skills(_=Depends(require_viewer)) -> list[dict]:
    return await list_skills()


@router.post("", status_code=201)
async def add_skill(body: SkillBody, _=Depends(require_admin)) -> dict:
    return await create_skill(body.name, body.nodes, body.edges)


@router.get("/{skill_id}")
async def fetch_skill(skill_id: str, _=Depends(require_viewer)) -> dict:
    doc = await get_skill(skill_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Skill not found")
    return doc


@router.put("/{skill_id}")
async def edit_skill(skill_id: str, body: SkillBody, _=Depends(require_admin)) -> dict:
    ok = await update_skill(skill_id, body.name, body.nodes, body.edges)
    if not ok:
        raise HTTPException(status_code=404, detail="Skill not found")
    return await get_skill(skill_id)


@router.delete("/{skill_id}", status_code=204)
async def remove_skill(skill_id: str, _=Depends(require_admin)) -> None:
    ok = await delete_skill(skill_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Skill not found")


class GenerateSkillBody(BaseModel):
    prompt: str
    name: str = ""


@router.post("/generate")
async def generate_skill(body: GenerateSkillBody, _=Depends(require_admin)) -> dict:
    """Use Claude to generate a skill node graph from a natural language description."""
    if not settings.ANTHROPIC_API_KEY:
        raise HTTPException(status_code=503, detail="ANTHROPIC_API_KEY not configured")
    if not body.prompt.strip():
        raise HTTPException(status_code=400, detail="Prompt is empty")

    client = AsyncAnthropic(api_key=settings.ANTHROPIC_API_KEY)
    try:
        message = await client.messages.create(
            model=settings.ANTHROPIC_MODEL,
            max_tokens=2000,
            system=_GENERATE_SYSTEM,
            messages=[{"role": "user", "content": body.prompt.strip()}],
        )
        raw = message.content[0].text.strip()
        # Strip markdown code fences if Claude wraps the JSON
        if raw.startswith("```"):
            raw = raw.split("```")[1]
            if raw.startswith("json"):
                raw = raw[4:]
            raw = raw.strip()
        skill_data = json.loads(raw)
    except json.JSONDecodeError as exc:
        logger.error("Skill generate: invalid JSON from Claude: %s", exc)
        raise HTTPException(status_code=502, detail="AI returned invalid JSON") from exc
    except Exception as exc:
        logger.error("Skill generate error: %s", exc)
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    name = body.name.strip() or skill_data.get("name", "Generated Skill")
    nodes = skill_data.get("nodes", [])
    edges = skill_data.get("edges", [])

    if not nodes:
        raise HTTPException(status_code=502, detail="AI returned an empty skill graph")

    return await create_skill(name, nodes, edges)
