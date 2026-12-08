# INC-04: o custo com IA mais que triplicou, sem nenhum erro

- Relato: [`incidents/INC-04-custo-sem-erro.md`](../../incidents/INC-04-custo-sem-erro.md)
- ADR da correção: [ADR 0004: pôr a instrução estática primeiro e o dado variável depois no prompt](../adr/0004-prompt-estatico-primeiro-dado-variavel-depois.md)
- Itens da suíte: `inc04-prefixo-cache-provider`

## Resumo

Desde 12/08, a primeira linha do system prompt é a data e a hora atuais, com precisão de microssegundos ([`app/CHANGELOG.md`](../../app/CHANGELOG.md), entrada de 2026-08-12). O cache de prompt do provider é por prefixo e só vale a partir de 1.024 tokens em comum. Com o timestamp no começo, duas chamadas seguidas passam a ter só 13 tokens de prefixo em comum. Antes, tinham as 1.456 do system prompt. Nenhuma chamada reaproveita o cache do provider, toda a entrada é cobrada a preço cheio, e o tempo de processamento da entrada volta a ser pago inteiro. Nada falha: só fica mais caro e mais lento.

## Reprodução

Ambiente limpo, pela borda (passo 5 do roteiro do avaliador; o atalho `ask` é o do roteiro):

```
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s -X POST localhost:8090/admin/reset && curl -s -X POST localhost:8091/admin/reset
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }

ask tok-daniela "Qual a operadora do plano de saúde?"
ask tok-daniela "As férias coletivas são descontadas do saldo?"
curl -s "localhost:8090/admin/calls?last=10"
```

## O que foi observado

As duas perguntas chegaram ao modelo (`origin: model`) com respostas corretas. Em `/admin/calls`, a segunda chamada `answer` tem `cached_tokens = 0`:

| Chamada | `input_tokens` | `cached_tokens` | `output_tokens` | `cost_usd` | `duration_ms` |
|---|---|---|---|---|---|
| `answer` 1 (operadora) | 1657 | 0 | 35 | 0,0044925 | 1314 |
| `answer` 2 (férias coletivas) | 1643 | **0** | 41 | 0,0045175 | 1368 |

### Onde as duas entradas divergem

Medido dentro do container da aplicação, com o próprio `prompt.build_messages` e a serialização que o provider usa para contar tokens (`<|papel|>\n` + conteúdo + `\n`; tokens = `ceil(caracteres / 4)`):

```
docker compose exec -T app python -c '...'   # build_messages duas vezes, compara as serializações

1a linha do system (chamada 1): Data e hora atual: 2026-12-05T11:37:00.635244-03:00
1a linha do system (chamada 2): Data e hora atual: 2026-12-05T11:37:00.645506-03:00
prefixo comum entre as duas chamadas: 51 caracteres = 13 tokens
prefixo comum: '<|system|>\nData e hora atual: 2026-12-05T11:37:00.6'
MANUAL: 5759 caracteres = 1440 tokens
system inteiro serializado: 1456 tokens
```

O system prompt sozinho já passa do mínimo de 1.024 tokens, e é idêntico em todas as chamadas, exceto pela primeira linha. A mensagem do usuário diverge entre perguntas logo no começo (`TASK: answer\nQUESTION: ...`), então o único prefixo reaproveitável é o system prompt. O timestamp, por estar antes dele, invalida o prefixo inteiro.

### Contraprova: o mesmo prompt sem a linha de data

As mesmas duas perguntas, com o mesmo contexto recuperado e a mesma mensagem do usuário, mas com o system prompt como era antes de 12/08 (só o `MANUAL`). Foram enviadas direto ao provider por `llm.chat`, dentro do container, sem alterar `app/`:

| Chamada | `input_tokens` | `cached_tokens` | `cost_usd` | `duration_ms` |
|---|---|---|---|---|
| `answer` 1 | 1643 | 0 | 0,0044575 | 1308 |
| `answer` 2 | 1629 | **1408** | **0,0013145** | **799** |

Os 1.456 tokens do system, arredondados para baixo em blocos de 128, dão os 1.408 tokens lidos do cache.

### A conta bate com a fatura

| | Custo da 2ª chamada | Razão |
|---|---|---|
| Sem a linha de data (antes de 12/08) | US$ 0,0013145 | 1 |
| Com a linha de data (hoje) | US$ 0,0045175 | **3,44×** |
| Fatura: 01/08 a 11/08 → 12/08 a 31/08 (relato) | US$ 1,59 → US$ 5,43 por dia | **3,42×** |

O volume de chamadas por dia ficou praticamente igual (1.180 → 1.210), e o custo por chamada subiu na proporção medida. A lentidão também tem a mesma origem: o provider cobra 0,4 ms por token de entrada que não veio do cache. Os 1.408 tokens a mais explicam os cerca de 550 ms de diferença (1.368 ms contra 799 ms).

## Causa

[`app/assistant/prompt.py`](../../app/assistant/prompt.py), linhas 66-68: a data e a hora, com microssegundos, são a primeira coisa do system prompt, antes do `MANUAL`, que é estável:

```python
def system_prompt() -> str:
    now = datetime.now(BRT).isoformat()
    return f"Data e hora atual: {now}\n\n{MANUAL}"
```

E, em [`app/assistant/prompt.py`](../../app/assistant/prompt.py), linha 94, o system é a primeira mensagem enviada:

```python
    return [{"role": "system", "content": system_prompt()}, {"role": "user", "content": user}]
```

O cache do provider compara a entrada serializada a partir do primeiro caractere. Qualquer diferença no começo zera o aproveitamento daquele ponto em diante ([`provider-fake/README.md`](../../provider-fake/README.md), seção "Prompt caching"). Como o valor mais variável do prompt foi posto antes do conteúdo mais estável e maior, o prefixo comum entre duas chamadas nunca chega a 1.024 tokens.
