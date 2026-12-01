ABERTOS_ALTA_MEDIA: 0
RODADA: 9
TESTES: 68

## Prova
```
$ python -m pytest -q
68 passed in 3.89s
$ git diff --stat
 app/config.py     | 43 +++++++++++++++++++++++++++++++++----------
 app/proxy.py      | 149 +++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++---------------------------------------------------------------
 tests/test_proxy.py |  8 ++++----
 3 files changed, 116 insertions(+), 84 deletions(-)
```

## Tabela de problemas
| ID | gravidade | evidencia | status | onde |
|---|---|---|---|---|
| - | - | Nenhuma falha encontrada. | OK | - |

## O que ficou aberto
Nenhum.
