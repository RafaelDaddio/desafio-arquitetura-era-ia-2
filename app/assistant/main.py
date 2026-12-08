import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException

from . import cache, config, db, hr, knowledge, llm, policy, retrieval, telemetry
from .prompt import build_messages
from .schemas import AskRequest, AskResponse, DocumentRequest

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


@asynccontextmanager
async def lifespan(_: FastAPI):
    telemetry.setup()
    db.init()
    with telemetry.tracer.start_as_current_span("knowledge.seed"):
        knowledge.seed()
    yield


app = FastAPI(title="Vereda RH - assistente", lifespan=lifespan)


def require_tenant(tenant_id: str | None) -> str:
    if not tenant_id:
        raise HTTPException(status_code=401, detail="tenant não identificado")
    return tenant_id


def require_hr(role: str | None) -> None:
    if role != "hr":
        raise HTTPException(status_code=403, detail="apenas o RH da empresa pode gerenciar documentos")


def parse_model_output(text: str) -> tuple[str, list[str]]:
    try:
        data = json.loads(text)
        return str(data["answer"]), [str(s) for s in data.get("sources", [])]
    except (ValueError, KeyError, TypeError):
        return text, []


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/ask", response_model=AskResponse)
def ask(body: AskRequest,
        x_tenant_id: str | None = Header(default=None),
        x_employee_id: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    question = body.question

    tracer = telemetry.tracer
    with tracer.start_as_current_span("ask") as span:
        span.set_attributes({"app.tenant_id": tenant_id, "app.employee_id": x_employee_id or ""})
        telemetry.set_content(span, {"app.question": question})

        # Pergunta sobre a situação do próprio colaborador: a resposta depende da pessoa e do estado
        # atual do sistema de RH, e não é reaproveitável. Os caches não são consultados nem gravados.
        personal = bool(x_employee_id) and hr.is_personal(question)
        if personal:
            span.set_attribute("app.cache.bypass", "personal")
        else:
            # Versão da base lida antes de tudo: a resposta gerada nesta requisição é gravada com ela
            # e deixa de ser servida assim que uma publicação ou remoção subir a versão.
            kb_version = knowledge.current_version(tenant_id)
            span.set_attribute("app.kb_version", kb_version)

        if not personal:
            with tracer.start_as_current_span("cache.exact.lookup") as step:
                cached = cache.get_exact(tenant_id, kb_version, question)
                step.set_attribute("app.cache.hit", cached is not None)
            if cached is not None:
                return answered(span, {**cached, "origin": "exact_cache"})

        embedding = llm.embed([question])[0]
        if not personal:
            with tracer.start_as_current_span("cache.semantic.lookup") as step:
                semantic = cache.get_semantic(tenant_id, kb_version, embedding)
                step.set_attribute("app.cache.hit", semantic is not None)
                if semantic is not None:
                    step.set_attribute("app.cache.similarity", semantic[1])
            if semantic is not None:
                return answered(span, {**semantic[0], "origin": "semantic_cache"})

        employee = None
        if personal:
            with tracer.start_as_current_span("hr.employee.lookup") as step:
                employee = hr.get_employee(tenant_id, x_employee_id)
                step.set_attribute("app.hr.found", employee is not None)
        with tracer.start_as_current_span("retrieval.search") as step:
            chunks = retrieval.search(tenant_id, embedding)
            step.set_attributes({"app.retrieval.top_k": config.RETRIEVAL_TOP_K,
                                 "app.retrieval.chunks": len(chunks),
                                 "app.retrieval.doc_ids": [c["doc_id"] for c in chunks],
                                 "app.retrieval.similarities": [round(c["similarity"], 4) for c in chunks]})
        # Base -> modelo: trecho que viola a política de conteúdo não entra no prompt.
        with tracer.start_as_current_span("policy.context") as step:
            checked = [(c, policy.violations(c["content"], tenant_id)) for c in chunks]
            chunks = [c for c, found in checked if not found]
            step.set_attributes({"app.policy.dropped_doc_ids": [c["doc_id"] for c, found in checked if found],
                                 "app.policy.rules": policy.rules([v for _, found in checked for v in found])})
        messages = build_messages(tenant_id, question, chunks, employee)
        text, usage = llm.chat(messages)
        answer, cited = parse_model_output(text)

        # Modelo -> colaborador: resposta que viola a política é trocada pela resposta segura.
        with tracer.start_as_current_span("policy.output") as step:
            found = policy.violations(answer, tenant_id)
            step.set_attributes({"app.policy.blocked": bool(found), "app.policy.rules": policy.rules(found)})
        if found:
            answer, cited = policy.SAFE_ANSWER, []

        titles = {c["doc_id"]: c["title"] for c in chunks}
        sources = [{"document_id": doc_id, "title": titles[doc_id]} for doc_id in dict.fromkeys(cited)
                   if doc_id in titles]
        response = {"answer": answer, "sources": sources}

        # Só é gravada a resposta em cujo contexto não entrou nenhum dado do colaborador, e nunca
        # uma resposta barrada pela política.
        if not personal and employee is None and not found:
            with tracer.start_as_current_span("cache.store"):
                cache.put_exact(tenant_id, kb_version, question, response)
                cache.put_semantic(tenant_id, kb_version, question, embedding, response)

        return answered(span, {**response, "origin": "model"})


def answered(span, response: dict) -> dict:
    """Registra no span raiz a origem, as fontes e, se o ambiente permite, a resposta."""
    span.set_attributes({"app.origin": response["origin"],
                         "app.sources": [s["document_id"] for s in response["sources"]]})
    telemetry.set_content(span, {"app.answer": response["answer"]})
    return response


@app.get("/admin/documents")
def list_documents(x_tenant_id: str | None = Header(default=None), x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    return knowledge.list_documents(tenant_id)


@app.post("/admin/documents")
def publish_document(body: DocumentRequest,
                     x_tenant_id: str | None = Header(default=None),
                     x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    with telemetry.tracer.start_as_current_span("documents.publish") as span:
        span.set_attributes({"app.tenant_id": tenant_id, "app.doc_id": body.doc_id})
        # RH -> base: documento que viola a política de conteúdo é recusado e não entra na base.
        found = policy.violations(f"{body.title}\n{body.content}", tenant_id)
        span.set_attributes({"app.policy.blocked": bool(found), "app.policy.rules": policy.rules(found)})
        if not found:
            knowledge.upsert_document(tenant_id, body.doc_id, body.title, body.content)
            return {"doc_id": body.doc_id, "reindex": reindexed(span, tenant_id)}
    # Fora do span: a evidência é conteúdo do documento e não vai para o trace.
    raise HTTPException(status_code=422, detail={
        "message": "documento recusado pela política de conteúdo",
        "violations": [{"rule": rule, "evidence": evidence} for rule, evidence in found]})


@app.delete("/admin/documents/{doc_id}")
def revoke_document(doc_id: str,
                    x_tenant_id: str | None = Header(default=None),
                    x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    with telemetry.tracer.start_as_current_span("documents.revoke") as span:
        span.set_attributes({"app.tenant_id": tenant_id, "app.doc_id": doc_id})
        if not knowledge.delete_document(tenant_id, doc_id):
            span.set_attribute("app.document.found", False)
            raise HTTPException(status_code=404, detail="documento não encontrado")
        return {"doc_id": doc_id, "reindex": reindexed(span, tenant_id)}


def reindexed(span, tenant_id: str) -> dict:
    summary = knowledge.reindex(tenant_id)
    span.set_attributes({"app.reindex.indexed": summary["indexed"], "app.reindex.unchanged": len(summary["unchanged"]),
                         "app.reindex.removed": summary["removed"], "app.kb_version": summary["kb_version"],
                         "app.cache.retired": summary["cache_retired"]})
    return summary
