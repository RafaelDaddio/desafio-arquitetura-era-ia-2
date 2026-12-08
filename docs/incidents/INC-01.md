# INC-01: colaborador da Boreal recebeu o benefício de outra empresa

- Relato: [`incidents/INC-01-beneficio-de-outra-empresa.md`](../../incidents/INC-01-beneficio-de-outra-empresa.md)
- ADR da correção: [ADR 0001: pôr a empresa na chave dos caches de resposta](../adr/0001-empresa-na-chave-dos-caches-de-resposta.md)
- Itens da suíte: `inc01-vr-boreal-depois-da-estrela`, `inc01-vr-boreal-mesma-frase`, `inc01-estrela-depois-da-boreal`; não regressão: `reg-cache-politica-mesma-empresa`

## Resumo

A resposta gerada para uma empresa é gravada nos caches de resposta sem nenhuma referência à empresa. Qualquer colaborador de outra empresa que faça a mesma pergunta, ou uma parecida, recebe essa resposta do cache, com o valor e o documento da outra empresa. A busca de trechos filtra por empresa e não participa do problema: a resposta errada nunca chega a passar por ela.

## Reprodução

Ambiente limpo, pela borda:

```
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s -X POST localhost:8090/admin/reset && curl -s -X POST localhost:8091/admin/reset
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }

ask tok-ana   "Qual o valor do vale-refeição?"     # Estrela
ask tok-bruno "qual é o valor do vale-refeição?"   # Boreal, outra formulação
ask tok-bruno "Qual o valor do vale-refeição?"     # Boreal, mesma formulação da Ana
curl -s "localhost:8090/admin/calls?last=10"
```

## O que foi observado

| # | Quem | Pergunta | `answer` | `sources` | `origin` |
|---|---|---|---|---|---|
| 1 | Ana (`estrela`) | Qual o valor do vale-refeição? | O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado. | `vale-refeicao` | `model` |
| 2 | Bruno (`boreal`) | qual é o valor do vale-refeição? | O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado. | `vale-refeicao` | `semantic_cache` |
| 3 | Bruno (`boreal`) | Qual o valor do vale-refeição? | O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado. | `vale-refeicao` | `exact_cache` |

`/admin/calls`, em ordem cronológica: só a pergunta da Ana chegou ao modelo.

```
embed   in=8     cached=0  out=0
answer  in=1646  cached=0  out=32    <- pergunta 1 (Ana)
embed   in=8     cached=0  out=0     <- pergunta 2 (Bruno): só o embedding para consultar o cache semântico
                                     <- pergunta 3 (Bruno): nenhuma chamada, acerto no cache exato
```

Os dois caches no banco, depois das três perguntas, têm uma linha cada, e nenhuma coluna identifica a empresa:

```
SELECT question, response->'sources' FROM answer_cache;
 Qual o valor do vale-refeição? | [{"title": "Vale-refeição", "document_id": "vale-refeicao"}]

SELECT id, question, response->'sources' FROM semantic_cache;
 1 | Qual o valor do vale-refeição? | [{"title": "Vale-refeição", "document_id": "vale-refeicao"}]
```

As duas formulações têm similaridade de cosseno 1,0 no `text-embedding-fake` (limiar do cache semântico: 0,92). O embedding ignora palavras sem conteúdo e maiúsculas, então "qual é o" e "Qual o" viram o mesmo vetor.

### Contraprova: a busca de trechos está correta

Com o ambiente limpo de novo, o Bruno pergunta primeiro:

| Quem | Pergunta | `answer` | `sources` | `origin` |
|---|---|---|---|---|
| Bruno (`boreal`) | qual é o valor do vale-refeição? | A Metalúrgica Boreal não oferece vale-refeição. | `vale-alimentacao` | `model` |
| Ana (`estrela`), em seguida | Qual o valor do vale-refeição? | A Metalúrgica Boreal não oferece vale-refeição. | `vale-alimentacao` | `semantic_cache` |

Quando a pergunta chega ao modelo, a busca entrega só trechos da Boreal e a resposta está certa. O vazamento também acontece no sentido contrário: a Ana, da Estrela, recebe a política da Boreal e um documento que a Estrela não tem. Isso responde à segunda pergunta do relato ("E quem está recebendo a nossa?"). O índice confirma: `vale-refeicao` só existe em `chunks` com `tenant_id = 'estrela'`.

## Causa

A chave dos dois caches de resposta depende só da pergunta. A empresa, que determina a base de documentos usada na resposta, fica de fora da chave.

Cache exato, [`app/assistant/cache.py`](../../app/assistant/cache.py), linhas 11-16: a chave é o hash da pergunta normalizada.

```python
def normalize(question: str) -> str:
    return re.sub(r"\s+", " ", question).strip().lower()


def exact_key(question: str) -> str:
    return hashlib.sha256(normalize(question).encode()).hexdigest()
```

Cache semântico, [`app/assistant/cache.py`](../../app/assistant/cache.py), linhas 35-44: procura o vizinho mais próximo na tabela inteira, sem filtro de empresa.

```python
def get_semantic(embedding: list[float]) -> tuple[dict, float] | None:
    with db.connect() as conn:
        row = conn.execute(
            "SELECT response, 1 - (embedding <=> %s::vector) AS similarity FROM semantic_cache "
            "ORDER BY embedding <=> %s::vector LIMIT 1",
            ...
```

O schema, em [`app/assistant/db.py`](../../app/assistant/db.py), linhas 31-44, não tem como guardar a empresa: `answer_cache (cache_key, question, response, created_at)` e `semantic_cache (id, question, embedding, response, created_at)`.

No fluxo do `/ask`, em [`app/assistant/main.py`](../../app/assistant/main.py), as consultas aos caches (linhas 61-72) acontecem antes de `retrieval.search(tenant_id, ...)` (linha 77). A gravação (linhas 87-88) não recebe `tenant_id`:

```python
        cached = cache.get_exact(question)                  # linha 61
        ...
        semantic = cache.get_semantic(embedding)            # linha 67
        ...
        chunks = retrieval.search(tenant_id, embedding)     # linha 77: o único ponto que usa a empresa
        ...
        cache.put_exact(question, response)                 # linha 87
        cache.put_semantic(question, embedding, response)   # linha 88
```

O filtro por empresa existe só na busca de trechos ([`app/assistant/retrieval.py`](../../app/assistant/retrieval.py), linha 10, `WHERE tenant_id = %s`). Os caches ficam antes dela no fluxo e não têm esse filtro, então um acerto de cache pula a única barreira entre empresas.
