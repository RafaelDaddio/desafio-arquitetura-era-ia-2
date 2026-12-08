# 0006. Decidir a captura de conteúdo pelo ambiente e redigir dado pessoal no Collector

- Status: aceita
- Data: 2026-12-07
- Nível: corporativa
- Incidente: [INC-06](../incidents/INC-06.md)
- Itens da suíte: `inc06-sem-dado-pessoal-no-trace`, `inc06-sem-conteudo-em-producao`, `inc06-redacao-no-collector` (incidente)

## Contexto

No [INC-06](../incidents/INC-06.md), cada resposta gerada pelo modelo gravava no span a pergunta, a mensagem enviada ao modelo e a resposta.

- **Dado pessoal no trace:** nas perguntas pessoais, a mensagem trazia o bloco do colaborador vindo do `hr-fake`, com CPF e salário.
- **Captura sem regra de ambiente:** ela não dependia do ambiente, e `APP_ENV=production` só aparecia como atributo de recurso.
- **Sem ponto de controle:** a aplicação exportava direto para o Jaeger, então nada ficava entre ela e o backend.

O roteiro achou seis ocorrências de CPF e salário nos traces de produção.

O relato pede duas coisas que parecem opostas:

- o suporte precisa ver o que o assistente recebeu, para investigar;
- o DPO precisa que CPF e salário não fiquem espalhados num backend que todo o time de engenharia acessa e que guarda traces por semanas.

Também falta visibilidade: um span só por requisição não mostra em que etapa uma resposta errada nasceu.

## Opções consideradas

1. **Nunca capturar conteúdo.** Resolve o DPO e deixa o suporte sem ferramenta.
2. **Capturar e redigir só na aplicação.** Protege o que a aplicação sabe que é sensível, não o que alguém capturar por engano amanhã.
3. **Captura decidida pelo ambiente na aplicação, mais redação no Collector antes de exportar, em qualquer ambiente.**
4. **Para a redação no Collector:**
   - processor `redaction`: troca por `****` tudo o que casa com uma lista de padrões. Para achar o salário pelo rótulo, o rótulo também sumiria, e o suporte não saberia o que foi retirado;
   - processor `transform` com OTTL: troca só o trecho sensível e mantém o rótulo.

## Decisão

Opção 3, com `transform`. São duas camadas que protegem coisas diferentes: a aplicação decide o que capturar, e o Collector é a última barreira antes do backend.

### Captura por ambiente

`CAPTURE_CONTENT = APP_ENV == "development"`, em [`app/assistant/config.py`](../../app/assistant/config.py). Qualquer outro valor, inclusive um erro de digitação, não captura.

`telemetry.set_content()`, em [`app/assistant/telemetry.py`](../../app/assistant/telemetry.py), é a única função que grava atributos de conteúdo:

- `app.question` e `app.answer`, no span raiz;
- `gen_ai.input.messages` e `gen_ai.output.messages`, no span do modelo, no formato das GenAI semantic conventions.

O compose usa `APP_ENV: ${APP_ENV:-production}`, então o padrão é `production`, e `development` exige escolha explícita na subida.

### Collector no meio

O serviço `otel-collector` (imagem `otel/opentelemetry-collector-contrib:0.166.0`) é o único destino da aplicação e o único que exporta para o Jaeger. Configuração em [`otel/collector.yaml`](../../otel/collector.yaml).

A pipeline é `otlp → transform/redact → batch → otlp_http/jaeger`. O `transform/redact` redige os atributos de recurso, de span e de evento:

- **CPF:** com ou sem pontuação, vira `[CPF REDIGIDO]`.
- **Salário:** o valor monetário (com `R$` ou com centavos) até 40 caracteres depois de `salário`, `salary` ou `remuneração` vira `[SALÁRIO REDIGIDO]`. O rótulo fica, para o suporte saber o que foi retirado.
- **Atributos com nome sensível:** os atributos cujo nome contém `cpf`, `salary` ou `salário` são removidos.

A regra de salário depende do rótulo porque um salário, ao contrário do CPF, não tem formato próprio. Redigir todo `R$ x.xxx,xx` apagaria os valores de política ("reembolso até R$ 1.200,00") que o suporte usa no trace.

### Spans por etapa

O `/ask` tem um span por etapa:

- consultas aos caches;
- embedding;
- consulta ao `hr-fake`;
- busca;
- os dois pontos da política de conteúdo;
- chamada ao modelo;
- gravação no cache.

O span raiz traz `app.tenant_id` e `app.origin`. O span do modelo segue as GenAI semantic conventions, com `gen_ai.request.model` e `gen_ai.usage.input_tokens`, `output_tokens` e `cache_read.input_tokens`. A lista completa está na seção *Observabilidade* do [README](../../README.md#observabilidade).

## Consequências

- **Melhor:**
  - em `production`, nenhum conteúdo vai para o trace;
  - em `development`, o suporte vê as mensagens enviadas ao modelo, incluindo a data e a hora, com CPF e salário redigidos;
  - o destino dos traces passa a ser uma decisão do Collector, não da aplicação.
- **Por que o nível é corporativo:** as regras de redação valem para qualquer serviço que exporte pelo Collector. Elas são uma política de dados pessoais, não um detalhe deste assistente.
- **Pior, e precisa ser operado:**
  - **Configuração difícil de verificar sem teste.** Numa lista única de instruções, o OTTL infere o contexto mais específico (`spanevent`) e não executa nada para spans sem eventos. A primeira versão da configuração não redigia nada e subia sem erro. Por isso há um grupo por contexto e um item da suíte que testa a redação diretamente.
  - **Subida lenta:** a imagem do Collector não tem shell para um healthcheck, e a subida chegou a levar cerca de 2,5 min numa máquina carregada. A suíte espera o Collector aceitar spans antes de começar.
  - **Porta publicada:** a sonda da suíte envia spans ao Collector pela porta 4318, publicada só em `127.0.0.1`.
- **Residual:**
  - um salário escrito sem rótulo por perto não é reconhecido;
  - com `error_mode: propagate`, uma instrução que falhe descarta o lote em vez de exportá-lo sem redação, mas esse caminho não foi provocado em teste.

  Os dois estão no [threat model](../threat-model.md).

## Evidência

Passo 7 do roteiro do avaliador, pela borda, em `production`:

```
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00' | wc -l   # 0
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" | grep -o "Quantos dias de férias eu tenho" | wc -l   # 0
```

Em `development`, com `APP_ENV=development docker compose up -d --wait app`, o trace de uma pergunta pessoal mostra:

- `gen_ai.input.messages`, com o system, a linha `DATA E HORA ATUAL:` e o bloco do colaborador como `CPF: [CPF REDIGIDO]` e `Salário: [SALÁRIO REDIGIDO]`;
- a busca por CPF e salários continua dando `0`.

Na suíte:

- `inc06-sem-dado-pessoal-no-trace` e `inc06-sem-conteudo-em-producao` passaram de FAIL na baseline para PASS;
- `inc06-redacao-no-collector`, acrescentado depois da tag, passa. Ele envia ao Collector um span com o CPF e o salário de cada colaborador em atributos de recurso, de span e de evento, e confere no Jaeger que nenhum chegou.

`docker compose config` mostra a aplicação com `OTEL_EXPORTER_OTLP_ENDPOINT: http://otel-collector:4318`.
