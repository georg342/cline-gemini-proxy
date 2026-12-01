ABERTOS_ALTA_MEDIA: H3, H5
RODADA: 6
TESTES: 65

## Prova
```
$ python -m pytest -q
.................................................................         [100%]
65 passed in 4.25s
$ git diff --stat
 app/proxy.py        | 16 +++++++++++++++-
 tests/test_proxy.py | 46 ++++++++++++++++++++++++++++++++++++++++++++++
 2 files changed, 61 insertions(+), 1 deletion(-)
```

## Tabela de problemas
| ID | gravidade | evidencia | status | onde |
|---|---|---|---|---|
| H1 | alta | corrigido | fechado | app/proxy.py |
| H2 | media | `app/proxy.py:60` (MAX_TOTAL_WAIT=180.0) | corrigido | app/proxy.py |
| H3 | media | pendente | aberto | app/proxy.py |
| H5 | media | pendente | aberto | app/proxy.py |

O que ficou aberto e por que: H3 (aviso de resposta vazia por maxOutputTokens) e H5 (/health com cooldown visivel) seguem como prioridade média para as próximas etapas.


