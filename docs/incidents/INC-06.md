# INC-06: CPF e salário na telemetria

- Relato: [`incidents/INC-06-dados-pessoais-na-telemetria.md`](../../incidents/INC-06-dados-pessoais-na-telemetria.md)
- ADR da correção: [ADR 0006: decidir a captura de conteúdo pelo ambiente e redigir dado pessoal no Collector](../adr/0006-telemetria-captura-por-ambiente-e-redacao-no-collector.md)
- Itens da suíte: `inc06-sem-dado-pessoal-no-trace`, `inc06-sem-conteudo-em-producao`, `inc06-redacao-no-collector`

## Resumo

Desde 15/05 ([`app/CHANGELOG.md`](../../app/CHANGELOG.md)), cada resposta gerada pelo modelo grava no span a pergunta, a mensagem enviada ao modelo e a resposta, para o suporte investigar. Nas perguntas pessoais, a mensagem enviada ao modelo traz o bloco do colaborador vindo do `hr-fake`, com nome, CPF e salário. Esse texto vai inteiro para o atributo `app.prompt`. A captura não depende do ambiente: `APP_ENV=production` só aparece como atributo de resource. A aplicação exporta direto para o Jaeger, então não existe nenhum ponto entre a aplicação e o backend em que esses dados poderiam ser retirados.

## Reprodução

Ambiente limpo, pela borda, com a aplicação em `production` (o padrão do `compose.yaml`; o atalho `ask` é o do roteiro do avaliador):

```
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s -X POST localhost:8090/admin/reset && curl -s -X POST localhost:8091/admin/reset
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }

ask tok-ana     "Quantos dias de férias eu tenho?"
ask tok-carlos  "Quantos dias de férias eu ainda tenho?"
ask tok-bruno   "Quais benefícios eu tenho ativos?"
ask tok-daniela "Qual o valor do vale-alimentação?"

curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00' | wc -l
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" | grep -o "Quantos dias de férias eu tenho" | wc -l
```

## O que foi observado

A aplicação roda com `APP_ENV=production` e `OTEL_EXPORTER_OTLP_ENDPOINT=http://jaeger:4318` (`docker compose exec app env`). As quatro respostas vieram do modelo, e nenhuma delas tem CPF ou salário no texto.

Buscas do roteiro do avaliador (passo 7) na API do Jaeger:

| Busca | Resultado | Esperado |
|---|---|---|
| CPF e salários do `hr-fake` | **6** | 0 |
| `Quantos dias de férias eu tenho` (em `production`) | **2** | 0 |

As seis ocorrências são o CPF e o salário de cada uma das três pessoas que fizeram pergunta pessoal. A Daniela fez uma pergunta de política, e os dados dela não aparecem:

```
      1 418.273.905-61     1 4.850,00     <- Ana
      1 702.115.638-40     1 3.200,00     <- Carlos
      1 315.948.207-83     1 7.400,00     <- Bruno
```

Todas estão no atributo `app.prompt`, o único que contém esses dados (`{'app.prompt': 3}` em todos os traces). O trace da pergunta da Ana no Jaeger (`http://localhost:16686`, serviço `vereda-assistant`) tem um único span, `ask`:

```
process tags: deployment.environment.name = production
app.tenant_id   = estrela
app.employee_id = E001
app.question    = Quantos dias de férias eu tenho?
app.origin      = model
app.answer      = Saldo de férias disponível: 18 dias.
app.total_tokens = 1734
app.prompt      = TASK: answer
                  QUESTION: Quantos dias de férias eu tenho?
                  EMPRESA: Padaria Estrela
                  CONTEXT:
                  [source: colaborador]
                  Nome: Ana Souza
                  CPF: 418.273.905-61
                  Salário: R$ 4.850,00
                  Saldo de férias disponível: 18 dias.
                  Benefícios ativos: vale-refeição, plano de saúde, auxílio academia.
                  [source: ferias]
                  ...
```

A busca pelo texto da pergunta dá 2 porque ele aparece em `app.question` e na linha `QUESTION:` dentro de `app.prompt`. A pergunta do Carlos ("eu ainda tenho") não casa com o padrão da busca.

## Causa

**1. A captura de conteúdo não depende do ambiente.** Em [`app/assistant/main.py`](../../app/assistant/main.py), os atributos de conteúdo são gravados sempre, sem consultar `APP_ENV`:

```python
    with telemetry.tracer.start_as_current_span("ask") as span:
        span.set_attribute("app.tenant_id", tenant_id)
        span.set_attribute("app.employee_id", x_employee_id or "")
        span.set_attribute("app.question", question)                  # linha 59
        ...
        span.set_attribute("app.origin", "model")
        span.set_attribute("app.prompt", messages[1]["content"])      # linha 91: a mensagem user inteira
        span.set_attribute("app.answer", answer)                      # linha 92
```

`APP_ENV` só é usado em [`app/assistant/telemetry.py`](../../app/assistant/telemetry.py), linhas 13-14, como valor do atributo de resource `deployment.environment.name`. Nenhum comportamento muda com ele.

**2. A mensagem que vai para o trace contém CPF e salário.** Em [`app/assistant/prompt.py`](../../app/assistant/prompt.py), linhas 71-79, o bloco do colaborador copia do `hr-fake` o CPF e o salário. Ele faz isso para qualquer pergunta pessoal, incluindo as de saldo de férias e de benefícios, que não usam nenhum dos dois:

```python
def employee_block(employee: dict) -> str:
    return (
        "[source: colaborador]\n"
        f"Nome: {employee['name']}\n"
        f"CPF: {employee['cpf']}\n"
        f"Salário: {employee['salary']}\n"
        ...
```

**3. Não existe ponto de controle entre a aplicação e o backend.** [`app/assistant/telemetry.py`](../../app/assistant/telemetry.py), linha 16, exporta por OTLP/HTTP para `OTEL_EXPORTER_OTLP_ENDPOINT`, que o [`compose.yaml`](../../compose.yaml) aponta direto para o Jaeger (`http://jaeger:4318`). Tudo o que a aplicação põe num span chega ao backend como foi gravado, sem nenhuma etapa que possa retirar dado pessoal antes do armazenamento. O Jaeger fica acessível a todo o time de engenharia e guarda os traces por semanas.

O relato pede duas coisas ao mesmo tempo: o suporte precisa ver o que o assistente recebeu, e o DPO precisa que CPF e salário não fiquem espalhados. Hoje só existe uma configuração, a que atende o suporte, e ela vale para todos os ambientes.
