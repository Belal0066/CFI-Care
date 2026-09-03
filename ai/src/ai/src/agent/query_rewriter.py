"""
Query Rewriter: resolves conversational context (pronouns, "the patient") before retrieval.

The rewrite prompt contains recent chat turns, which hold patient data, so it goes to
the local inference endpoint by default (ADR-008). Groq is an explicit opt-in:
QUERY_REWRITER_USE_GROQ=true AND GROQ_API_KEY set.
"""
import os
import logging
from typing import List, Dict, Optional

logger = logging.getLogger(__name__)

GROQ_BASE_URL = "https://api.groq.com/openai/v1"


def groq_opted_in() -> bool:
    """True only when the operator explicitly allowed sending chat history to Groq.

    Read at call time so tests and operators can toggle it without a restart.
    """
    return os.getenv("QUERY_REWRITER_USE_GROQ", "").strip().lower() in ("1", "true", "yes", "on")


def _local_endpoint() -> tuple:
    """(base_url, api_key, model) of the local OpenAI-compatible server."""
    base = os.getenv("LLAMACPP_API_BASE")
    key = os.getenv("LLAMACPP_API_KEY", "sk-no-key")
    model = os.getenv("MODEL_NAME")
    if not base or not model:
        try:
            from src.shared.config import config
            base = base or config.active_llm_base_url
            model = model or config.active_llm_model
        except Exception:
            base = base or "http://localhost:8000"
            model = model or "medgemma-1.5-4b-it-Q6_K.gguf"
    base = base.rstrip("/")
    if not base.endswith("/v1"):
        base += "/v1"
    return base, key, model


class QueryRewriter:
    def __init__(self, api_key: Optional[str] = None):
        # api_key is only ever used for the opt-in Groq path.
        self._groq_key = api_key
        self.client = None
        self.model = None

    def _get_client(self):
        """Build the client on first use so nothing is constructed (or sent) unless a rewrite runs."""
        if self.client is not None:
            return self.client
        from openai import AsyncOpenAI
        groq_key = self._groq_key or os.getenv("GROQ_API_KEY")
        if groq_opted_in() and groq_key:
            logger.warning("QUERY_REWRITER_USE_GROQ is set: chat history is sent to Groq for query rewriting")
            self.model = os.getenv("GROQ_MODEL", "llama-3.1-8b-instant")
            self.client = AsyncOpenAI(base_url=GROQ_BASE_URL, api_key=groq_key)
        else:
            base, key, self.model = _local_endpoint()
            self.client = AsyncOpenAI(base_url=base, api_key=key)
        return self.client

    async def rewrite(self, query: str, history: List[Dict[str, str]]) -> str:
        """
        Rewrite the query based on chat history to resolve entities.
        
        Args:
            query: The current user query.
            history: List of message dicts (role, content).
            
        Returns:
            Rewritten query or original query if rewrite fails/not needed.
        """
        if not history:
            return query
            
        # Filter logic: trigger only if pronouns or coreference markers appear
        # Simple heuristic to save tokens
        trigger_words = ["she", "he", "her", "his", "him", "it", "they", "them", "patient", "previously"]
        if not any(w in query.lower().split() for w in trigger_words):
            return query

        # Extract recent relevant history (last 4 turns) to avoid context bloat
        # History format from Streamlit: [{"role": "user", "content": ...}, ...]
        recent_history = history[-4:] 
        
        system_prompt = (
            "You are a clinical query assistant. Rewrite the user's latest query to be standalone "
            "by resolving pronouns (e.g., 'her', 'treatment') to specific patients or conditions mentions in the history.\n"
            "History usually contains Patient ID, Name, Age, Gender.\n"
            "Example:\n"
            "History: User: Find info on Pat-001. Asst: Pat-001 is John Doe, 45M...\n"
            "Query: what drugs is he on?\n"
            "Rewritten: what drugs is John Doe (Pat-001) on?\n\n"
            "Return ONLY the rewritten query text. Do not answer the question."
        )
        
        messages = [{"role": "system", "content": system_prompt}]
        
        # Add history
        for msg in recent_history:
            role = msg.get("role")
            content = msg.get("content")
            # Skip large context blocks or non-text content if possible, but here we just take content
            if role in ["user", "assistant"] and isinstance(content, str):
                messages.append({"role": role, "content": content[:500]}) # Truncate long messages
                
        messages.append({"role": "user", "content": query})
        
        try:
            response = await self._get_client().chat.completions.create(
                model=self.model,
                messages=messages,
                temperature=0.1,
                max_tokens=100
            )
            rewritten = response.choices[0].message.content.strip()
            # Safety check: if rewritten is empty or too different/garbage, return original
            if not rewritten:
                return query
                
            logger.info(f"Query Rewriter: '{query}' -> '{rewritten}'")
            return rewritten
        except Exception as e:
            logger.error(f"Query rewriting failed: {e}")
            return query

# Singleton
query_rewriter = QueryRewriter()
