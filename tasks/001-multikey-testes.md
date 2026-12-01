cwd: /data/data/com.termux/files/home/www/cline-gemini-proxy
rounds: 2
O multi-chave esta pela metade. JA EXISTE: app/config.py com `api_keys` + `resolved_api_keys()` + toml; `State.key_cooldown: dict[tuple[str,str], float]` e `State.chaves_invalidas: set[str]` (app/proxy.py:139-140); `_generate(..., api_key: str | None = None)` (proxy.py:684-694). FALTA o principal: `call_gemini` ainda usa `config.resolved_api_key()` (proxy.py:796) e NUNCA escreve em `key_cooldown`.

Implemente, em app/proxy.py, nesta ordem, rodando `python -m pytest -q` (hoje: 68 passed) entre os passos:
1. Em `call_gemini`, trocar a checagem de proxy.py:796 por `chaves = config.resolved_api_keys()`; se vazia, devolver 401 como hoje.
2. Laço aninhado: para cada tentativa -> para cada modelo (pulando `state.retirados`) -> para cada `chave` em `chaves` (pulando `chave in state.chaves_invalidas` e par `(model, chave)` em `state.key_cooldown`).
3. Chamar `_generate(client, config, model, payload, stream, api_key=chave)`.
4. 429: `state.key_cooldown[(model, chave)] = time.monotonic() + (delay or fallback_wait)`, registrar `retry_after`, e seguir para a proxima chave sem dormir. Manter `state.cooldown[model]` como hoje (modelo inteiro esgotado).
5. 401/403: `state.chaves_invalidas.add(chave)` e tentar a proxima chave; se TODAS as chaves estiverem invalidas, devolver 401 com a mensagem do upstream.
6. 404, 400 e 5xx: comportamento atual (404 retira o modelo; 400 rotaciona; 5xx proximo modelo).
7. Log: identifique a chave por posicao (`#1`, `#2`), nunca o valor.
8. `/health`: `keys_in_cooldown` deve ser montado a partir de `state.key_cooldown` (modelo + chave mascarada).

TESTES novos em tests/test_proxy.py (sem chave real; use `"chave-1"`, `"chave-2"` e config.api_keys):
- `test_429_na_chave_1_atende_pela_chave_2`: fake _generate devolve 429 quando `api_key == "chave-1"` e 200 com `"chave-2"` -> 200 na MESMA requisicao, sem chamar `_wait`.
- `test_401_descarta_a_chave_e_usa_a_proxima`.
- `test_todas_as_chaves_invalidas_devolve_401`.
- `test_cooldown_por_modelo_e_chave`: 429 no par (m1, chave-1) nao bloqueia (m2, chave-1).
- `test_health_mascara_as_chaves`: `/health` nao expoe a chave inteira.

README: secao curta de configuracao com `api_keys = [...]` e `GEMINI_API_KEYS`. Nao mexa em ../cline-proxy-site; nao rode o proxy nem o cline; nao use pkill.

No fim escreva RELATORIO-LOOP.md comecando EXATAMENTE com:
ABERTOS_ALTA_MEDIA: <0 ou lista>
RODADA: 10
TESTES: <numero real>
e as secoes ## Prova (saida LITERAL de `python -m pytest -q` e `git diff --stat`), ## Tabela de problemas e ## O que ficou aberto. PROIBIDO declarar corrigido o que nao esta no arquivo.
