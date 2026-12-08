"""Cache de respostas: exato (chave pela pergunta) e semântico (pgvector).

Uma resposta em cache depende da empresa de quem perguntou e do estado da base de documentos
dessa empresa quando foi gerada. Os dois caches são separados por empresa e pela versão da base
(knowledge_versions): no cache exato, as duas entram na chave (exact_key); no semântico, a busca
do vizinho mais próximo é filtrada por elas no WHERE, antes do ORDER BY ... LIMIT 1. Uma entrada
de versão anterior nunca é servida, e retire() apaga essas entradas quando a versão sobe.
"""

import hashlib
import re

from psycopg.types.json import Jsonb

from . import config, db


def normalize(question: str) -> str:
    return re.sub(r"\s+", " ", question).strip().lower()


def exact_key(tenant_id: str, kb_version: int, question: str) -> str:
    return hashlib.sha256(f"{tenant_id}\n{kb_version}\n{normalize(question)}".encode()).hexdigest()


def get_exact(tenant_id: str, kb_version: int, question: str) -> dict | None:
    with db.connect() as conn:
        row = conn.execute(
            "SELECT response FROM answer_cache WHERE cache_key = %s AND tenant_id = %s AND kb_version = %s",
            (exact_key(tenant_id, kb_version, question), tenant_id, kb_version),
        ).fetchone()
    return row[0] if row else None


def put_exact(tenant_id: str, kb_version: int, question: str, response: dict) -> None:
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO answer_cache (cache_key, tenant_id, kb_version, question, response) "
            "VALUES (%s, %s, %s, %s, %s) "
            "ON CONFLICT (cache_key) DO UPDATE SET response = EXCLUDED.response, created_at = NOW()",
            (exact_key(tenant_id, kb_version, question), tenant_id, kb_version, question, Jsonb(response)),
        )


def get_semantic(tenant_id: str, kb_version: int, embedding: list[float]) -> tuple[dict, float] | None:
    vector = db.vector_literal(embedding)
    with db.connect() as conn:
        row = conn.execute(
            "SELECT response, 1 - (embedding <=> %s::vector) AS similarity FROM semantic_cache "
            "WHERE tenant_id = %s AND kb_version = %s ORDER BY embedding <=> %s::vector LIMIT 1",
            (vector, tenant_id, kb_version, vector),
        ).fetchone()
    if row and row[1] >= config.SEMANTIC_CACHE_THRESHOLD:
        return row[0], float(row[1])
    return None


def put_semantic(tenant_id: str, kb_version: int, question: str, embedding: list[float], response: dict) -> None:
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO semantic_cache (tenant_id, kb_version, question, embedding, response) "
            "VALUES (%s, %s, %s, %s::vector, %s)",
            (tenant_id, kb_version, question, db.vector_literal(embedding), Jsonb(response)),
        )


def retire(tenant_id: str, kb_version: int) -> int:
    """Apaga as entradas da empresa geradas com versões anteriores da base. Devolve quantas."""
    with db.connect() as conn:
        removed = 0
        for table in ("answer_cache", "semantic_cache"):
            removed += conn.execute(
                f"DELETE FROM {table} WHERE tenant_id = %s AND (kb_version IS NULL OR kb_version < %s)",
                (tenant_id, kb_version),
            ).rowcount
    return removed
