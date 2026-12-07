"""Traces da aplicação, exportados por OTLP/HTTP para o OpenTelemetry Collector.

A política de captura de conteúdo fica aqui, num ponto só: pergunta, mensagens
enviadas ao modelo e resposta só entram no trace quando config.CAPTURE_CONTENT
é verdadeiro, o que acontece apenas em APP_ENV=development. Atributos de
conteúdo são gravados exclusivamente por set_content().
"""

import json

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from . import config


def setup() -> None:
    resource = Resource.create({"service.name": config.OTEL_SERVICE_NAME,
                                "deployment.environment.name": config.APP_ENV})
    provider = TracerProvider(resource=resource)
    exporter = OTLPSpanExporter(endpoint=f"{config.OTEL_EXPORTER_OTLP_ENDPOINT}/v1/traces")
    provider.add_span_processor(BatchSpanProcessor(exporter, schedule_delay_millis=1000))
    trace.set_tracer_provider(provider)


tracer = trace.get_tracer("assistant")


def set_content(span: trace.Span, attributes: dict[str, object]) -> None:
    """Grava atributos de conteúdo no span somente se o ambiente permite."""
    if not config.CAPTURE_CONTENT:
        return
    for key, value in attributes.items():
        span.set_attribute(key, value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))


def chat_input_messages(messages: list[dict]) -> list[dict]:
    """Mensagens no formato de gen_ai.input.messages das GenAI semantic conventions."""
    return [{"role": m["role"], "parts": [{"type": "text", "content": m["content"]}]} for m in messages]


def chat_output_messages(text: str, finish_reason: str | None) -> list[dict]:
    return [{"role": "assistant", "parts": [{"type": "text", "content": text}], "finish_reason": finish_reason}]
