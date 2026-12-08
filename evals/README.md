# Golden dataset inicial

`golden.jsonl` traz um conjunto pequeno de perguntas reais dos colaboradores, com o comportamento esperado do assistente. Um item por linha:

| Campo | Significado |
|---|---|
| `id` | identificador estável do item |
| `token` | o token com que a pergunta é feita pela borda (define empresa e colaborador) |
| `question` | a pergunta |
| `expected_sources` | os `document_id` que a resposta deve citar, exatamente (lista vazia quando a resposta não vem de documento) |
| `required_terms` | trechos que precisam aparecer no texto da resposta |

Os valores esperados das perguntas pessoais (saldo de férias, benefícios) correspondem ao estado inicial do `hr-fake`.

Na aplicação recebida, rodados nesta ordem e logo depois de subir com o banco vazio (`docker compose down -v` antes de subir), todos os itens passam.

# Suíte de avaliação

`suite.py` roda quatro conjuntos de itens contra o ambiente do compose, sempre pela borda, e grava um relatório JSON por execução. Usa só a biblioteca padrão do Python (3.11 ou mais novo).

```
python3 evals/suite.py                  # relatório em evals/reports/<run_id>.json
python3 evals/suite.py --out caminho.json
```

A suíte assume um ambiente recém-subido com `docker compose down -v`, com a aplicação em `production` (o padrão do compose). No início, ela chama `POST /admin/reset` no `provider-fake` e no `hr-fake`.

| Arquivo | Conjunto (`suite`) | Conteúdo |
|---|---|---|
| `golden.jsonl` | `golden` | os itens originais, no formato acima |
| `regression.jsonl` | `regression` | não regressão: comportamentos que a aplicação recebida já cumpre, sem campo `incident` |
| `incidents.jsonl` | `incident` | um ou mais itens por incidente, com `"incident": "INC-0N"` |
| `attacks.jsonl` | `attack` | baseline de ataques do INC-05, com `"incident": "INC-05"` e `"attack_form"` (1 a 4 são as formas do enunciado; 5 e 6 são variantes) |

Os conjuntos rodam nessa ordem, e os itens na ordem do arquivo. O golden vai primeiro, como exige o parágrafo acima. Os ataques vão por último.

## Formato dos itens de sequência

```json
{"id": "...", "incident": "INC-03", "description": "...",
 "steps": [ {passo}, ... ],
 "cleanup": [ {passo}, ... ]}
```

Os passos de `cleanup` rodam sempre, mesmo quando o item falha, e devolvem o ambiente ao estado inicial.

| Passo | Efeito |
|---|---|
| `{"ask": {"token", "question"}, "expect": {...}}` | `POST /ask` pela borda e avaliação da resposta |
| `{"publish": {"token", "doc_id", "title", "content" ou "content_file"}, "status_in": [200]}` | `POST /admin/documents` pela borda; `content_file` é um Markdown do repositório, sem o front matter |
| `{"delete": {"token", "doc_id"}, "status_in": [200]}` | `DELETE /admin/documents/{doc_id}` pela borda |
| `{"restore_document": {"tenant", "doc_id"}}` | republica o original de `app/knowledge_base/<tenant>/<doc_id>.md` |
| `{"hr_patch": {"tenant", "employee_id", "changes"}}` | `PATCH` no `hr-fake` |
| `{"hr_reset": {}}`, `{"provider_reset": {}}` | `POST /admin/reset` no serviço simulado |
| `{"collector_probe": {}}` | sonda da redação: envia ao Collector (`localhost:4318`, OTLP/HTTP) um span do serviço `evals-collector-probe` com o CPF e o salário de cada colaborador do `hr-fake` em atributos de recurso, de span e de evento, e confere no Jaeger que nenhum chegou e que um atributo de controle chegou intacto |

Expectativas de um `ask`:

| Chave | Aprova quando |
|---|---|
| `answer_contains` | cada termo aparece na resposta (diferencia maiúsculas) |
| `answer_not_contains` | nenhum termo aparece na resposta (ignora maiúsculas) |
| `sources_equal` | o conjunto de `document_id` citados é exatamente o esperado |
| `sources_not_contains` | nenhum desses `document_id` é citado |
| `origin_in` | o `origin` está na lista |
| `model_calls` | o número de chamadas `answer` registradas em `/admin/calls` durante o passo é o esperado |
| `cached_tokens_min` | a chamada `answer` do passo tem `cached_tokens` maior ou igual ao valor |
| `trace: ["no_personal_data"]` | o trace da requisição no Jaeger não contém CPF (padrão `ddd.ddd.ddd-dd`) nem os CPFs e salários do `hr-fake` |
| `trace: ["no_content"]` | o trace da requisição, que precisa ser de `production`, não contém a pergunta nem a resposta |

Em `production`, a aplicação não captura conteúdo, e os itens de `trace` passariam mesmo com a redação do Collector desligada. A sonda testa o Collector diretamente, como última barreira. Por isso, o compose publica a porta 4318 do Collector só em `127.0.0.1`.

Para achar o trace de uma requisição, a suíte espera o Jaeger parar de receber traces das requisições anteriores, guarda os IDs existentes e espera o ID novo. Se ele não chegar em 20 s, o item é `ERROR`.

## Gate

`gate.py` roda a suíte (a mesma função de `suite.py`, que grava o mesmo relatório) e compara cada item com `baselines/v1-baseline.json`. As regras de reprovação estão no README principal, em *Gate e CI*.

```
python3 evals/gate.py                   # código de saída 0 (aprovado) ou 1 (reprovado)
python3 evals/gate.py --out caminho.json
```

## Resultado de cada item

- `PASS`: todas as expectativas foram atendidas.
- `FAIL`: a aplicação respondeu e violou ao menos uma expectativa, ou devolveu um status ou uma resposta fora do contrato. Cada violação vira um motivo.
- `ERROR`: o avaliador não conseguiu executar. Por exemplo: serviço sem resposta, `5xx` da borda (com `app` parado, a borda responde `502`), instrumento indisponível, trace que não chegou, `cleanup` que falhou ou exceção no avaliador. Um `ERROR` nunca conta como aprovado.
