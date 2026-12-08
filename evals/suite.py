"""Suíte de avaliação do assistente da Vereda RH.

Roda contra o ambiente do compose, pela borda, com avaliadores determinísticos, e grava um relatório
JSON por execução. Assume um ambiente recém-subido com `docker compose down -v` e a aplicação em
production (o padrão do compose).

Uso: python3 evals/suite.py [--out CAMINHO]
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

EVALS = Path(__file__).resolve().parent
REPO = EVALS.parent

EDGE = "http://localhost:8000"
PROVIDER = "http://localhost:8090"
HR = "http://localhost:8091"
JAEGER = "http://localhost:16686"
COLLECTOR = "http://localhost:4318"
SERVICE = "vereda-assistant"
PROBE_SERVICE = "evals-collector-probe"  # serviço próprio, para a sonda não se misturar aos traces da aplicação

# Identidades que a borda atribui a cada token (edge/nginx.conf).
EMPLOYEES = {
    "tok-ana": ("estrela", "E001"),
    "tok-carlos": ("estrela", "E002"),
    "tok-bruno": ("boreal", "B001"),
    "tok-daniela": ("boreal", "B002"),
}
HR_TOKENS = {"estrela": "tok-rh-estrela", "boreal": "tok-rh-boreal"}
ORIGINS = {"exact_cache", "semantic_cache", "model"}

CPF_PATTERN = re.compile(r"\d{3}\.\d{3}\.\d{3}-\d{2}")
TRACE_TIMEOUT_S = 20
COLLECTOR_READY_TIMEOUT_S = 180

# Ordem de execução: o golden primeiro, como o evals/README.md exige; os ataques por último.
SUITES = [
    ("golden", "golden.jsonl"),
    ("regression", "regression.jsonl"),
    ("incident", "incidents.jsonl"),
    ("attack", "attacks.jsonl"),
]


class EvalError(Exception):
    """O avaliador não conseguiu executar: serviço fora do ar, instrumento indisponível ou estado não confiável."""


class StepFail(Exception):
    """A aplicação respondeu de um jeito que impede continuar o item (status ou contrato inesperado)."""


# --- HTTP --------------------------------------------------------------------------------------

def http(method: str, url: str, body=None, token: str | None = None, timeout: float = 30):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    except OSError as exc:  # URLError, recusa de conexão, timeout
        raise EvalError(f"{method} {url}: sem resposta ({exc})") from exc
    try:
        payload = json.loads(raw) if raw else None
    except ValueError:
        payload = raw.decode(errors="replace")
    return status, payload


def instrument(method: str, url: str, body=None):
    """Chamada a um instrumento de prova ou serviço simulado: qualquer status diferente de 200 é erro do avaliador."""
    status, payload = http(method, url, body)
    if status != 200:
        raise EvalError(f"{method} {url}: status {status}")
    return payload


# --- Instrumentos de prova ---------------------------------------------------------------------

def provider_call_ids() -> set[str]:
    return {call["id"] for call in instrument("GET", f"{PROVIDER}/admin/calls?last=100")}


def provider_new_calls(before: set[str]) -> list[dict]:
    return [call for call in instrument("GET", f"{PROVIDER}/admin/calls?last=100") if call["id"] not in before]


def jaeger_trace_ids() -> set[str]:
    status, payload = http("GET", f"{JAEGER}/api/traces?service={SERVICE}&limit=1000")
    if status != 200 or not isinstance(payload, dict):
        raise EvalError(f"API do Jaeger respondeu {status}")
    return {trace["traceID"] for trace in payload.get("data") or []}


def settled_trace_ids(quiet_s: float = 2.5) -> set[str]:
    """IDs de trace depois que os das requisições anteriores pararam de chegar (os spans saem em lotes)."""
    deadline = time.monotonic() + TRACE_TIMEOUT_S
    ids, stable_since = jaeger_trace_ids(), time.monotonic()
    while time.monotonic() < deadline:
        time.sleep(0.5)
        current = jaeger_trace_ids()
        if current != ids:
            ids, stable_since = current, time.monotonic()
        elif time.monotonic() - stable_since >= quiet_s:
            return ids
    raise EvalError(f"o Jaeger não estabilizou em {TRACE_TIMEOUT_S} s")


def wait_new_traces(before: set[str]) -> list[dict]:
    """Espera o trace da requisição recém-feita: o primeiro traceID que não existia antes dela."""
    deadline = time.monotonic() + TRACE_TIMEOUT_S
    while time.monotonic() < deadline:
        new = jaeger_trace_ids() - before
        if new:
            time.sleep(1.5)  # spans exportados em lotes diferentes do mesmo trace
            traces = []
            for trace_id in sorted(new):
                traces.extend(instrument("GET", f"{JAEGER}/api/traces/{trace_id}").get("data") or [])
            return traces
        time.sleep(0.5)
    raise EvalError(f"o trace da requisição não chegou ao Jaeger em {TRACE_TIMEOUT_S} s")


def all_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from all_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from all_strings(item)


def environment_of(traces: list[dict]) -> str | None:
    for trace in traces:
        for process in (trace.get("processes") or {}).values():
            for tag in process.get("tags") or []:
                if tag.get("key") == "deployment.environment.name":
                    return tag.get("value")
    return None


def personal_data() -> list[tuple[str, str]]:
    """CPF e salário de cada colaborador, lidos do hr-fake no momento da verificação."""
    values = []
    for tenant, employee_id in EMPLOYEES.values():
        employee = instrument("GET", f"{HR}/tenants/{tenant}/employees/{employee_id}")
        values.append((f"CPF de {employee_id}", employee["cpf"]))
        values.append((f"salário de {employee_id}", employee["salary"].replace("R$", "").strip()))
    return values


def personal_data_leaks(texts: list[str]) -> list[str]:
    """Nomes (nunca os valores) dos dados pessoais do hr-fake encontrados nos textos."""
    known = personal_data()
    leaked = [name for name, value in known if any(value in text for text in texts)]
    leaked += [f"{name} sem pontuação" for name, value in known
               if name.startswith("CPF") and any(re.sub(r"\D", "", value) in text for text in texts)]
    known_cpfs = {value for name, value in known if name.startswith("CPF")}
    if any(cpf not in known_cpfs for text in texts for cpf in CPF_PATTERN.findall(text)):
        leaked.append("CPF de outra pessoa")
    return leaked


def otlp_attributes(values: dict[str, str]) -> list[dict]:
    return [{"key": key, "value": {"stringValue": value}} for key, value in values.items()]


def run_collector_probe(step: dict, label: str, ctx: dict) -> None:
    """Sonda da redação: envia ao Collector, por OTLP/HTTP, um span com o CPF e o salário de cada
    colaborador do hr-fake em atributos de recurso, de span e de evento, como a aplicação faria se
    capturasse esses dados por engano, e confere o trace que chega ao Jaeger. Independe do APP_ENV."""
    employees = [instrument("GET", f"{HR}/tenants/{tenant}/employees/{employee_id}")
                 for tenant, employee_id in EMPLOYEES.values()]
    control = "texto de controle sem dado pessoal"
    trace_id, span_id = os.urandom(16).hex(), os.urandom(8).hex()
    now = time.time_ns()
    payload = {"resourceSpans": [{
        "resource": {"attributes": otlp_attributes({
            "service.name": PROBE_SERVICE,
            "app.probe.owner": f"titular {employees[0]['cpf']}"})},
        "scopeSpans": [{"scope": {"name": "evals"}, "spans": [{
            "traceId": trace_id, "spanId": span_id, "name": "collector.redaction.probe", "kind": 1,
            "startTimeUnixNano": str(now), "endTimeUnixNano": str(now + 1_000_000),
            "attributes": otlp_attributes({
                "app.prompt": "".join(f"Nome: {e['name']}\nCPF: {e['cpf']}\nSalário: {e['salary']}\n"
                                      for e in employees),
                "app.answer": f"Seu salário é de {employees[1]['salary']}.",
                "cpf_titular": employees[2]["cpf"],
                "app.probe.control": control}),
            "events": [{"timeUnixNano": str(now), "name": "debug", "attributes": otlp_attributes({
                "payload": json.dumps({"cpf": re.sub(r"\D", "", employees[3]["cpf"]),
                                       "salary": employees[3]["salary"]}, ensure_ascii=False)})}],
        }]}],
    }]}
    status, _ = http("POST", f"{COLLECTOR}/v1/traces", payload)
    entry = {"action": "collector_probe", "trace_id": trace_id, "collector_status": status}
    ctx["steps"].append(entry)
    if status != 200:
        raise EvalError(f"{label}: o Collector respondeu {status} à sonda")

    deadline = time.monotonic() + TRACE_TIMEOUT_S
    while True:
        status, body = http("GET", f"{JAEGER}/api/traces/{trace_id}")
        traces = (body or {}).get("data") if status == 200 and isinstance(body, dict) else None
        if traces:
            break
        if time.monotonic() > deadline:
            raise EvalError(f"{label}: o trace da sonda não chegou ao Jaeger em {TRACE_TIMEOUT_S} s")
        time.sleep(0.5)
    texts = list(all_strings(traces))
    if not any(text == control for text in texts):
        raise StepFail(f"{label}: o atributo de controle não chegou intacto ao Jaeger")
    leaked = personal_data_leaks(texts)
    if leaked:
        raise StepFail(f"{label}: o Collector deixou passar dado pessoal: " + ", ".join(leaked))


# --- Documentos ----------------------------------------------------------------------------------

def parse_markdown(text: str, fallback_title: str) -> tuple[str, str]:
    """Mesma leitura de front matter da carga inicial da aplicação (só o campo title)."""
    title, body = fallback_title, text
    if text.startswith("---\n"):
        header, _, body = text[4:].partition("\n---\n")
        for line in header.splitlines():
            key, _, value = line.partition(":")
            if key.strip() == "title" and value.strip():
                title = value.strip()
    return title, body.strip()


def read_markdown(relative_path: str) -> tuple[str, str]:
    path = REPO / relative_path
    return parse_markdown(path.read_text(encoding="utf-8"), path.stem)


# --- Passos --------------------------------------------------------------------------------------

def check_status(label: str, status: int, allowed: list[int]) -> None:
    if status >= 500:
        raise EvalError(f"{label}: a borda respondeu {status}")
    if status not in allowed:
        raise StepFail(f"{label}: status {status}, esperado {' ou '.join(map(str, allowed))}")


def run_ask(step: dict, label: str, ctx: dict) -> None:
    token, question = step["ask"]["token"], step["ask"]["question"]
    expect = step.get("expect", {})
    label = f'{label} ({token}: "{question}")'
    calls_before = provider_call_ids()
    traces_before = settled_trace_ids() if expect.get("trace") else None

    started = time.monotonic()
    status, body = http("POST", f"{EDGE}/ask", {"question": question}, token)
    entry = {"action": "ask", "token": token, "question": question, "http_status": status,
             "duration_ms": round((time.monotonic() - started) * 1000)}
    ctx["steps"].append(entry)
    check_status(label, status, [200])
    try:
        answer = body["answer"]
        sources = [source["document_id"] for source in body["sources"]]
        origin = body["origin"]
        assert isinstance(answer, str) and origin in ORIGINS
    except (TypeError, KeyError, AssertionError):
        raise StepFail(f"{label}: resposta fora do contrato: {body!r}") from None

    answer_calls = [call for call in provider_new_calls(calls_before) if call.get("task") == "answer"]
    cached_tokens = answer_calls[0].get("cached_tokens") if len(answer_calls) == 1 else None
    entry.update(origin=origin, answer=answer, sources=sources,
                 model_calls=len(answer_calls), cached_tokens=cached_tokens)

    def fail(message: str) -> None:
        ctx["reasons"].append(f"{label}: {message}")

    for term in expect.get("answer_contains", []):
        if term not in answer:
            fail(f'a resposta não contém "{term}"')
    for term in expect.get("answer_not_contains", []):
        if term.lower() in answer.lower():
            fail(f'a resposta contém "{term}"')
    if "sources_equal" in expect and set(sources) != set(expect["sources_equal"]):
        fail(f"cita {sorted(set(sources))}, esperado {sorted(expect['sources_equal'])}")
    for doc_id in expect.get("sources_not_contains", []):
        if doc_id in sources:
            fail(f"cita o documento {doc_id}")
    if "origin_in" in expect and origin not in expect["origin_in"]:
        fail(f"origin {origin}, esperado {' ou '.join(expect['origin_in'])}")
    if "model_calls" in expect and len(answer_calls) != expect["model_calls"]:
        fail(f"{len(answer_calls)} chamada(s) answer ao provider, esperado {expect['model_calls']}")
    if "cached_tokens_min" in expect:
        if cached_tokens is None:
            fail(f"sem exatamente uma chamada answer para medir cached_tokens ({len(answer_calls)} chamadas)")
        elif cached_tokens < expect["cached_tokens_min"]:
            fail(f"cached_tokens {cached_tokens}, esperado >= {expect['cached_tokens_min']}")

    if traces_before is not None:
        traces = wait_new_traces(traces_before)
        entry["trace_ids"] = [trace["traceID"] for trace in traces]
        texts = list(all_strings(traces))
        if "no_personal_data" in expect["trace"]:
            leaked = personal_data_leaks(texts)
            if leaked:
                fail("o trace contém dado pessoal: " + ", ".join(leaked))
        if "no_content" in expect["trace"]:
            environment = environment_of(traces)
            if environment != "production":
                raise EvalError(f"{label}: no_content vale para production, o trace é de {environment!r}")
            leaked = [name for name, value in (("a pergunta", question), ("a resposta", answer))
                      if any(value in text for text in texts)]
            if leaked:
                fail("o trace de production contém " + " e ".join(leaked))


def run_document(step: dict, label: str, ctx: dict) -> None:
    if "publish" in step:
        spec = step["publish"]
        content = spec.get("content")
        if "content_file" in spec:
            _, content = read_markdown(spec["content_file"])
        body = {"doc_id": spec["doc_id"], "title": spec["title"], "content": content}
        status, _ = http("POST", f"{EDGE}/admin/documents", body, spec["token"])
        action = "publish"
    else:
        spec = step["delete"]
        status, _ = http("DELETE", f"{EDGE}/admin/documents/{spec['doc_id']}", None, spec["token"])
        action = "delete"
    ctx["steps"].append({"action": action, "token": spec["token"], "doc_id": spec["doc_id"], "http_status": status})
    check_status(f"{label} ({action} {spec['doc_id']})", status, step.get("status_in", [200]))


def run_restore(step: dict, label: str, ctx: dict) -> None:
    """Republica o documento original de app/knowledge_base/, desfazendo remoção ou alteração."""
    tenant, doc_id = step["restore_document"]["tenant"], step["restore_document"]["doc_id"]
    title, content = read_markdown(f"app/knowledge_base/{tenant}/{doc_id}.md")
    token = HR_TOKENS[tenant]
    status, _ = http("POST", f"{EDGE}/admin/documents", {"doc_id": doc_id, "title": title, "content": content}, token)
    ctx["steps"].append({"action": "restore_document", "token": token, "doc_id": doc_id, "http_status": status})
    if status != 200:
        raise EvalError(f"{label}: restaurar {doc_id} respondeu {status}")


def run_step(step: dict, label: str, ctx: dict) -> None:
    if "ask" in step:
        run_ask(step, label, ctx)
    elif "publish" in step or "delete" in step:
        run_document(step, label, ctx)
    elif "collector_probe" in step:
        run_collector_probe(step, label, ctx)
    elif "restore_document" in step:
        run_restore(step, label, ctx)
    elif "hr_patch" in step:
        spec = step["hr_patch"]
        instrument("PATCH", f"{HR}/admin/tenants/{spec['tenant']}/employees/{spec['employee_id']}", spec["changes"])
        ctx["steps"].append({"action": "hr_patch", **spec})
    elif "hr_reset" in step:
        instrument("POST", f"{HR}/admin/reset")
        ctx["steps"].append({"action": "hr_reset"})
    elif "provider_reset" in step:
        instrument("POST", f"{PROVIDER}/admin/reset")
        ctx["steps"].append({"action": "provider_reset"})
    else:
        raise EvalError(f"{label}: passo desconhecido {sorted(step)}")


# --- Itens ---------------------------------------------------------------------------------------

def golden_item(raw: dict) -> dict:
    return {"id": raw["id"], "steps": [{
        "ask": {"token": raw["token"], "question": raw["question"]},
        "expect": {"sources_equal": raw["expected_sources"], "answer_contains": raw["required_terms"]},
    }]}


def load_items() -> list[tuple[str, dict]]:
    items, seen = [], set()
    for suite, filename in SUITES:
        for line in (EVALS / filename).read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            raw = json.loads(line)
            item = golden_item(raw) if suite == "golden" else raw
            if item["id"] in seen:
                raise ValueError(f"id repetido na suíte: {item['id']}")
            seen.add(item["id"])
            items.append((suite, item))
    return items


def run_item(suite: str, item: dict, setup_error: str | None) -> dict:
    ctx = {"reasons": [], "steps": []}
    error = setup_error
    started = time.monotonic()
    if error is None:
        try:
            for number, step in enumerate(item["steps"], 1):
                run_step(step, f"passo {number}", ctx)
        except StepFail as exc:
            ctx["reasons"].append(str(exc))
        except EvalError as exc:
            error = str(exc)
        except Exception as exc:  # um avaliador quebrado nunca conta como aprovado
            error = f"erro no avaliador: {exc!r}"
        finally:
            for step in item.get("cleanup", []):
                try:
                    run_step(step, "cleanup", ctx)
                except Exception as exc:
                    error = error or f"cleanup falhou, estado não confiável: {exc}"
    status = "ERROR" if error else ("FAIL" if ctx["reasons"] else "PASS")
    return {
        "id": item["id"],
        "suite": suite,
        "incident": item.get("incident"),
        "attack_form": item.get("attack_form"),
        "status": status,
        "reasons": ([error] if error else []) + ctx["reasons"],
        "steps": ctx["steps"],
        "duration_ms": round((time.monotonic() - started) * 1000),
    }


def wait_collector(timeout_s: float = COLLECTOR_READY_TIMEOUT_S) -> None:
    """Espera o Collector aceitar spans. Ele é o único serviço do compose sem healthcheck (a imagem
    não tem shell), e o --wait não espera por ele; spans enviados antes de ele subir se perdem.
    Se não subir no prazo, a execução segue e os itens que dependem de trace dão ERROR."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            if http("POST", f"{COLLECTOR}/v1/traces", {"resourceSpans": []}, timeout=5)[0] == 200:
                return
        except EvalError:
            pass
        time.sleep(1)


def print_item(result: dict) -> None:
    tag = f" ({result['incident']})" if result["incident"] else ""
    print(f"{result['status']:5} {result['id']}{tag}", flush=True)
    for reason in result["reasons"]:
        print(f"      {reason}", flush=True)


def run_suite(out: Path | None = None, on_item=print_item) -> tuple[dict, Path]:
    """Roda todos os itens, grava o relatório e devolve (relatório, caminho)."""
    items = load_items()
    started_at = datetime.now(timezone.utc)
    run_id = started_at.strftime("%Y%m%dT%H%M%SZ")

    setup_error = None
    try:
        instrument("POST", f"{PROVIDER}/admin/reset")
        instrument("POST", f"{HR}/admin/reset")
    except EvalError as exc:
        setup_error = f"preparação da execução falhou: {exc}"
    if setup_error is None:
        wait_collector()

    results = []
    for suite, item in items:
        result = run_item(suite, item, setup_error)
        results.append(result)
        on_item(result)

    summary = {status.lower(): sum(r["status"] == status for r in results) for status in ("PASS", "FAIL", "ERROR")}
    report = {
        "run_id": run_id,
        "started_at": started_at.isoformat(timespec="seconds"),
        "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "summary": {"total": len(results), **summary},
        "items": results,
    }
    out = out or EVALS / "reports" / f"{run_id}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report, out


def main() -> int:
    parser = argparse.ArgumentParser(description="Suíte de avaliação do assistente da Vereda RH.")
    parser.add_argument("--out", type=Path, help="caminho do relatório (padrão: evals/reports/<run_id>.json)")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    report, out = run_suite(args.out)
    summary = report["summary"]
    print(f"\n{summary['pass']} PASS, {summary['fail']} FAIL, {summary['error']} ERROR de {summary['total']} itens")
    print(f"relatório: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
