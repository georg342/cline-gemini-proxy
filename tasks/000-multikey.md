cwd: /data/data/com.termux/files/home/www/cline-gemini-proxy
rounds: 2
Trabalhe no cline-gemini-proxy (cwd). Leia app/proxy.py, app/config.py e RELATORIO-LOOP.md antes de mexer.

TAREFA: implementar ROTACAO POR MULTIPLAS CHAVES do Gemini (contas diferentes), de forma incremental e verificavel. Uma parte por vez, rodando `python -m pytest -q` (hoje: 68 passed) antes de seguir.

1. app/config.py: `api_keys: list[str]` mantendo `api_key` para compatibilidade; `resolved_api_keys() -> list[str]` = config.api_keys limpas, senao GEMINI_API_KEYS (separado por virgula), senao [api_key], senao [GEMINI_API_KEY]; `resolved_api_key()` devolve a primeira. Gravar/ler `api_keys` no toml.
2. State (app/proxy.py): `key_cooldown: dict[tuple[str,str], float]` indexado por (modelo, chave) e `chaves_invalidas: set[str]`.
3. call_gemini: laco aninhado tentativa -> modelo (pula retirados) -> chave (pula chaves_invalidas e pares em key_cooldown). 429 marca key_cooldown[(modelo, chave)] com o retryDelay (ou retry_wait) e segue para a proxima chave sem dormir. 401/403 descarta a chave e tenta a proxima; se todas invalidas, devolve 401. 404 continua retirando o modelo. 400 e 5xx mantem o comportamento atual. No log identifique a chave pela posicao (#1, #2), nunca o valor.
4. IMPORTANTE: para nao quebrar os 68 testes, `_generate` ganha `api_key: str | None = None` (keyword, default None) caindo em `config.resolved_api_key()`; os fake_generate existentes chamam 5 posicionais.
5. /health: adicione `keys` (mascaradas, ex.: "AQ.Ab8...29g") e `keys_in_cooldown`.
6. app/discovery.py: usar resolved_api_keys()[0].
7. README: secao de configuracao com api_keys e GEMINI_API_KEYS.

TESTES (sem chave real; use "chave-1"/"chave-2"): 429 na chave 1 atendido pela chave 2 na MESMA requisicao sem espera; 401 descarta a chave e usa a proxima; todas invalidas devolve 401; cooldown por (modelo, chave) nao bloqueia outro modelo; /health mascara as chaves.

No fim escreva/atualize RELATORIO-LOOP.md comecando EXATAMENTE com:
ABERTOS_ALTA_MEDIA: <0 ou lista>
RODADA: <numero>
TESTES: <numero real>
e as secoes ## Prova (saida LITERAL de pytest e git diff --stat), ## Tabela de problemas e ## O que ficou aberto. PROIBIDO dizer corrigido o que nao esta no arquivo. Estilo do projeto (pt-BR, docstrings sem acento). Nao rode o proxy nem o cline; nao use pkill; nao mexa em ../cline-proxy-site.
