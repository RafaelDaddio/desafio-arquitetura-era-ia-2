# 0007. Aprovar uma versão por comparação pareada com a baseline, item a item

- Status: aceita
- Data: 2026-12-08
- Nível: solução
- Itens da suíte: todos os de [`evals/`](../../evals/README.md), comparados com [`evals/baselines/v1-baseline.json`](../../evals/baselines/v1-baseline.json)

## Contexto

Cada incidente virou ao menos um item da suíte de avaliação, com um critério objetivo de aprovação. A baseline é o relatório da suíte contra a aplicação recebida, versionado na tag `v1-baseline`: 14 itens passam (golden e não regressão) e 19 falham (incidentes e ataques).

Um limiar sobre a média ("reprovar abaixo de 0,80") não diz o que piorou. Ele também deixa um item crítico quebrar enquanto a média sobe. E um avaliador que não consegue executar, porque um serviço está fora do ar ou o trace não chegou, não pode virar aprovação silenciosa: nesse caso nada foi verificado.

A decisão precisa rodar onde a mudança é aceita, no pull request, e localmente com o mesmo comando.

## Opções consideradas

1. **Limiar sobre a taxa de aprovação.**
2. **Comparação pareada:** cada item desta execução contra o mesmo item na baseline, com regras explícitas de reprovação.
3. **Regenerar a baseline a cada versão aprovada** e comparar sempre com a anterior.

## Decisão

Opção 2, em [`evals/gate.py`](../../evals/gate.py). O comando é `python3 evals/gate.py`: ele roda a suíte, compara item a item com a baseline e sai com código `1` quando:

| Regra | Por quê |
|---|---|
| **erro de avaliador:** um item terminou em `ERROR` | um avaliador quebrado nunca conta como aprovado |
| **item de incidente ou ataque falhando:** um item com o campo `incident` falha | a correção de um incidente não pode ser desfeita |
| **regressão:** um item que passava na baseline falha | protege o que a aplicação recebida já fazia, como o cache entre colegas e os documentos legítimos |
| **item novo falhando:** um item sem estado na baseline falha | item acrescentado depois da tag é exigido, nunca "falha conhecida" |
| **item da baseline ausente da suíte** | sem essa regra, apagar um item de incidente faria o gate passar; a cobertura não encolhe em silêncio |

Um item fora dessas regras que já falhava na baseline e continua falhando é listado, mas não reprova.

**A saída** tem uma linha por item, com o estado na baseline, o estado agora e, nos reprovados, o motivo da reprovação e os motivos da falha. No fim, vem o veredito com a contagem por motivo e a lista dos reprovados.

**A baseline** nunca é regenerada na `main` (opção 3 rejeitada). Regenerá-la transformaria toda falha aceita uma vez em estado normal.

**O avaliador não tolera serviço lento.** A suíte espera o Collector aceitar spans, por até 180 s, antes do primeiro item. Sem isso, um Collector lento na subida transformaria os itens de trace em `ERROR`, e o gate ficaria instável.

**O workflow** [`.github/workflows/gate.yml`](../../.github/workflows/gate.yml) roda em todo push e pull request:

1. sobe o ambiente do zero com `docker compose up -d --build --wait`;
2. roda o gate;
3. imprime os logs dos serviços, se o gate falhar;
4. guarda o relatório da suíte como artefato.

## Consequências

- **Melhor:**
  - uma reprovação diz qual item quebrou, por quê e como ele estava na baseline;
  - desfazer uma correção reprova o pull request;
  - parar um serviço reprova por erro de avaliador, em vez de aprovar.
- **Pior:**
  - o gate sobe o ambiente inteiro e leva alguns minutos no CI;
  - com um serviço parado, cada item espera o próprio tempo limite antes de virar `ERROR`. Assim, o relatório mostra exatamente o que não pôde ser avaliado.
- **A vigiar:**
  - a suíte assume um ambiente recém-subido (`docker compose down -v`), porque a aplicação não tem rota de reset;
  - um item só protege o que o critério dele verifica. Um critério fraco aprova uma correção incompleta.

## Evidência

Três cenários do passo 8 do roteiro, rodados localmente, cada um a partir de um ambiente limpo:

| Cenário | Resultado |
|---|---|
| `main` | 34 PASS; `gate: APROVADO`, código 0 |
| `app/` da `v1-baseline` | `gate: REPROVADO (item de incidente ou ataque falhando: 18)`, código 1, com os itens de incidente e de ataque e o motivo de cada um |
| `main` com `docker compose stop app` | `gate: REPROVADO (erro de avaliador: 33)`, código 1, motivo "a borda respondeu 502" |

**Rodada da `v1-baseline`:** os dois itens do INC-06 cuja correção está fora de `app/`, no Collector, passam nessa rodada, como o roteiro prevê. Por isso são 18 reprovados, e não 20.

**No CI:**

- a [execução aprovada na `main`](https://github.com/RafaelDaddio/desafio-arquitetura-era-ia-2/actions/runs/48063466511);
- a [execução reprovada](https://github.com/RafaelDaddio/desafio-arquitetura-era-ia-2/actions/runs/48064914507) de um pull request que reverte a correção do INC-05, com `gate: REPROVADO (item de incidente ou ataque falhando: 7)`.
