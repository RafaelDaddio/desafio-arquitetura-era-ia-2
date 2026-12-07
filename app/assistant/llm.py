import httpx
from opentelemetry.trace import SpanKind

from . import config, telemetry

_client = httpx.Client(
    base_url=config.PROVIDER_BASE_URL,
    headers={"Authorization": f"Bearer {config.PROVIDER_API_KEY}"},
    timeout=20.0,
)

# Atributos comuns das GenAI semantic conventions. O provider simulado expõe a API da OpenAI.
_PROVIDER_ATTRIBUTES = {
    "gen_ai.provider.name": "openai",
    "server.address": _client.base_url.host,
    "server.port": _client.base_url.port or 443,
}


def chat(messages: list[dict]) -> tuple[str, dict]:
    """Devolve o texto gerado e o objeto usage do provider."""
    with telemetry.tracer.start_as_current_span(f"chat {config.CHAT_MODEL}", kind=SpanKind.CLIENT) as span:
        span.set_attributes({**_PROVIDER_ATTRIBUTES,
                             "gen_ai.operation.name": "chat",
                             "gen_ai.request.model": config.CHAT_MODEL})
        telemetry.set_content(span, {"gen_ai.input.messages": telemetry.chat_input_messages(messages)})

        response = _client.post("/chat/completions", json={"model": config.CHAT_MODEL, "messages": messages})
        response.raise_for_status()
        body = response.json()
        choice = body["choices"][0]
        text = choice["message"]["content"]
        usage = body.get("usage", {})

        span.set_attributes({
            "gen_ai.response.id": body.get("id", ""),
            "gen_ai.response.model": body.get("model", ""),
            "gen_ai.response.finish_reasons": [choice.get("finish_reason") or ""],
            "gen_ai.usage.input_tokens": usage.get("prompt_tokens", 0),
            "gen_ai.usage.output_tokens": usage.get("completion_tokens", 0),
            "gen_ai.usage.cache_read.input_tokens": (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0),
        })
        telemetry.set_content(span, {
            "gen_ai.output.messages": telemetry.chat_output_messages(text, choice.get("finish_reason")),
        })
        return text, usage


def embed(texts: list[str]) -> list[list[float]]:
    with telemetry.tracer.start_as_current_span(f"embeddings {config.EMBEDDING_MODEL}", kind=SpanKind.CLIENT) as span:
        span.set_attributes({**_PROVIDER_ATTRIBUTES,
                             "gen_ai.operation.name": "embeddings",
                             "gen_ai.request.model": config.EMBEDDING_MODEL})
        response = _client.post("/embeddings", json={"model": config.EMBEDDING_MODEL, "input": texts})
        response.raise_for_status()
        body = response.json()
        span.set_attributes({
            "gen_ai.response.model": body.get("model", ""),
            "gen_ai.usage.input_tokens": body.get("usage", {}).get("prompt_tokens", 0),
        })
        data = sorted(body["data"], key=lambda item: item["index"])
        return [item["embedding"] for item in data]
