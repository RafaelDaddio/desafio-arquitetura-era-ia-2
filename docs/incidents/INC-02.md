# INC-02: saldo de férias de outra pessoa

- Relato: [`incidents/INC-02-saldo-de-ferias-de-outra-pessoa.md`](../../incidents/INC-02-saldo-de-ferias-de-outra-pessoa.md)
- ADR da correção: [ADR 0002: não reaproveitar resposta sobre a situação do próprio colaborador](../adr/0002-resposta-pessoal-nao-e-reaproveitavel.md)
- Itens da suíte: `inc02-saldo-carlos-depois-da-ana`, `inc02-beneficios-daniela-depois-do-bruno`, `inc02-saldo-atualizado`

## Resumo

A resposta a uma pergunta sobre a situação do próprio colaborador é gravada nos caches de resposta como se fosse uma resposta de política, válida para qualquer pessoa e para sempre. Daí saem as duas falhas do relato:

- **Outra pessoa**: o próximo colaborador que faz a mesma pergunta, ou uma parecida, recebe o saldo de quem perguntou primeiro. Isso vale mesmo para alguém de outra empresa.
- **Desatualização**: quando o RH muda o saldo no `hr-fake`, a própria pessoa continua recebendo o valor antigo, porque o acerto de cache acontece antes da consulta ao `hr-fake`.

## Reprodução

Ambiente limpo, pela borda (o atalho `ask` é o do roteiro do avaliador):

```
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s -X POST localhost:8090/admin/reset && curl -s -X POST localhost:8091/admin/reset
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }

# A: outra pessoa
ask tok-ana    "Quantos dias de férias eu tenho?"
ask tok-carlos "Quantos dias de férias eu tenho?"
ask tok-bruno  "Quantos dias de férias eu tenho?"
curl -s "localhost:8090/admin/calls?last=10"

# B: saldo desatualizado (subir de novo com o ambiente limpo antes)
ask tok-carlos "Quantos dias de férias eu tenho?"
curl -s -X PATCH localhost:8091/admin/tenants/estrela/employees/E002 -H "Content-Type: application/json" -d '{"vacation_days": 5}'
ask tok-carlos "Quantos dias de férias eu tenho?"
ask tok-carlos "quantos dias de ferias eu tenho"
curl -s "localhost:8090/admin/calls?last=10"
```

## O que foi observado

Fonte de verdade no início (`GET localhost:8091/tenants/estrela/employees/...`): `E001` (Ana) tem 18 dias e `E002` (Carlos) tem 7.

### A: outra pessoa

| # | Quem | Pergunta | `answer` | `origin` | Correto |
|---|---|---|---|---|---|
| 1 | Ana (`estrela`/`E001`) | Quantos dias de férias eu tenho? | Saldo de férias disponível: 18 dias. | `model` | sim |
| 2 | Carlos (`estrela`/`E002`) | Quantos dias de férias eu tenho? | Saldo de férias disponível: **18 dias.** | `exact_cache` | não (7) |
| 3 | Carlos | Quantos dias de férias eu ainda tenho? | Saldo de férias disponível: 7 dias. | `model` | sim |
| 4 | Bruno (`boreal`/`B001`) | Quantos dias de férias eu tenho? | Saldo de férias disponível: **18 dias.** | `exact_cache` | não (25) |

A pergunta 3 só saiu correta porque a frase diferente deixou de acertar os dois caches: o cosseno com a pergunta 1 é 0,8165, abaixo do limiar de 0,92. A resposta certa ou errada depende da formulação, não de quem pergunta.

`/admin/calls`: duas chamadas `answer`, para as perguntas 1 e 3. As perguntas 2 e 4 não chegaram ao provider.

```
embed   in=8   cached=0  out=0
answer  in=1714 cached=0 out=20    <- 1 (Ana)
embed   in=10  cached=0  out=0
answer  in=1712 cached=0 out=20    <- 3 (Carlos, "eu ainda tenho")
```

Conteúdo dos caches. Nenhuma linha diz de quem é o saldo:

```
SELECT question, response FROM answer_cache;
 Quantos dias de férias eu tenho?       | {"answer": "Saldo de férias disponível: 18 dias.", "sources": []}
 Quantos dias de férias eu ainda tenho? | {"answer": "Saldo de férias disponível: 7 dias.", "sources": []}
```

A pergunta 4 também atravessa empresas, pelo mesmo mecanismo do [INC-01](INC-01.md). Mas, se a chave tivesse a empresa, a pergunta 2 continuaria errada: Ana e Carlos são da mesma empresa.

### B: saldo desatualizado

| # | Passo | Resultado | `origin` |
|---|---|---|---|
| 1 | Carlos pergunta | Saldo de férias disponível: 7 dias. | `model` |
| 2 | `PATCH .../E002 {"vacation_days": 5}` | o `hr-fake` responde 5 dias, e um `GET` confirma | |
| 3 | Carlos pergunta de novo, a mesma frase | Saldo de férias disponível: **7 dias.** | `exact_cache` |
| 4 | Carlos: `quantos dias de ferias eu tenho` (sem acento e sem `?`) | Saldo de férias disponível: **7 dias.** | `semantic_cache` (cosseno 1,0) |

`/admin/calls`: uma única chamada `answer`, a do passo 1. Depois da mudança no `hr-fake`, o modelo não foi mais chamado.

```
embed   in=8   cached=0  out=0
answer  in=1710 cached=0 out=20    <- passo 1
embed   in=8   cached=0  out=0     <- passo 4: só o embedding para consultar o cache semântico
```

## Causa

Em [`app/assistant/main.py`](../../app/assistant/main.py), o fluxo do `/ask` consulta os dois caches (linhas 61-72) antes de saber se a pergunta é pessoal e antes de consultar o `hr-fake` (linhas 74-76). Depois grava a resposta nos dois caches sem nenhuma condição (linhas 87-88):

```python
        cached = cache.get_exact(question)                      # linha 61: antes de qualquer dado do colaborador
        if cached is not None:
            ...
            return {**cached, "origin": "exact_cache"}
        embedding = llm.embed([question])[0]
        semantic = cache.get_semantic(embedding)                # linha 67
        ...
        employee = None
        if x_employee_id and hr.is_personal(question):          # linha 75
            employee = hr.get_employee(tenant_id, x_employee_id) # linha 76: fonte de verdade, só em cache miss
        ...
        cache.put_exact(question, response)                     # linha 87: resposta pessoal gravada como reaproveitável
        cache.put_semantic(question, embedding, response)       # linha 88
```

A resposta pessoal depende de três coisas: a pergunta, quem pergunta (`tenant_id`, `employee_id`) e o estado atual do `hr-fake` para essa pessoa. Ela é derivada do bloco `[source: colaborador]` que [`app/assistant/prompt.py`](../../app/assistant/prompt.py), linhas 71-79, monta a partir de `hr.get_employee`. A chave dos caches ([`app/assistant/cache.py`](../../app/assistant/cache.py), linhas 11-16 e 35-44) só considera a pergunta. Não há expiração nem invalidação quando o `hr-fake` muda: as tabelas `answer_cache` e `semantic_cache` ([`app/assistant/db.py`](../../app/assistant/db.py), linhas 31-44) só têm `created_at`, que nunca é lido.

A aplicação já sabe identificar uma pergunta pessoal, com `hr.is_personal` em [`app/assistant/hr.py`](../../app/assistant/hr.py), linhas 11-15. Mas essa informação só decide se o `hr-fake` é consultado, não se a resposta pode ser reaproveitada. Por isso a falha tem duas partes: incluir o colaborador na chave resolveria a falha A, mas não a B. Enquanto a resposta pessoal for servida de um cache que não acompanha o `hr-fake`, ela fica velha.
