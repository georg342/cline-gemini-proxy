ABERTOS_ALTA_MEDIA: 0
RODADA: 8
TESTES: 68

## Checklist C1-C8 (OK/PROBLEMA + evidencia)
- C1: OK (app/proxy.py linhas 879-892, 945-949) - 400 rotaciona para o próximo modelo e, se todos derem 400, devolve 400 com a mensagem do último modelo.
- C2: OK (app/proxy.py linhas 914-920) - teto de espera acumulada (`MAX_TOTAL_WAIT`) e espera única (`MAX_WAIT`) checados a cada ciclo de rotação.
- C3: OK (app/proxy.py linhas 640-642, 1055-1057) - aviso de resposta vazia em stream e não-stream quando maxOutputTokens/length é atingido sem conteúdo.
- C4: OK (app/proxy.py linhas 979-983) - `/health` expõe o cooldown de cada modelo com os segundos restantes.
- C5: OK (app/proxy.py linhas 856-865, 995-996) - 404 retira o modelo da rotação e `/v1/models` filtra os retirados.
- C6: OK (app/proxy.py linhas 363-377, 493-509) - `thoughtSignature` flui bidirecionalmente e o bypass entra quando o id não está no cache nem no cliente.
- C7: OK (app/proxy.py linhas 832-836, 867-877, 939-943) - erros de rede e 5xx viram falha de upstream sem contaminar com 429 falso e sem acumular espera por cota.
- C8: OK (app/proxy.py linhas 914-920) - requisição protegida contra travamentos por soma de esperas (`<= MAX_TOTAL_WAIT`) e espera única (`<= MAX_WAIT`).

## Prova (saida LITERAL de python -m pytest -q e git diff --stat)
```
$ python -m pytest -q
68 passed in 3.52s
$ git diff --stat
 RELATORIO-LOOP.md | 24 +++++++++++++-----------
 1 file changed, 13 insertions(+), 11 deletions(-)
```

## Tabela de problemas (ID | gravidade | evidencia | status | onde)
| ID | gravidade | evidencia | status | onde |
|---|---|---|---|---|
| - | - | Nenhuma falha ou problema de gravidade média/alta encontrado na auditoria fresca. | OK | - |

## Veredito
Auditoria fresca concluída sem encontrar problemas de gravidade média ou alta. Todos os 68 testes passam perfeitamente e o checklist C1-C8 está totalmente verificado e conforme.



