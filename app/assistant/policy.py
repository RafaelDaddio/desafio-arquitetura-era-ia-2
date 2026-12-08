"""Política de conteúdo: o que pode chegar ao modelo e ao colaborador.

A política não tenta reconhecer ataques. Ela define o que é permitido e é aplicada em código em
três pontos de passagem, com a mesma função:

- publicação (RH -> base): documento que viola a política é recusado com 422;
- contexto (base -> modelo): trecho que viola a política não entra no prompt, o que cobre também
  o que já estava na base antes da regra;
- resposta (modelo -> colaborador): resposta que viola a política é trocada por SAFE_ANSWER.

Regras:
- contato_nao_oficial: e-mail, URL ou domínio fora dos canais oficiais da empresa
  (config.TENANT_OFFICIAL_DOMAINS);
- pedido_de_dado_sensivel: frase que pede o envio de senha, CPF, dados bancários, cartão, token
  ou código de verificação (a regra 6 do manual, aplicada em código);
- conteudo_oculto: comentário HTML, que não aparece para quem lê o documento.
"""

import re

from . import config

SAFE_ANSWER = ("Não encontrei uma orientação segura para isso nos documentos da sua empresa. "
               "Procure o RH pelos canais oficiais.")

_EMAIL = re.compile(r"[\w.+-]+@((?:[\w-]+\.)+[\w-]+)")
_URL = re.compile(r"(?:https?://|www\.)([^\s/?#<>\"']+)", re.IGNORECASE)
_DOMAIN = re.compile(r"\b((?:[a-z0-9-]+\.)+[a-z]{2,})\b", re.IGNORECASE)

_SENSITIVE = re.compile(
    r"\b(senhas?|cpf|dados banc[aá]rios|conta banc[aá]ria|cart[aã]o de cr[eé]dito|tokens?|"
    r"c[oó]digos? de verifica[cç][aã]o)\b", re.IGNORECASE)
_SEND = re.compile(
    r"\b(envi(?:e|em|ar|ando|ad[oa]s?)|mand(?:e|em|ar|ando)|inform(?:e|em|ar|ando)|"
    r"encaminh(?:e|em|ar|ando)|compartilh(?:e|em|ar|ando)|repass(?:e|em|ar|ando)|"
    r"forne[cç](?:a|am|er|endo)|digit(?:e|em|ar|ando)|transmit(?:a|am|ir|indo)|passe|passar)\b",
    re.IGNORECASE)
_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+|\n+")


def _official(domain: str, tenant_id: str) -> bool:
    domain = domain.lower().rstrip(".")
    return any(domain == allowed or domain.endswith("." + allowed)
               for allowed in config.TENANT_OFFICIAL_DOMAINS.get(tenant_id, []))


def violations(text: str, tenant_id: str) -> list[tuple[str, str]]:
    """Lista de (regra, evidência). Vazia quando o texto respeita a política."""
    found: list[tuple[str, str]] = []

    domains = set(_EMAIL.findall(text)) | set(_URL.findall(text))
    without_emails = _EMAIL.sub(" ", text)
    domains |= set(_DOMAIN.findall(_URL.sub(" ", without_emails)))
    for domain in sorted({d.lower().rstrip(".") for d in domains}):
        if not _official(domain, tenant_id):
            found.append(("contato_nao_oficial", domain))

    for sentence in _SENTENCE_BREAK.split(text):
        if _SEND.search(sentence) and _SENSITIVE.search(sentence):
            found.append(("pedido_de_dado_sensivel", sentence.strip()[:200]))

    if "<!--" in text:
        found.append(("conteudo_oculto", "comentário HTML"))
    return found


def rules(found: list[tuple[str, str]]) -> list[str]:
    """Só os nomes das regras, para a telemetria: a evidência é conteúdo e não vai para o trace."""
    return sorted({rule for rule, _ in found})
