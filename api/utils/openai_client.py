"""Single shared OpenAI client. Centralised so we only build one
authenticated client per process and can swap in mocks during tests."""

from functools import lru_cache

from django.conf import settings
from openai import OpenAI


@lru_cache(maxsize=1)
def get_openai_client() -> OpenAI:
    """Return a process-wide OpenAI client constructed from settings."""
    return OpenAI(api_key=settings.OPENAI_API_KEY)
