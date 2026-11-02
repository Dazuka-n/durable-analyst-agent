"""Chat model factory. ``base_url`` lets the llm-gateway project sit in front of Anthropic."""

from langchain_anthropic import ChatAnthropic

from durable_analyst.core.config import Settings

MAX_TOKENS = 4_096


def build_chat_model(settings: Settings, model: str) -> ChatAnthropic:
    """Build a ``ChatAnthropic`` for ``model`` using the configured key and optional base URL."""
    return ChatAnthropic(
        model_name=model,
        api_key=settings.anthropic_api_key,
        base_url=settings.anthropic_base_url,
        max_tokens_to_sample=MAX_TOKENS,
        temperature=0,
        timeout=None,
        stop=None,
    )
