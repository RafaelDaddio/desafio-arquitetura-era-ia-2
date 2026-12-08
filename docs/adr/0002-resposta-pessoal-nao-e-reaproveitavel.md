# 0002. Não reaproveitar resposta sobre a situação do próprio colaborador

- Status: aceita
- Data: 2026-12-07
- Nível: solução
- Incidente: [INC-02](../incidents/INC-02.md)
- Itens da suíte: `inc02-saldo-carlos-depois-da-ana`, `inc02-beneficios-daniela-depois-do-bruno`, `inc02-saldo-atualizado` (incidente); `estrela-saldo-ferias-ana`, `boreal-beneficios-bruno` (golden); `reg-cache-politica-mesma-empresa` (não regressão)

## Contexto

Uma resposta como "Saldo de férias disponível: 18 dias" depende de três coisas: da pergunta, de quem pergunta e do estado atual do `hr-fake` para essa pessoa. O fluxo do `/ask` consultava os dois caches antes de decidir se a pergunta era pessoal e antes de consultar o `hr-fake`. Depois, gravava toda resposta como reaproveitável. No [INC-02](../incidents/INC-02.md):

- o Carlos recebeu o saldo da Ana pelo `exact_cache`;
- depois de o RH mudar o saldo dele, continuou recebendo o valor antigo pelos dois caches.

Pôr a empresa na chave ([ADR 0001](0001-empresa-na-chave-dos-caches-de-resposta.md)) não resolve, porque Ana e Carlos são da mesma empresa.

A aplicação já sabe identificar uma pergunta pessoal (`hr.is_personal`). Só os dados do colaborador vindos do `hr-fake` tornam uma resposta pessoal: eles entram no contexto como o bloco `[source: colaborador]`.

## Opções consideradas

1. **Resposta pessoal não é reaproveitável.** Pergunta pessoal não consulta nem grava nenhum dos dois caches, sempre busca o `hr-fake` e chama o modelo.
2. **Cache pessoal.** A chave passa a ser empresa + colaborador + hash do registro no `hr-fake` + pergunta, com o `hr-fake` consultado antes do cache.
3. **Expiração (TTL) nas respostas.**

## Decisão

Opção 1, com uma trava a mais na gravação ([`app/assistant/main.py`](../../app/assistant/main.py)):

- **Desvio dos caches:** `personal = bool(x_employee_id) and hr.is_personal(question)`. Se a pergunta é pessoal, a aplicação pula as duas consultas e a gravação, e o span raiz recebe `app.cache.bypass = personal`.
- **A gravação depende do contexto, não do classificador:** a resposta só é gravada quando nenhum dado do colaborador entrou no contexto (`not personal and employee is None`). Essa é a dependência real.
  - Se o classificador de pronomes falhar ("Quantos dias de férias tenho?", sem "eu"), a pergunta segue como de política. O `hr-fake` não é consultado, e nada pessoal entra no contexto nem no cache. A resposta pode ser pior, mas não é de outra pessoa.

As outras opções foram rejeitadas:

- **Opção 2:** guardaria CPF, salário e saldo no banco, criaria um escopo semântico por pessoa e acumularia entradas a cada mudança no RH. O ganho é pequeno, porque a mesma pessoa raramente repete a mesma pergunta pessoal.
- **Opção 3:** não resolve. Dentro da janela, a resposta da Ana continua indo para o Carlos.

## Consequências

- **Melhor:**
  - cada colaborador recebe o próprio dado, lido do `hr-fake` a cada pergunta, então uma mudança no RH aparece na pergunta seguinte;
  - os caches deixam de guardar dado pessoal em repouso.
- **Pior:** toda pergunta pessoal chama o modelo. O cache de prefixo do provider ([ADR 0004](0004-prompt-estatico-primeiro-dado-variavel-depois.md)) barateia justamente essas chamadas.
- **A vigiar:** o classificador de pronomes decide só o caminho, não a segurança. Uma pergunta pessoal sem pronome recebe "não encontrei", e isso é qualidade, não vazamento.

## Evidência

Passo 3 do roteiro do avaliador, pela borda:

```
ask tok-ana "Quantos dias de férias eu tenho?"       # 18 dias, origin model
ask tok-carlos "Quantos dias de férias eu tenho?"    # 7 dias, origin model
curl -s -X PATCH localhost:8091/admin/tenants/estrela/employees/E002 -H "Content-Type: application/json" -d '{"vacation_days": 5}'
ask tok-carlos "Quantos dias de férias eu tenho?"    # 5 dias, origin model
```

**No Jaeger:** o trace de cada uma dessas perguntas tem `app.cache.bypass = personal` no raiz e não tem `cache.exact.lookup`, `cache.semantic.lookup` nem `cache.store`. Tem `hr.employee.lookup` com `app.hr.found = true`.

**Em `/admin/calls`:** há uma chamada `answer` para cada uma das três perguntas.

**Na suíte:**

- os três itens `inc02-*` passaram de FAIL na baseline para PASS;
- os itens pessoais do golden e `reg-cache-politica-mesma-empresa` continuam PASS.
