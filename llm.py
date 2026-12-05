"""LLM provider wrapper (owner: Naman).

LLM_PROVIDER=anthropic|asi1; model ids from LLM_MODEL / LLM_MODEL_FAST. Every call returns JSON validated by
pydantic; invalid JSON gets one repair retry, then ColdProofError(code="LLM_BAD_JSON").
"""
