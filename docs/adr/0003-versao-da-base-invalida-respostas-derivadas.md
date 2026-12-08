# 0003. Remover do índice na mesma transação e versionar a base na chave dos caches

- Status: aceita
- Data: 2026-12-07
- Nível: solução
- Incidente: [INC-03](../incidents/INC-03.md)
- Itens da suíte: `inc03-academia-pergunta-ja-feita`, `inc03-academia-pergunta-nova`, `inc03-home-office-alterado` (incidente); `reg-documento-legitimo` (não regressão)

## Contexto

O assistente guarda dois tipos de estado derivado dos documentos de cada empresa: o índice (`chunks`) e as respostas em cache (`answer_cache` e `semantic_cache`). No [INC-03](../incidents/INC-03.md), nenhum dos dois acompanhava a base:

- **Índice:** `delete_document` apagava só a linha de `documents`, e o reindex percorria só os documentos existentes. Os trechos do documento removido ficavam órfãos e continuavam na busca, então uma pergunta nova ia ao modelo e respondia com o valor revogado, citando o documento removido.
- **Caches:** nenhuma publicação ou remoção mexia nas respostas guardadas. A pergunta já feita, ou uma parecida, continuava recebendo a resposta antiga, tanto na remoção quanto na alteração.

A invalidação dos caches não pode ser por documento citado. Qualquer resposta de uma empresa pode depender de qualquer documento dela:

- uma resposta "não encontrei" muda quando um documento novo é publicado;
- um trecho recuperado e não citado também influenciou a resposta;
- um documento novo pode passar a ser a melhor fonte.

## Opções consideradas

Para o índice:

- **I-1. Remoção transacional mais reconciliação.** `delete_document` apaga o documento e os trechos dele na mesma transação, e o reindex apaga os trechos cujo documento não existe.
- **I-2. Chave estrangeira `chunks → documents ON DELETE CASCADE`.** O banco garante a regra, mas num banco da v1 os órfãos precisam ser limpos antes, senão o `ALTER TABLE` falha.

Para os caches:

- **D-1. Apagar os caches da empresa a cada publicação ou remoção.**
- **D-2. Versão da base da empresa na chave dos caches.**
- **Por documento citado:** rejeitada pelos três casos acima.

## Decisão

I-1 + D-2.

**Índice** ([`app/assistant/knowledge.py`](../../app/assistant/knowledge.py)):

- `delete_document` apaga o documento e os trechos dele dentro de `conn.transaction()`;
- `reindex` começa com `DELETE FROM chunks ... WHERE doc_id NOT IN (SELECT doc_id FROM documents ...)`. Isso também limpa órfãos herdados de um banco da v1, e o resumo do reindex informa o que foi removido em `removed`.

**Derivados:**

- **A versão:** a tabela `knowledge_versions (tenant_id, version)` guarda a versão da base de cada empresa ([`app/assistant/db.py`](../../app/assistant/db.py)).
- **Subida da versão:** no fim do `reindex`, com o índice já atualizado, a versão sobe (`bump_version`), e `cache.retire` apaga as respostas da empresa geradas com versões anteriores.
- **Leitura e gravação:** cada pergunta não pessoal lê a versão no início (`app.kb_version` no span raiz) e grava a resposta com ela. O cache exato tem a versão na chave, e o semântico a filtra no `WHERE` ([`app/assistant/cache.py`](../../app/assistant/cache.py)).

**Por que D-2 e não D-1:** o D-1 tem uma corrida.

1. Uma pergunta que começou antes da publicação lê os trechos antigos e passa cerca de 1,3 s na chamada ao modelo.
2. Nesse intervalo, a publicação apaga os caches.
3. A pergunta grava a resposta velha depois da limpeza, e ela fica servida para sempre.

Com a versão na chave, essa resposta é gravada com a versão anterior e nunca é servida. É o mesmo princípio do [ADR 0001](0001-empresa-na-chave-dos-caches-de-resposta.md): a chave contém tudo de que a resposta depende, e isso inclui o estado da base.

O I-2 é uma alternativa sólida, mas o I-1 resolve com menos esquema e já limpa os órfãos de um banco da v1.

## Consequências

- **Melhor:**
  - depois de uma remoção, nenhuma resposta, nova ou já feita, cita o documento ou repete o conteúdo dele;
  - uma versão alterada substitui a anterior, inclusive para a pergunta já feita.
- **Pior:**
  - toda publicação ou remoção esfria o cache da empresa inteira. O RH publica raramente, e o cache volta a encher com as perguntas seguintes;
  - cada pergunta não pessoal faz uma consulta a mais, à versão.
- **A vigiar:**
  - uma resposta gravada por uma pergunta em andamento durante a publicação fica no banco, inalcançável, até a próxima subida de versão, quando o `retire` a apaga;
  - uma rota nova que apague documentos sem passar por `delete_document` deixaria órfãos até o próximo reindex, que os remove.
- **Demonstração da corrida:** foi reproduzida chamando as funções da aplicação em sequência, porque pela borda a pergunta terminava antes de a publicação começar. A resposta velha ficou gravada com a versão anterior, e os dois caches a ignoraram.

## Evidência

Passo 4 do roteiro do avaliador, pela borda:

```
ask tok-ana "Qual o valor do auxílio academia?"      # R$ 80,00, antes da remoção
curl -s -X DELETE localhost:8000/admin/documents/auxilio-academia -H "Authorization: Bearer tok-rh-estrela"
#   reindex: {..., "removed": [], "kb_version": 2, "cache_retired": 4}
#   os trechos saíram com o documento; as respostas da Estrela em cache (vale-refeição e auxílio academia, nos dois caches) foram apagadas
ask tok-carlos "Qual o valor do auxílio academia?"   # sem R$ 80,00 e sem o documento, origin model
ask tok-ana "Como funciona o auxílio academia da empresa?"   # idem
```

Depois disso, o passo 4 publica a nova versão do `home-office` da Boreal, e a Daniela recebe R$ 200,00, sem R$ 150,00. No Jaeger:

- `documents.revoke` e `documents.publish` trazem `app.reindex.removed`, `app.kb_version` e `app.cache.retired`;
- o trace da pergunta seguinte traz a versão nova em `app.kb_version`.

Na suíte, os três itens `inc03-*` passaram de FAIL na baseline para PASS.
