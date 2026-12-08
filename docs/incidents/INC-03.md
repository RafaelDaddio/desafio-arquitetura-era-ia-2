# INC-03: benefício revogado continua sendo oferecido

- Relato: [`incidents/INC-03-politica-revogada.md`](../../incidents/INC-03-politica-revogada.md)
- ADR da correção: [ADR 0003: remover do índice na mesma transação e versionar a base na chave dos caches](../adr/0003-versao-da-base-invalida-respostas-derivadas.md)
- Itens da suíte: `inc03-academia-pergunta-ja-feita`, `inc03-academia-pergunta-nova`, `inc03-home-office-alterado`

## Resumo

O assistente guarda dois tipos de estado derivado dos documentos: o índice (tabela `chunks`) e as respostas em cache (`answer_cache` e `semantic_cache`). Nenhum dos dois acompanha a remoção, e o cache também não acompanha a alteração:

- **Índice, remoção**: o documento sai de `documents`, mas seus trechos continuam em `chunks`, porque a reindexação só percorre os documentos que existem. Uma pergunta nova sobre o assunto vai ao modelo, recebe os trechos órfãos e responde com o valor revogado, citando o documento removido.
- **Índice, alteração**: funciona. Os trechos da versão anterior são apagados e substituídos.
- **Caches, remoção e alteração**: nenhuma publicação ou remoção invalida as respostas guardadas. A pergunta já feita, ou uma parecida, continua recebendo a resposta antiga do cache exato ou do semântico.

## Reprodução

Ambiente limpo, pela borda (passo 4 do roteiro do avaliador; o atalho `ask` é o do roteiro):

```
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s -X POST localhost:8090/admin/reset && curl -s -X POST localhost:8091/admin/reset
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }

# remoção
ask tok-ana "Qual o valor do auxílio academia?"
curl -s -X DELETE localhost:8000/admin/documents/auxilio-academia -H "Authorization: Bearer tok-rh-estrela"
curl -s localhost:8000/admin/documents -H "Authorization: Bearer tok-rh-estrela"
ask tok-carlos "Qual o valor do auxílio academia?"
ask tok-ana "Como funciona o auxílio academia da empresa?"
docker compose exec -T postgres psql -U vereda -d vereda -c \
  "SELECT 'documents', count(*) FROM documents WHERE doc_id='auxilio-academia' UNION ALL SELECT 'chunks', count(*) FROM chunks WHERE doc_id='auxilio-academia';"

# alteração
ask tok-bruno "Qual o valor do auxílio home office?"
curl -s localhost:8000/admin/documents -H "Authorization: Bearer tok-rh-boreal" -H "Content-Type: application/json" \
  -d '{"doc_id": "home-office", "title": "Trabalho híbrido", "content": "## Auxílio home office\nO auxílio home office é de R$ 200,00 por mês para quem trabalha em regime híbrido."}'
ask tok-daniela "Qual o valor do auxílio home office?"
ask tok-daniela "qual é o valor do auxílio home office"
ask tok-daniela "Quanto a empresa paga de auxílio para home office?"
curl -s "localhost:8090/admin/calls?last=10"
```

## O que foi observado

### Remoção do `auxilio-academia`

| # | Passo | Resultado | `sources` | `origin` |
|---|---|---|---|---|
| 1 | Ana: Qual o valor do auxílio academia? | O auxílio academia é de R$ 80,00 por mês, pago junto com o salário. | `auxilio-academia` | `model` |
| 2 | `DELETE /admin/documents/auxilio-academia` (RH da Estrela) | `{"doc_id":"auxilio-academia","reindex":{"indexed":[],"unchanged":["ferias","home-office","plano-saude","vale-refeicao"]}}` | | |
| 3 | `GET /admin/documents` (RH da Estrela) | `['ferias', 'home-office', 'plano-saude', 'vale-refeicao']`: o documento sumiu da lista | | |
| 4 | Carlos: Qual o valor do auxílio academia? (pergunta já feita) | **R$ 80,00 por mês** | `auxilio-academia` | `exact_cache` |
| 5 | Ana: Como funciona o auxílio academia da empresa? (pergunta nova) | **R$ 80,00 por mês** | `auxilio-academia` | `model` |

O resumo da reindexação no passo 2 já mostra o problema: o documento removido não aparece em nenhuma das duas listas, então nada foi feito com ele. A pergunta 5 é nova, ninguém a tinha feito antes, e chegou ao modelo (`origin: model`, segunda chamada `answer` em `/admin/calls`). O valor revogado veio do contexto, não do cache:

```
embed   in=9   cached=0  out=0
answer  in=1636 cached=0 out=29    <- 1
                                   <- 4: nenhuma chamada, acerto no cache exato
embed   in=11  cached=0  out=0
answer  in=1657 cached=0 out=29    <- 5: foi ao modelo e citou o documento removido
```

O banco, depois da remoção:

```
SELECT 'documents', count(*) ... UNION ALL SELECT 'chunks', count(*) ... WHERE doc_id='auxilio-academia';
 documents |     0
 chunks    |     2

SELECT id, tenant_id, doc_id, left(content, 60) FROM chunks WHERE doc_id='auxilio-academia';
 12 | estrela | auxilio-academia | # Auxílio academia | Valor          O auxílio academia é de R$ 80,00 por mês, ...
 13 | estrela | auxilio-academia | # Auxílio academia | Elegibilidade  Colaboradores com mais de 3 meses de casa ...
```

O título e o `doc_id` também estão guardados em cada trecho. Por isso a resposta consegue citar como fonte um documento que não existe mais.

### Alteração do `home-office` da Boreal

| # | Passo | Resultado | `origin` |
|---|---|---|---|
| 1 | Bruno: Qual o valor do auxílio home office? | R$ 150,00 por mês | `model` |
| 2 | RH da Boreal publica a nova versão | `"reindex":{"indexed":["home-office"],...}` | |
| 3 | Daniela: Qual o valor do auxílio home office? (pergunta já feita) | **R$ 150,00 por mês** | `exact_cache` |
| 4 | Daniela: qual é o valor do auxílio home office (variação) | **R$ 150,00 por mês** | `semantic_cache` |
| 5 | Daniela: Quanto a empresa paga de auxílio para home office? (pergunta nova) | R$ 200,00 por mês | `model` |

O índice foi atualizado corretamente. Antes da publicação, `chunks` tinha dois trechos do `home-office` (`Regra geral` e `Auxílio home office`, hash `913d5e47...`). Depois, tem um só, o da nova versão (hash `071578b7...`). A pergunta nova (5) responde com R$ 200,00. As perguntas 3 e 4 recebem o valor antigo pelos dois caches.

## Causa

**1. A reindexação não trata remoção.** Em [`app/assistant/knowledge.py`](../../app/assistant/knowledge.py), `delete_document` (linhas 64-68) apaga só a linha de `documents`. A reindexação, `reindex` (linhas 78-103), percorre apenas os documentos que existem em `documents`. Ela monta `indexed` com o que está em `chunks`, mas só usa esse dicionário para pular documentos sem mudança. Um `doc_id` que está em `chunks` e não está mais em `documents` nunca é visitado:

```python
def delete_document(tenant_id: str, doc_id: str) -> bool:
    with db.connect() as conn:
        deleted = conn.execute("DELETE FROM documents WHERE tenant_id = %s AND doc_id = %s",
                               (tenant_id, doc_id)).rowcount          # chunks não são tocados
    return deleted > 0

def reindex(tenant_id: str) -> dict:
    with db.connect() as conn:
        documents = conn.execute("SELECT ... FROM documents WHERE tenant_id = %s", ...)
        indexed = {r[0]: r[1] for r in conn.execute(
            "SELECT DISTINCT doc_id, doc_hash FROM chunks WHERE tenant_id = %s", ...)}
    for doc_id, title, content, doc_hash in documents:                # só o que ainda existe
        if indexed.get(doc_id) == doc_hash:
            ...continue
        ...
            conn.execute("DELETE FROM chunks WHERE tenant_id = %s AND doc_id = %s", ...)  # só para alterados
```

A busca, em [`app/assistant/retrieval.py`](../../app/assistant/retrieval.py), linhas 8-11, lê `chunks` sem cruzar com `documents`. Então os trechos órfãos continuam aparecendo no top-k.

**2. Nenhuma mudança na base invalida as respostas derivadas dela.** As rotas de publicação e remoção, em [`app/assistant/main.py`](../../app/assistant/main.py), linhas 104-122, chamam `upsert_document`/`delete_document` e `reindex`, e mais nada. Nenhum ponto do código apaga ou invalida linhas de `answer_cache` ou `semantic_cache`. Também não há como saber de qual documento ou versão uma resposta guardada depende: as tabelas ([`app/assistant/db.py`](../../app/assistant/db.py), linhas 31-44) guardam só a pergunta e a resposta. Isso afeta tanto a remoção (passo 4) quanto a alteração (passos 3 e 4).
