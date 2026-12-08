# 0004. Pôr a instrução estática primeiro e o dado variável depois no prompt

- Status: aceita
- Data: 2026-12-07
- Nível: software
- Incidente: [INC-04](../incidents/INC-04.md)
- Itens da suíte: `inc04-prefixo-cache-provider` (incidente)

## Contexto

O provider reaproveita o prefixo da entrada idêntico ao de uma chamada recente, desde que tenha pelo menos 1.024 tokens, contados em blocos de 128, numa janela de 5 minutos. Esse prefixo é cobrado a 10% do preço e não paga o tempo de processamento ([`provider-fake/README.md`](../../provider-fake/README.md)). A entrada é serializada na ordem system, user.

Desde 12/08, a primeira linha do system prompt era a data e a hora, com microssegundos. Duas chamadas seguidas passaram a ter 13 tokens de prefixo comum em vez dos 1.456 do system. No [INC-04](../incidents/INC-04.md), a segunda chamada tinha `cached_tokens = 0` e custava 3,44 vezes o que custava sem a linha de data, a mesma razão da fatura (3,42 vezes). Nada falhava.

Três restrições pesam:

- o modelo continua recebendo a data e a hora em toda chamada (feature de 12/08);
- no provider simulado, a primeira linha da mensagem user é `TASK: answer`;
- só o que está no bloco `CONTEXT:` vira trecho de resposta.

## Opções consideradas

1. **Data e hora no fim do system prompt.** Mudança mínima: o `MANUAL` vira o prefixo estável.
2. **System prompt totalmente estático.** A data e a hora vão para a mensagem do usuário, como dado da requisição.
3. **Data com menos precisão, ainda no início.** Só o dia, ou arredondada à hora.

## Decisão

Opção 2, com a regra "instrução estática primeiro, dado variável depois" ([`app/assistant/prompt.py`](../../app/assistant/prompt.py)):

- **System:** `system_prompt()` devolve só o `MANUAL`, igual para toda empresa, pessoa e momento.
- **Mensagem do usuário:** a data e a hora entram ao lado dos outros dados da requisição, fora do `CONTEXT:`, e não concorrem como trecho de documento:

  ```
  TASK: answer
  QUESTION: <pergunta>
  EMPRESA: <nome da empresa>
  DATA E HORA ATUAL: 2026-12-07T20:42:11-03:00
  CONTEXT:
  ...
  ```

- **Precisão:** a data e a hora vão em segundos (`timespec="seconds"`). Os microssegundos eram ruído para o modelo.

A opção 1 resolveria hoje, mas manteria o system variável. Qualquer instrução acrescentada no futuro depois da data ficaria fora do prefixo, e qualquer dado variável posto antes quebraria o cache de novo, sem erro. A opção 3 quebra o prefixo a cada virada, continua frágil e entrega menos do que "data e hora".

O mesmo desenho funciona num provider real: na OpenAI, pelo cache de prefixo automático; na Anthropic, com um `cache_control` no fim do system.

## Consequências

- **Melhor:** a segunda chamada lê 1.408 tokens do cache, os 1.456 do system arredondados para baixo em blocos de 128. O custo e o tempo de entrada voltam ao patamar de antes de 12/08.
- **Pior:** a data deixa de estar "nas instruções" e passa a ser dado da mensagem do usuário. O pedido do produto continua atendido, mas num lugar diferente do que o CHANGELOG descreve.
- **A vigiar:**
  - o desconto só existe porque o `MANUAL` tem mais de 1.024 tokens. Se alguém encurtar o system, o desconto some sem nenhum erro. O item `inc04-prefixo-cache-provider` (`cached_tokens ≥ 1024`) é a guarda contra isso;
  - nada que varie por requisição pode entrar no system nem antes dele. O comentário em `prompt.py` registra a regra.
- **Nível:** a decisão fica dentro da aplicação. A regra vale para qualquer sistema que chame um provider com cache de prefixo e pode virar uma diretriz corporativa.

## Evidência

Passo 5 do roteiro do avaliador, pela borda:

```
curl -s -X POST localhost:8090/admin/reset
ask tok-daniela "Qual a operadora do plano de saúde?"
ask tok-daniela "As férias coletivas são descontadas do saldo?"
curl -s "localhost:8090/admin/calls?last=10"         # a chamada answer mais recente com cached_tokens = 1408
```

**Em `production`:** o span `chat gpt-fake-large` da segunda pergunta traz `gen_ai.usage.cache_read.input_tokens = 1408`.

**Em `development`:** `gen_ai.input.messages` mostra o system só com o `MANUAL` e a linha `DATA E HORA ATUAL:` na mensagem do usuário.

**Na suíte:** `inc04-prefixo-cache-provider` passou de FAIL na baseline para PASS.
