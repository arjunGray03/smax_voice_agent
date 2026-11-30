"""
LLM service — supports OpenAI (GPT) and Anthropic (Claude).
Conversation history is maintained per call session.

When an agent has skills attached, they are passed as LLM tools (function calling).
If the LLM triggers a tool call, the skill flow is executed and the result is fed back
before streaming the final spoken reply.
"""
import json
import logging
import re
from typing import AsyncGenerator

from anthropic import AsyncAnthropic
from openai import AsyncOpenAI

from app.config import settings
from app.core.skill_executor import execute_skill, skill_to_claude_tool, skill_to_openai_tool

logger = logging.getLogger(__name__)

# Split on sentence-ending punctuation (English + Hindi।)
_SENTENCE_RE = re.compile(r'(?<=[.!?।])\s+')

# Patterns to strip before sending text to TTS
_MD_HEADING   = re.compile(r'^#{1,6}\s+', re.MULTILINE)   # ### Heading
_MD_BOLD_IT   = re.compile(r'\*{1,3}(.*?)\*{1,3}')        # **bold** / *italic*
_MD_CODE      = re.compile(r'`{1,3}.*?`{1,3}', re.DOTALL) # `code` / ```block```
_MD_LINK      = re.compile(r'\[([^\]]+)\]\([^)]+\)')       # [text](url) → text
_MD_BULLET    = re.compile(r'^\s*[-*•]\s+', re.MULTILINE)  # - item
_MD_NUMBERED  = re.compile(r'^\s*\d+\.\s+', re.MULTILINE)  # 1. item
_MD_HR        = re.compile(r'^[-_*]{3,}\s*$', re.MULTILINE)# ---


def _clean_for_tts(text: str) -> str:
    """Strip markdown / formatting characters that would be read aloud by TTS."""
    text = _MD_HEADING.sub('', text)
    text = _MD_CODE.sub('', text)
    text = _MD_LINK.sub(r'\1', text)
    text = _MD_BOLD_IT.sub(r'\1', text)
    text = _MD_BULLET.sub('', text)
    text = _MD_NUMBERED.sub('', text)
    text = _MD_HR.sub('', text)
    # Collapse multiple newlines / whitespace into a single space
    text = re.sub(r'[\r\n]+', ' ', text)
    text = re.sub(r'\s{2,}', ' ', text)
    return text.strip()



async def stream_llm_sentences(
    user_message: str,
    conversation_history: list[dict],
    system_prompt: str | None = None,
    skills: list[dict] | None = None,
) -> AsyncGenerator[str, None]:
    """
    Stream LLM reply sentence by sentence.
    Yields each sentence as soon as it's complete.
    Appends full reply to conversation_history when done.
    """
    conversation_history.append({"role": "user", "content": user_message})
    effective_prompt = system_prompt if system_prompt is not None else settings.SYSTEM_PROMPT
    logger.info(
        "[LLM] Streaming | provider: %s | history_turns: %d | prompt: %r",
        settings.LLM_PROVIDER,
        len(conversation_history),
        effective_prompt[:80],
    )

    full_reply = ""
    buffer = ""

    # ── Tool-calling path (skills present) ────────────────────────────────────
    # Use a non-streaming round-trip so we can detect and handle tool calls,
    # then stream the final spoken reply normally.
    if skills:
        try:
            text = await _run_with_tools(conversation_history, effective_prompt, skills)
            if text:
                conversation_history.append({"role": "assistant", "content": text.strip()})
                for sentence in _SENTENCE_RE.split(text):
                    sentence = _clean_for_tts(sentence)
                    if sentence:
                        yield sentence
        except GeneratorExit:
            if conversation_history and conversation_history[-1]["role"] == "user":
                conversation_history.pop()
            raise
        return

    # ── Fast streaming path (no skills) ───────────────────────────────────────
    if settings.LLM_PROVIDER == "claude":
        token_gen = _claude_stream(conversation_history, effective_prompt)
    else:
        token_gen = _openai_stream(conversation_history, effective_prompt)

    try:
        async for token in token_gen:
            buffer += token
            # Yield completed sentences as they appear
            parts = _SENTENCE_RE.split(buffer)
            for sentence in parts[:-1]:
                sentence = _clean_for_tts(sentence)
                if sentence:
                    logger.info("[LLM] Sentence ready: %r", sentence[:80])
                    full_reply += sentence + " "
                    yield sentence
            buffer = parts[-1]

        # Yield any remaining text that didn't end with punctuation
        if buffer.strip():
            cleaned = _clean_for_tts(buffer)
            if cleaned:
                logger.info("[LLM] Final chunk: %r", cleaned[:80])
                full_reply += cleaned
                yield cleaned

        conversation_history.append({"role": "assistant", "content": full_reply.strip()})
    except GeneratorExit:
        # Task was cancelled (barge-in) — save whatever reply was generated,
        # or remove the orphaned user message to keep history valid for Claude.
        if full_reply.strip():
            conversation_history.append({"role": "assistant", "content": full_reply.strip()})
        elif conversation_history and conversation_history[-1]["role"] == "user":
            conversation_history.pop()
        raise


async def _openai_stream(history: list[dict], system_prompt: str) -> AsyncGenerator[str, None]:
    client = AsyncOpenAI(api_key=settings.OPENAI_API_KEY)
    messages = [{"role": "system", "content": system_prompt}] + history
    logger.info("[LLM] === FULL REQUEST TO OPENAI ===")
    for i, msg in enumerate(messages):
        logger.info("[LLM] messages[%d] role=%s | content=%r", i, msg["role"], msg["content"][:120])
    try:
        stream = await client.chat.completions.create(
            model=settings.OPENAI_MODEL,
            messages=messages,
            max_completion_tokens=300,
            stream=True,
        )
        async for chunk in stream:
            token = chunk.choices[0].delta.content or ""
            if token:
                yield token
    except Exception as exc:
        logger.error("[LLM] OpenAI stream error: %s", exc)
        raise


async def _claude_stream(history: list[dict], system_prompt: str) -> AsyncGenerator[str, None]:
    client = AsyncAnthropic(api_key=settings.ANTHROPIC_API_KEY)
    logger.info("[LLM] === FULL REQUEST TO CLAUDE ===")
    logger.info("[LLM] system=%r", system_prompt[:120])
    for i, msg in enumerate(history):
        logger.info("[LLM] messages[%d] role=%s | content=%r", i, msg["role"], str(msg["content"])[:120])
    try:
        async with client.messages.stream(
            model=settings.ANTHROPIC_MODEL,
            max_tokens=300,
            system=system_prompt,
            messages=history,
        ) as stream:
            async for token in stream.text_stream:
                if token:
                    yield token
    except Exception as exc:
        logger.error("[LLM] Claude stream error: %s", exc)
        raise


async def _run_with_tools(history: list[dict], system_prompt: str, skills: list[dict]) -> str:
    """
    Non-streaming LLM call with tool definitions.
    If a tool call is made, executes the matching skill and does a follow-up call.
    Returns the final plain-text reply.
    """
    skills_map = {}
    for s in skills:
        trigger = next((n for n in s.get("nodes", []) if n["type"] == "trigger"), None)
        if trigger:
            name = trigger.get("data", {}).get("toolName")
            if name:
                skills_map[name] = s

    if settings.LLM_PROVIDER == "claude":
        return await _claude_with_tools(history, system_prompt, skills, skills_map)
    return await _openai_with_tools(history, system_prompt, skills, skills_map)


async def _openai_with_tools(
    history: list[dict], system_prompt: str,
    skills: list[dict], skills_map: dict[str, dict],
) -> str:
    client = AsyncOpenAI(api_key=settings.OPENAI_API_KEY)
    tools = [t for t in (skill_to_openai_tool(s) for s in skills) if t]
    messages = [{"role": "system", "content": system_prompt}] + history

    response = await client.chat.completions.create(
        model=settings.OPENAI_MODEL,
        messages=messages,
        tools=tools,
        tool_choice="auto",
        max_completion_tokens=300,
    )
    msg = response.choices[0].message

    if not msg.tool_calls:
        return msg.content or ""

    # Execute each tool call
    tool_results = []
    for tc in msg.tool_calls:
        tool_args = json.loads(tc.function.arguments)
        skill = skills_map.get(tc.function.name)
        if skill:
            logger.info("[LLM] Tool call: %s(%s)", tc.function.name, tool_args)
            result = await execute_skill(skill, tool_args)
        else:
            result = f"Unknown tool: {tc.function.name}"
        logger.info("[LLM] Tool result: %r", result[:120])
        tool_results.append({"tool_call_id": tc.id, "role": "tool", "content": result})

    # Add assistant tool-call message + tool results to messages
    messages.append(msg.model_dump(exclude_unset=True))
    messages.extend(tool_results)

    # Follow-up call to get the spoken reply
    follow_up = await client.chat.completions.create(
        model=settings.OPENAI_MODEL,
        messages=messages,
        max_completion_tokens=300,
    )
    return follow_up.choices[0].message.content or ""


async def _claude_with_tools(
    history: list[dict], system_prompt: str,
    skills: list[dict], skills_map: dict[str, dict],
) -> str:
    client = AsyncAnthropic(api_key=settings.ANTHROPIC_API_KEY)
    tools = [t for t in (skill_to_claude_tool(s) for s in skills) if t]

    response = await client.messages.create(
        model=settings.ANTHROPIC_MODEL,
        max_tokens=300,
        system=system_prompt,
        messages=history,
        tools=tools,
        tool_choice={"type": "auto"},
    )

    if response.stop_reason != "tool_use":
        return next((b.text for b in response.content if hasattr(b, "text")), "")

    # Execute tool calls
    tool_results = []
    for block in response.content:
        if block.type != "tool_use":
            continue
        skill = skills_map.get(block.name)
        if skill:
            logger.info("[LLM] Tool call: %s(%s)", block.name, block.input)
            result = await execute_skill(skill, block.input)
        else:
            result = f"Unknown tool: {block.name}"
        logger.info("[LLM] Tool result: %r", result[:120])
        tool_results.append({"type": "tool_result", "tool_use_id": block.id, "content": result})

    # Build updated message list for Claude
    updated_history = history + [
        {"role": "assistant", "content": response.content},
        {"role": "user", "content": tool_results},
    ]

    follow_up = await client.messages.create(
        model=settings.ANTHROPIC_MODEL,
        max_tokens=300,
        system=system_prompt,
        messages=updated_history,
    )
    return next((b.text for b in follow_up.content if hasattr(b, "text")), "")


