"""
Shared RAG (Retrieval-Augmented Generation) tooling.

Exposes two wrappers over the same core Pinecone lookup:
  - query_knowledge_base        — pipecat FunctionCallParams handler
  - lk_query_knowledge_base     — livekit function_tool
"""
import logging

from openai import AsyncOpenAI
from pinecone import Pinecone

from app.config import settings

logger = logging.getLogger(__name__)

_pc    = Pinecone(api_key=settings.PINECONE_API_KEY)
_index = _pc.Index(settings.PINECONE_INDEX_NAME)
_oai   = AsyncOpenAI(api_key=settings.OPENAI_API_KEY)

_RAG_DESCRIPTION = (
    "Query the knowledge base for information about employees, office "
    "policies, rules, or any other topic stored in the knowledge base."
)


async def _rag_query(question: str) -> str:
    
    """Embed question → query Pinecone → return context string."""
    question = question.strip()
    if not question:
        return "No question was provided to search the knowledge base."

    try:
        resp = await _oai.embeddings.create(
            model="text-embedding-3-small",
            input=question,
        )
        vector = resp.data[0].embedding
    except Exception as exc:
        logger.error("[RAG] Embedding failed: %s", exc)
        return "Sorry, I couldn't search the knowledge base right now."

    try:
        results = _index.query(
            vector=vector,
            top_k=settings.RAG_TOP_K,
            include_metadata=True,
        )
    except Exception as exc:
        logger.error("[RAG] Pinecone query failed: %s", exc)
        return "Sorry, I couldn't retrieve information right now."

    snippets = []
    for match in results.matches:
        if match.score < settings.RAG_SCORE_THRESHOLD:
            continue
        text   = match.metadata.get("text", "").strip()
        source = match.metadata.get("source", "")
        if text:
            snippets.append(f"[{source}]\n{text}")

    if not snippets:
        logger.debug("[RAG] No relevant matches above threshold")
        return "No relevant information was found in the knowledge base for that question."

    context = "\n\n".join(snippets)[: settings.RAG_MAX_CONTEXT_CHARS]
    logger.info("[RAG] Returning %d chunk(s) to LLM", len(snippets))
    return context


# ── Pipecat version ──────────────────────────────────────────────────────────

from pipecat.services.llm_service import FunctionCallParams  # noqa: E402


async def query_knowledge_base(params: FunctionCallParams, question: str) -> None:
    """Query the knowledge base for information about employees, office
    policies, rules, or any other topic stored in the knowledge base.

    Args:
        question: The specific question to search the knowledge base for.
    """
    result = await _rag_query(question)
    await params.result_callback(result)
