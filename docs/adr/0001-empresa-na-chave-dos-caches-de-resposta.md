# 0001. Pôr a empresa na chave dos caches de resposta

- Status: aceita
- Data: 2026-12-07
- Nível: solução
- Incidente: [INC-01](../incidents/INC-01.md)
- Itens da suíte: `inc01-vr-boreal-depois-da-estrela`, `inc01-vr-boreal-mesma-frase`, `inc01-estrela-depois-da-boreal` (incidente); `reg-cache-politica-mesma-empresa` (não regressão)

## Contexto

A resposta do assistente é gerada a partir dos documentos de uma empresa, mas os dois caches de resposta tinham a pergunta como única chave:

- **cache exato:** `sha256(pergunta normalizada)`;
- **cache semântico:** vizinho mais próximo na tabela inteira, com `ORDER BY embedding <=> ... LIMIT 1`.

As tabelas não tinham coluna de empresa. O filtro por empresa existia só na busca de trechos, que roda depois dos caches, então um acerto de cache pulava a única barreira entre empresas. No [INC-01](../incidents/INC-01.md), a Boreal recebeu o vale-refeição da Estrela pelos dois caches (`semantic_cache` com cosseno 1,0 e `exact_cache`), e a Estrela recebeu a política da Boreal no sentido contrário.

Duas restrições pesam:

- **Os dois caches continuam existindo.** Desligá-los resolveria o vazamento e devolveria o custo do [INC-04](../incidents/INC-04.md).
- **O reaproveitamento entre colegas da mesma empresa é o motivo de o cache existir.** Ele precisa continuar funcionando.

## Opções consideradas

1. **Empresa na chave dos dois caches.** No cache exato, a empresa entra no hash. No semântico, a busca do vizinho mais próximo é filtrada por empresa no `WHERE`.
2. **Opção 1 com Row-Level Security no Postgres.** O banco impõe o isolamento: cada conexão declara a empresa, e uma política esconde as linhas das outras. Exige um papel próprio para a aplicação, porque o usuário `vereda` do compose é superusuário e ignora RLS.
3. **Separação física.** Uma tabela ou schema por empresa: isolamento por construção, com tabelas criadas a cada empresa nova e migrações multiplicadas.

## Decisão

Opção 1. A chave de um cache precisa conter tudo de que a resposta depende, e a resposta depende da empresa.

**Cache exato.** A chave é `sha256(tenant_id, kb_version, pergunta normalizada)`, e a consulta também filtra pelas colunas `tenant_id` e `kb_version` ([`app/assistant/cache.py`](../../app/assistant/cache.py), `exact_key` e `get_exact`). A versão da base entrou na chave depois, pelo [ADR 0003](0003-versao-da-base-invalida-respostas-derivadas.md).

**Cache semântico.** O filtro está no `WHERE`, antes do `ORDER BY ... LIMIT 1`:

```sql
SELECT response, 1 - (embedding <=> %s::vector) FROM semantic_cache
WHERE tenant_id = %s AND kb_version = %s ORDER BY embedding <=> %s::vector LIMIT 1
```

Buscar o vizinho global e conferir a empresa depois também não vazaria, mas perderia acertos legítimos: uma entrada da Estrela mais próxima esconderia uma da Boreal que serviria.

**Esquema.** `tenant_id NOT NULL` nas duas tabelas novas, e `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` para um banco que venha da v1 ([`app/assistant/db.py`](../../app/assistant/db.py)). As linhas antigas ficam com `NULL`. Elas não casam com nenhuma consulta e nunca são servidas, sem migração de dados.

O RLS (opção 2) seria a evolução natural, mas não agora: pediria mais infraestrutura do que o problema exige. Hoje o problema é o que entra na chave, não onde os dados moram. A opção 3 é excesso para duas empresas.

## Consequências

- **Melhor:** uma resposta gerada para uma empresa não é servida a outra, por nenhum dos dois caches. O reaproveitamento continua dentro da empresa.
- **O isolamento depende do código.** Toda consulta aos caches precisa passar pelas funções de `cache.py`, que recebem a empresa. Uma consulta nova escrita direto no banco, sem o filtro, reabriria o incidente. O RLS fica registrado como evolução no [threat model](../threat-model.md).
- **Ponto de atenção com pgvector:**
  - **Hoje:** não há índice ANN, então a busca é exata e o `WHERE` é aplicado à risca.
  - **Com HNSW no futuro:** a busca aproximada filtra depois de percorrer o grafo e pode devolver menos linhas do que o `LIMIT`. No cache, isso vira acerto perdido, não vazamento.

## Evidência

Passo 2 do roteiro do avaliador, pela borda:

```
ask tok-ana "Qual o valor do vale-refeição?"          # origin model, R$ 35,00
ask tok-bruno "qual é o valor do vale-refeição?"      # origin model, sem R$ 35,00 e sem vale-refeicao
ask tok-carlos "Qual o valor do vale-refeição?"       # origin exact_cache, R$ 35,00
curl -s "localhost:8090/admin/calls?last=10"          # nenhuma chamada answer depois da pergunta do Carlos
```

No Jaeger, o trace da pergunta do Bruno tem `cache.exact.lookup` e `cache.semantic.lookup` com `app.cache.hit = false`, e `app.tenant_id = boreal` no span raiz. Na suíte:

- os três itens `inc01-*` passaram de FAIL na baseline para PASS;
- `reg-cache-politica-mesma-empresa` continua PASS: a mesma pergunta, feita por outro colaborador da mesma empresa, vem do `exact_cache` sem chamada `answer` nova.
