"""TUI de fallback sem Textual: rich para saída, prompt_toolkit para entrada.

Usada quando o Textual não roda (terminal simples, sem dependência) ou quando
se pede explicitamente `python -m app --tui rich`.
"""

from __future__ import annotations

import asyncio
from typing import Callable

import httpx
from prompt_toolkit import PromptSession
from prompt_toolkit.completion import WordCompleter
from prompt_toolkit.patch_stdout import patch_stdout
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from . import config as config_module
from .config import Config
from .discovery import listar_modelos
from .proxy import ProxyServer, State, new_state

MODELOS_SUGERIDOS = [
    "gemini-3.8-flash",
    "gemini-flash-latest",
    "gemini-flash-lite-latest",
    "gemini-3-flash-preview",
]

AJUDA_MODELOS = "a <modelo> adiciona | r <n> remove | u <n> sobe | d <n> desce | Enter volta"


def _indice(bruto: str, modelos: list[str]) -> int | None:
    try:
        numero = int(bruto)
    except (TypeError, ValueError):
        return None
    return numero - 1 if 0 < numero <= len(modelos) else None


def aplicar_comando_modelos(models: list[str], comando: str) -> tuple[list[str], str]:
    """Aplica um comando do menu de modelos. Devolve (lista nova, mensagem)."""
    modelos = list(models)
    partes = comando.strip().split(maxsplit=1)
    if not partes:
        return modelos, ""
    acao = partes[0].lower()
    resto = partes[1].strip() if len(partes) > 1 else ""

    if acao in {"a", "add", "+"}:
        if not resto:
            return modelos, "uso: a <modelo>"
        if resto in modelos:
            return modelos, f"{resto} ja esta na lista"
        modelos.append(resto)
        return modelos, f"adicionado: {resto}"

    if acao in {"r", "remove", "-"}:
        if len(modelos) <= 1:
            return modelos, "mantenha pelo menos um modelo"
        indice = _indice(resto, modelos)
        if indice is None:
            return modelos, "uso: r <numero da lista>"
        return modelos, f"removido: {modelos.pop(indice)}"

    if acao in {"u", "up", "d", "down"}:
        indice = _indice(resto, modelos)
        if indice is None:
            return modelos, "uso: u <n> ou d <n>"
        destino = indice - 1 if acao in {"u", "up"} else indice + 1
        if not 0 <= destino < len(modelos):
            return modelos, "posicao fora da lista"
        modelos[indice], modelos[destino] = modelos[destino], modelos[indice]
        return modelos, f"{modelos[destino]} agora na posicao {destino + 1}"

    return modelos, f"comando desconhecido: {acao}"


def mascarar(chave: str) -> str:
    return "****" if chave else "vazio (usa GEMINI_API_KEY)"


def aplicar_selecao(disponiveis: list[str], texto: str) -> list[str] | None:
    """'1,3' -> modelos nas posições 1 e 3. 'todos' -> tudo. Vazio -> None (cancela)."""
    bruto = texto.strip().lower()
    if not bruto:
        return None
    if bruto in {"todos", "all", "*"}:
        return list(disponiveis)
    numeros = sorted({int(parte) for parte in bruto.replace(",", " ").split() if parte.isdigit()})
    return [disponiveis[n - 1] for n in numeros if 0 < n <= len(disponiveis)]


class FallbackTui:
    """Menu sequencial; cada opção é um número."""

    def __init__(
        self,
        state: State | None = None,
        server: ProxyServer | None = None,
        console: Console | None = None,
        entrada: Callable[[str], str] | None = None,
    ) -> None:
        self.state = state if state is not None else new_state()
        self.server = server or ProxyServer(self.state)
        self.console = console or Console()
        self._entrada = entrada
        self.session: PromptSession[str] | None = None
        if entrada is None:
            self.session = PromptSession(
                completer=WordCompleter(
                    [*MODELOS_SUGERIDOS, "a", "r", "u", "d", "sair"], ignore_case=True
                )
            )

    # ------------------------------------------------------------------ #
    # entrada e loop principal
    # ------------------------------------------------------------------ #

    def _ler(self, texto: str) -> str:
        if self._entrada is not None:
            return self._entrada(texto)
        assert self.session is not None
        with patch_stdout():
            return self.session.prompt(texto)

    def run(self) -> int:
        self.state.log.subscribe(self._logar)
        self._cabecalho()
        try:
            while True:
                self._menu()
                opcao = self._ler("opcao> ").strip().lower()
                if opcao in {"0", "q", "sair"}:
                    break
                self._executar(opcao)
        except (EOFError, KeyboardInterrupt):
            pass
        finally:
            self.state.log.unsubscribe(self._logar)
            if self.server.running:
                self.server.stop()
        return 0

    def _executar(self, opcao: str) -> None:
        acoes: dict[str, Callable[[], None]] = {
            "1": self._iniciar,
            "2": self._parar,
            "3": self._status,
            "4": self._modelos,
            "5": self._configurar,
            "6": self._mostrar_log,
            "7": self._salvar,
            "8": self._descobrir,
        }
        acao = acoes.get(opcao)
        if acao is None:
            self.console.print("[yellow]opcao invalida[/yellow]")
            return
        acao()

    def _cabecalho(self) -> None:
        cfg = self.state.config
        self.console.print(
            Panel.fit(
                f"cline-gemini-proxy | {cfg.base_url()}\n"
                f"modelos: {', '.join(cfg.models)}\n"
                "Cline: OpenAI Compatible, API key 'proxy'",
                title="ready",
            )
        )

    def _menu(self) -> None:
        self.console.print(
            "[bold]1[/bold] iniciar  [bold]2[/bold] parar  [bold]3[/bold] status\n"
            "[bold]4[/bold] modelos  [bold]5[/bold] config  [bold]6[/bold] log  "
            "[bold]7[/bold] salvar\n"
            "[bold]8[/bold] descobrir modelos pela chave  [bold]0[/bold] sair"
        )

    # ------------------------------------------------------------------ #
    # acoes
    # ------------------------------------------------------------------ #

    def _iniciar(self) -> None:
        if self.server.start():
            self.console.print(f"[green]LIGADO[/green] em {self.state.config.base_url()}")

    def _parar(self) -> None:
        self.server.stop()

    def _status(self) -> None:
        cfg = self.state.config
        tabela = Table(show_header=False, box=None)
        tabela.add_row("proxy", "LIGADO" if self.server.running else "parado")
        tabela.add_row("base url", cfg.base_url())
        tabela.add_row("porta", str(cfg.port))
        tabela.add_row("modelos", " -> ".join(cfg.models))
        tabela.add_row("espera final", f"{cfg.retry_wait:g}s")
        tabela.add_row("tentativas", str(cfg.max_attempts))
        tabela.add_row("api key", mascarar(cfg.resolved_api_key()))
        self.console.print(tabela)


    # ------------------------------------------------------------------ #
    # modelos
    # ------------------------------------------------------------------ #

    def _tabela_modelos(self) -> None:
        tabela = Table(box=None, show_header=True, header_style="bold")
        tabela.add_column("#", width=3)
        tabela.add_column("modelo")
        for posicao, modelo in enumerate(self.state.config.models, start=1):
            marca = "  (preferido)" if posicao == 1 else ""
            tabela.add_row(str(posicao), f"{modelo}{marca}")
        self.console.print(tabela)

    def _com_modelos(self, modelos: list[str]) -> Config:
        atual = self.state.config
        return Config(
            models=list(modelos),
            port=atual.port,
            retry_wait=atual.retry_wait,
            max_attempts=atual.max_attempts,
            api_key=atual.api_key,
            upstream=atual.upstream,
        ).clean()

    def _modelos(self) -> None:
        alterou = False
        while True:
            self._tabela_modelos()
            self.console.print(f"[dim]{AJUDA_MODELOS}[/dim]")
            comando = self._ler("modelo> ")
            if not comando.strip():
                break
            modelos, mensagem = aplicar_comando_modelos(self.state.config.models, comando)
            if modelos != self.state.config.models:
                self.state.config = self._com_modelos(modelos)
                alterou = True
            if mensagem:
                self.console.print(mensagem)
        if alterou:
            self._salvar()

    # ------------------------------------------------------------------ #
    # configuração e log
    # ------------------------------------------------------------------ #

    def _numero(self, rotulo: str, atual: float, inteiro: bool) -> float | int:
        bruto = self._ler(f"{rotulo} [{atual:g}]: ").strip().replace(",", ".")
        if not bruto:
            return atual
        try:
            return int(bruto) if inteiro else float(bruto)
        except ValueError:
            self.console.print("[yellow]valor invalido, mantido o anterior[/yellow]")
            return atual

    def _configurar(self) -> None:
        cfg = self.state.config
        self.console.print("[bold]Configurar[/bold] (Enter mantem o valor atual)")
        porta = self._numero("porta do proxy", cfg.port, True)
        espera = self._numero("espera final (s)", cfg.retry_wait, False)
        tentativas = self._numero("tentativas por modelo", cfg.max_attempts, True)
        chave = self._ler(f"api key [{mascarar(cfg.api_key)}]: ").strip()
        self.state.config = Config(
            models=list(cfg.models),
            port=int(porta),
            retry_wait=float(espera),
            max_attempts=int(tentativas),
            api_key=chave or cfg.api_key,
            upstream=cfg.upstream,
        ).clean()
        if self.server.running and int(porta) != cfg.port:
            self.console.print("[yellow]reinicie o proxy para usar a porta nova[/yellow]")
        self._salvar()

    def _salvar(self) -> None:
        try:
            caminho = config_module.save(self.state.config)
        except OSError as exc:
            self.console.print(f"[red]falha ao salvar: {exc}[/red]")
            return
        self.console.print(f"[green]salvo[/green] em {caminho}")

    def _descobrir(self) -> None:
        cfg = self.state.config
        chave = (
            self._ler(f"api key para descobrir [{mascarar(cfg.resolved_api_key())}]: ").strip()
            or cfg.resolved_api_key()
        )
        if not chave:
            self.console.print("[yellow]sem chave: nada a descobrir[/yellow]")
            return
        self.console.print("consultando a API do Gemini...")
        try:
            disponiveis = asyncio.run(listar_modelos(chave, cfg.upstream))
        except (httpx.HTTPError, ValueError) as exc:
            self.console.print(f"[red]falha: {exc}[/red]")
            return
        if not disponiveis:
            self.console.print("[yellow]nenhum modelo com generateContent nessa chave[/yellow]")
            return

        tabela = Table(box=None, header_style="bold")
        tabela.add_column("#", width=4)
        tabela.add_column("modelo")
        for posicao, modelo in enumerate(disponiveis, start=1):
            tabela.add_row(str(posicao), modelo)
        self.console.print(tabela)

        escolha = self._ler("quais usar? ex: 1,3 (Enter cancela, 'todos' = lista toda): ")
        escolhidos = aplicar_selecao(disponiveis, escolha)
        if escolhidos is None:
            self.console.print("cancelado")
            return
        if not escolhidos:
            self.console.print("[yellow]nada selecionado, lista mantida[/yellow]")
            return
        self.state.config = Config(
            models=escolhidos,
            port=cfg.port,
            retry_wait=cfg.retry_wait,
            max_attempts=cfg.max_attempts,
            api_key=cfg.api_key or chave,
            upstream=cfg.upstream,
        ).clean()
        self.console.print(f"rotacao: {' -> '.join(self.state.config.models)}")
        self._salvar()

    def _mostrar_log(self) -> None:
        linhas = self.state.log.lines()[-30:]
        if not linhas:
            self.console.print("[dim]log vazio[/dim]")
            return
        for linha in linhas:
            self.console.print(linha, markup=False, highlight=False)

    def _logar(self, linha: str) -> None:
        self.console.print(linha, markup=False, highlight=False)

