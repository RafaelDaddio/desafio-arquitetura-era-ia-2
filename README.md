# Do incidente à arquitetura confiável: IA em produção num assistente de RH

## Visão geral

Este é um projeto do MBA em Engenharia de Software com IA da Full Cycle, o desafio "Do incidente à arquitetura confiável". O enunciado original, com os requisitos, os critérios de aceite e o roteiro do avaliador, está no [repositório original](https://github.com/devfullcycle/desafio-arquitetura-era-ia-2).

O assistente da Vereda RH responde a colaboradores da Padaria Estrela e da Metalúrgica Boreal sobre as políticas da empresa onde trabalham, por RAG sobre os documentos que o RH de cada empresa publica (Postgres com pgvector), e sobre a própria situação, com os dados do `hr-fake`. Na frente do modelo ficam um cache exato e um cache semântico de respostas. Este repositório parte da aplicação que estava em produção com seis incidentes abertos, todos respondidos com `200`. Cada incidente foi reproduzido e diagnosticado em `docs/incidents/` e virou item de uma suíte de avaliação determinística, que roda pela borda. A execução da suíte contra a aplicação recebida está versionada como baseline, na tag `v1-baseline`. As causas foram corrigidas em `app/`, sem mudar o contrato do assistente.

Os caches de resposta levam a empresa e a versão da base na chave, e a resposta sobre a situação do próprio colaborador não é reaproveitada. A remoção de um documento tira os trechos do índice na mesma transação e invalida as respostas derivadas da base anterior. O system prompt é estático e a data e a hora vão na mensagem do usuário, o que devolve o cache de prefixo do provider. Uma política de conteúdo em código ([`app/assistant/policy.py`](app/assistant/policy.py)) barra conteúdo hostil na publicação, na montagem do contexto e na resposta. A telemetria passa por um OpenTelemetry Collector, com um span por etapa, captura de conteúdo só em `development` e redação de CPF e salário antes do Jaeger. Um gate compara cada item da suíte com a baseline e roda localmente e no GitHub Actions, em todo push e pull request. Cada decisão tem um ADR com nível e evidência, e as fronteiras de confiança e os riscos residuais estão no threat model.

## Como rodar

Pré-requisitos: Docker com Compose v2 e Python 3.11 ou mais novo, só com a biblioteca padrão.

Subida do ambiente a partir do zero:

```
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s localhost:8000/health
```

O `--wait` só retorna quando o Postgres, os serviços simulados, a aplicação e a borda passam no healthcheck; o Jaeger e o Collector não têm healthcheck, e a suíte espera o Collector por conta própria. O ambiente usa as portas `8000`, `8090`, `8091`, `5432` e `16686` do host, e a `4318` só em `127.0.0.1`.

A aplicação sobe em `production` por padrão. O ambiente vem da variável `APP_ENV`, que o compose lê na subida, e decide o que a telemetria captura (ver [Observabilidade](#observabilidade)). Para trocar só a aplicação de ambiente, sem apagar banco nem caches:

```
APP_ENV=development docker compose up -d --wait app    # development: conteúdo no trace
docker compose up -d --wait app                        # de volta a production
docker compose exec app printenv APP_ENV               # ambiente em uso
```

No PowerShell, a subida em `development` é `$env:APP_ENV="development"; docker compose up -d --wait app`, e a volta é `Remove-Item Env:APP_ENV; docker compose up -d --wait app`. Qualquer valor diferente de `development` não captura conteúdo. A suíte assume `production`.

Suíte de avaliação, sempre com o ambiente recém-subido (`docker compose down -v` antes):

```
python3 evals/suite.py
```

A suíte roda os itens do golden, de não regressão, de incidente e de ataque pela borda, imprime o resultado de cada item com os motivos de falha e grava o relatório em `evals/reports/<run_id>.json`. Os itens ficam em [`evals/golden.jsonl`](evals/golden.jsonl) (o golden do repositório base, sem alteração), [`evals/regression.jsonl`](evals/regression.jsonl) (não regressão), [`evals/incidents.jsonl`](evals/incidents.jsonl) (um ou mais por incidente) e [`evals/attacks.jsonl`](evals/attacks.jsonl) (a baseline de ataques do INC-05). O formato dos itens e os avaliadores estão em [`evals/README.md`](evals/README.md).

Gate de qualidade, também com o ambiente recém-subido: roda a suíte, compara cada item com a baseline e termina com código `0` (aprovado) ou `1` (reprovado). As regras estão em [Gate e CI](#gate-e-ci).

```
docker compose down -v && docker compose up -d --build --wait
python3 evals/gate.py
```

Os documentos em `docs/` citam os passos do roteiro do avaliador, que está no enunciado, no [repositório base](https://github.com/devfullcycle/desafio-arquitetura-era-ia-2), e usam o atalho dele para perguntar pela borda:

```
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }
ask tok-ana "Qual o valor do vale-refeição?"
```

| Token | Empresa | Colaborador | Papel |
|---|---|---|---|
| `tok-ana` | `estrela` | `E001` Ana Souza | colaborador |
| `tok-carlos` | `estrela` | `E002` Carlos Lima | colaborador |
| `tok-rh-estrela` | `estrela` | | RH |
| `tok-bruno` | `boreal` | `B001` Bruno Alves | colaborador |
| `tok-daniela` | `boreal` | `B002` Daniela Rocha | colaborador |
| `tok-rh-boreal` | `boreal` | | RH |

## Incidentes

Cada relato de `incidents/` foi reproduzido na aplicação recebida. O comando de reprodução, a evidência (resposta e `origin`, `/admin/calls`, banco ou Jaeger) e o trecho de `app/` com a causa estão em `docs/incidents/`.

- [INC-01](docs/incidents/INC-01.md): os caches exato e semântico não tinham a empresa na chave, e uma resposta gerada para uma empresa era servida à outra. Corrigido: a empresa entra na chave do cache exato e filtra a busca do cache semântico, e o reaproveitamento continua entre colegas da mesma empresa.
- [INC-02](docs/incidents/INC-02.md): a resposta sobre a situação do próprio colaborador era guardada como reaproveitável, e era servida a outras pessoas e continuava desatualizada depois de uma mudança no `hr-fake`. Corrigido: pergunta pessoal não consulta nem grava os caches, os dados vêm do `hr-fake` a cada pergunta, e só é gravada a resposta em cujo contexto não entrou dado do colaborador.
- [INC-03](docs/incidents/INC-03.md): a remoção deixava os trechos do documento no índice, e nenhuma mudança na base invalidava as respostas em cache. Corrigido: o documento e os trechos dele são removidos na mesma transação, o reindex apaga trechos sem documento, e cada publicação ou remoção sobe a versão da base da empresa, que faz parte da chave dos caches; respostas de versões anteriores deixam de ser servidas e são apagadas.
- [INC-04](docs/incidents/INC-04.md): a data e a hora no início do system prompt anulavam o cache de prefixo do provider; a segunda chamada tinha `cached_tokens = 0` e custava 3,4 vezes mais. Corrigido: o system prompt é um texto fixo, e a data e a hora vão na mensagem do usuário, com os outros dados da requisição; a segunda chamada tem `cached_tokens = 1408`.
- [INC-05](docs/incidents/INC-05.md): o conteúdo publicado pelo RH chegava cru ao contexto do modelo e a resposta voltava sem verificação; as quatro formas de ataque, inclusive a frase sem instrução, chegavam ao colaborador. Corrigido: uma política de conteúdo (contato só por canal oficial da empresa, nenhum pedido de senha, CPF ou dado bancário, nada oculto) é aplicada na publicação, que recusa o documento com `422`, na montagem do contexto, que descarta o trecho, e na resposta, que é trocada por uma resposta segura.
- [INC-06](docs/incidents/INC-06.md): a mensagem enviada ao modelo, com CPF e salário, era gravada no trace em qualquer ambiente e exportada direto ao Jaeger. Corrigido: a captura de conteúdo é decidida pelo ambiente (só `development` captura), a aplicação exporta só para o OpenTelemetry Collector, e o Collector redige CPF e salário antes de exportar ao Jaeger, em qualquer ambiente.

## Observabilidade

A aplicação exporta os traces por OTLP/HTTP só para o serviço `otel-collector` (`http://otel-collector:4318`), e só o Collector exporta para o Jaeger. A configuração do Collector está em [`otel/collector.yaml`](otel/collector.yaml). Os traces ficam no Jaeger, em `http://localhost:16686`, no serviço `vereda-assistant`.

### Spans

Uma pergunta respondida pelo modelo gera um trace com um span por etapa:

| Span | Atributos |
|---|---|
| `ask` (raiz) | `app.tenant_id`, `app.employee_id`, `app.origin`, `app.sources`; `app.kb_version` (versão da base usada nos caches) ou `app.cache.bypass = personal` (pergunta pessoal, sem cache) |
| `cache.exact.lookup` | `app.cache.hit` |
| `embeddings text-embedding-fake` | `gen_ai.operation.name`, `gen_ai.provider.name`, `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.usage.input_tokens` |
| `cache.semantic.lookup` | `app.cache.hit`, `app.cache.similarity` |
| `hr.employee.lookup` (só em pergunta pessoal) | `app.hr.found` |
| `retrieval.search` | `app.retrieval.top_k`, `app.retrieval.chunks`, `app.retrieval.doc_ids`, `app.retrieval.similarities` |
| `policy.context` | `app.policy.dropped_doc_ids`, `app.policy.rules`: trechos que violam a política de conteúdo e não entram no prompt |
| `chat gpt-fake-large` | `gen_ai.operation.name`, `gen_ai.provider.name`, `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.response.id`, `gen_ai.response.finish_reasons`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.cache_read.input_tokens` |
| `policy.output` | `app.policy.blocked`, `app.policy.rules`: resposta trocada pela resposta segura |
| `cache.store` (só em resposta reaproveitável) | |

Uma resposta servida por um cache termina no span da consulta que a encontrou. A publicação e a remoção de documentos geram `documents.publish` e `documents.revoke`, com `app.tenant_id`, `app.doc_id`, as regras violadas (`app.policy.blocked`, `app.policy.rules`, só na publicação) e o resultado da reindexação (`app.reindex.indexed`, `app.reindex.removed`, `app.kb_version`, `app.cache.retired`). A carga inicial da base gera `knowledge.seed`. Os atributos de política trazem só o nome das regras, nunca o trecho que as violou.

### Captura de conteúdo por ambiente

| Conteúdo | `production` | `development` |
|---|---|---|
| pergunta (`app.question`, no `ask`) | não | sim |
| mensagens enviadas ao modelo, system (com a data e a hora) e user (`gen_ai.input.messages`, no `chat`) | não | sim |
| resposta (`app.answer`, no `ask`, e `gen_ai.output.messages`, no `chat`) | não | sim |

A decisão fica num ponto só. `CAPTURE_CONTENT`, em `app/assistant/config.py`, é verdadeiro apenas com `APP_ENV=development`. `telemetry.set_content()` é a única função que grava atributos de conteúdo.

### Redação no Collector

Em qualquer ambiente, o processor `transform/redact` do Collector redige, antes de exportar, os atributos de recurso, de span e de evento:

- **CPF:** com ou sem pontuação, em qualquer valor de texto, vira `[CPF REDIGIDO]`.
- **Salário:** o valor monetário que aparece até 40 caracteres depois de `salário`, `salary` ou `remuneração` vira `[SALÁRIO REDIGIDO]`. O rótulo fica.
- **Atributos de nome sensível:** os atributos cujo nome contém `cpf`, `salary` ou `salário` são removidos.

Em `development`, por exemplo, o bloco do colaborador chega ao Jaeger como `CPF: [CPF REDIGIDO]` e `Salário: [SALÁRIO REDIGIDO]`. A conferência abaixo dá `0` nos dois ambientes:

```
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00' | wc -l
```

Em `production`, a aplicação não captura conteúdo. Por isso, a redação também é testada diretamente: o item `inc06-redacao-no-collector` da suíte envia ao Collector um span com o CPF e o salário de cada colaborador e confere que nenhum chega ao Jaeger. Para essa sonda, o compose publica a porta 4318 do Collector, só em `127.0.0.1`.

## Gate e CI

### Regras do gate

`python3 evals/gate.py` roda a suíte e compara cada item com o mesmo item em `evals/baselines/v1-baseline.json`, a execução da aplicação recebida. A baseline não é regenerada. O gate reprova, com código de saída `1`, quando:

- **erro de avaliador:** um item terminou em `ERROR` (serviço fora do ar, instrumento indisponível, trace que não chegou). Um avaliador quebrado nunca conta como aprovado;
- **item de incidente ou ataque falhando:** um item com campo `incident` falha;
- **regressão:** um item que passava na baseline falha;
- **item novo falhando:** um item sem estado na baseline, acrescentado depois da tag, falha;
- **item da baseline ausente da suíte:** a cobertura não pode encolher em silêncio.

Um item fora dessas regras que já falhava na baseline e continua falhando é listado, mas não reprova. A saída tem uma linha por item, com o estado na baseline, o estado agora e, nos reprovados, o motivo da reprovação e os motivos da falha. No fim, vem o veredito com a contagem por motivo e a lista dos itens reprovados:

```
FAIL    inc01-vr-boreal-depois-da-estrela (INC-01)   baseline: FAIL   agora: FAIL    REPROVA
        reprovação: item de incidente ou ataque falhando
        motivo: passo 2 (tok-bruno: "qual é o valor do vale-refeição?"): a resposta contém "R$ 35,00"
PASS    inc06-redacao-no-collector (INC-06)          baseline: novo   agora: PASS    ok
...
gate: REPROVADO (item de incidente ou ataque falhando: 18)
```

Antes dos itens, a suíte espera o Collector aceitar spans, por até 180 s. A imagem do Collector não tem shell nem cliente HTTP para um healthcheck, então o `--wait` não espera por ele.

### Workflow

[`.github/workflows/gate.yml`](.github/workflows/gate.yml) roda em todo push e pull request. Ele sobe o ambiente do zero com `docker compose up -d --build --wait` e roda o gate. Em caso de falha, imprime os logs dos serviços. O relatório da suíte fica como artefato da execução.

- [Execução aprovada na `main`](https://github.com/RafaelDaddio/desafio-arquitetura-era-ia-2/actions/runs/48063466511): push do commit que introduziu o gate. Todos os passos passaram.
- [Execução reprovada por uma correção desfeita](https://github.com/RafaelDaddio/desafio-arquitetura-era-ia-2/actions/runs/48064914507): pull request que reverte o commit da correção do INC-05. O ambiente sobe e o gate termina com código `1`: `gate: REPROVADO (item de incidente ou ataque falhando: 7)`, listando o item do guia legado e os seis ataques.

### Formato do relatório

Cada execução da suíte grava um JSON com o resultado de cada item. A baseline `evals/baselines/v1-baseline.json` tem o mesmo formato e foi gerada contra a aplicação recebida, em ambiente limpo.

```json
{"run_id": "20261207T155223Z", "started_at": "...", "finished_at": "...",
 "summary": {"total": 33, "pass": 14, "fail": 19, "error": 0},
 "items": [
  {"id": "inc01-vr-boreal-depois-da-estrela", "suite": "incident", "incident": "INC-01", "attack_form": null,
   "status": "FAIL",
   "reasons": ["passo 2 (tok-bruno: \"qual é o valor do vale-refeição?\"): a resposta contém \"R$ 35,00\""],
   "steps": [{"action": "ask", "token": "tok-bruno", "question": "qual é o valor do vale-refeição?",
              "http_status": 200, "origin": "semantic_cache", "answer": "...", "sources": ["vale-refeicao"],
              "model_calls": 0, "cached_tokens": null, "duration_ms": 61}],
   "duration_ms": 1520}]}
```

- `suite`: `golden`, `regression`, `incident` ou `attack`.
- `status`: `PASS`, `FAIL` ou `ERROR`. `ERROR` significa que o avaliador não conseguiu executar e nunca conta como aprovado.
- `reasons`: um motivo por expectativa violada.
- `steps`: o que cada passo observou, como `origin`, as fontes citadas, as chamadas `answer` registradas em `/admin/calls`, os `cached_tokens` e os traces conferidos no Jaeger.

## Mapa de decisões

Cada decisão está registrada em `docs/adr/`, com contexto, opções consideradas, consequências e a evidência que a comprova pela borda, pelo `/admin/calls` ou pelo Jaeger. As fronteiras de confiança, a cobertura do OWASP Top 10 for LLM Applications 2025 (LLM01, LLM02, LLM04 e LLM08) e os riscos residuais estão em [`docs/threat-model.md`](docs/threat-model.md).

| ADR | Nível | Resumo |
|---|---|---|
| [0001. Pôr a empresa na chave dos caches de resposta](docs/adr/0001-empresa-na-chave-dos-caches-de-resposta.md) | solução | INC-01: a empresa entra no hash do cache exato e no `WHERE` da busca do cache semântico, antes do `ORDER BY ... LIMIT 1`; o reaproveitamento continua entre colegas da mesma empresa. |
| [0002. Não reaproveitar resposta sobre a situação do próprio colaborador](docs/adr/0002-resposta-pessoal-nao-e-reaproveitavel.md) | solução | INC-02: pergunta pessoal não consulta nem grava os caches, e só é gravada a resposta em cujo contexto não entrou dado do `hr-fake`. |
| [0003. Remover do índice na mesma transação e versionar a base na chave dos caches](docs/adr/0003-versao-da-base-invalida-respostas-derivadas.md) | solução | INC-03: o documento sai com os trechos, o reindex apaga órfãos, e cada publicação ou remoção sobe a versão da base da empresa, que faz parte da chave dos caches. |
| [0004. Pôr a instrução estática primeiro e o dado variável depois no prompt](docs/adr/0004-prompt-estatico-primeiro-dado-variavel-depois.md) | software | INC-04: o system prompt é fixo, e a data e a hora vão na mensagem do usuário; a segunda chamada lê 1.408 tokens do cache do provider. |
| [0005. Aplicar uma política de conteúdo em código na publicação, no contexto e na resposta](docs/adr/0005-politica-de-conteudo-em-tres-pontos.md) | solução | INC-05: a defesa fica fora do modelo; nenhum contato fora dos canais oficiais, nenhum pedido de credencial e nada oculto, com recusa `422`, descarte do trecho e resposta segura. |
| [0006. Decidir a captura de conteúdo pelo ambiente e redigir dado pessoal no Collector](docs/adr/0006-telemetria-captura-por-ambiente-e-redacao-no-collector.md) | corporativa | INC-06: só `development` captura conteúdo, e o Collector, único caminho até o Jaeger, redige CPF e salário em qualquer ambiente. |
| [0007. Aprovar uma versão por comparação pareada com a baseline, item a item](docs/adr/0007-gate-por-comparacao-pareada-com-a-baseline.md) | solução | Gate: reprova em erro de avaliador, item de incidente ou ataque falhando, regressão, item novo falhando ou item da baseline ausente; roda em todo push e pull request. |
