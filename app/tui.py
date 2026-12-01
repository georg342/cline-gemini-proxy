"""TUI (Textual) para configurar e ligar/desligar o proxy no celular."""

from __future__ import annotations

from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    Footer,
    Input,
    Label,
    ListItem,
    ListView,
    RichLog,
    SelectionList,
    Static,
)

import httpx

from . import config as config_module
from .config import Config
from .discovery import listar_modelos
from .proxy import ProxyServer, State, new_state

CSS = """
Screen { background: $surface; }
#status { height: 1; padding: 0 1; background: $boost; }
#controles { height: 3; }
#controles Button { width: 1fr; margin: 0 1; }
#form { height: auto; max-height: 62%; padding: 0 1; }
#form Label { margin-top: 1; color: $text-muted; }
#linha-modelo { height: 3; }
#linha-modelo Input { width: 1fr; }
#linha-modelo Button { width: 5; margin-left: 1; }
#modelos { height: 5; border: tall $accent; }
#linha-acoes { height: 3; }
#linha-acoes Button { width: 1fr; margin-right: 1; }
#discover { width: 100%; margin-top: 1; }
#save { width: 100%; margin-top: 1; }
#dica { color: $text-muted; height: auto; margin-top: 1; }
#log { height: 1fr; border: tall $accent; }
Footer { background: $boost; }
"""


class ModelosScreen(ModalScreen[list[str] | None]):
    """Checklist dos modelos que a chave enxerga: espaco marca/desmarca."""

    CSS = """
    ModelosScreen { align: center middle; }
    #caixa-modelos {
        width: 96%; max-width: 70; height: 80%;
        border: thick $accent; background: $surface; padding: 0 1;
    }
    #titulo-modelos { color: $text-muted; height: 1; }
    #opcoes { height: 1fr; }
    #acoes-modelos { height: 3; }
    #acoes-modelos Button { width: 1fr; margin-right: 1; }
    """

    BINDINGS = [("escape", "cancelar", "Cancelar")]

    def __init__(self, disponiveis: list[str], selecionados: list[str]) -> None:
        super().__init__()
        self.disponiveis = disponiveis
        self.selecionados = selecionados

    def compose(self) -> ComposeResult:
        with Vertical(id="caixa-modelos"):
            yield Label("Espaco marca/desmarca, Enter aplica", id="titulo-modelos")
            yield SelectionList[str](
                *[(modelo, modelo, modelo in self.selecionados) for modelo in self.disponiveis],
                id="opcoes",
            )
            with Horizontal(id="acoes-modelos"):
                yield Button("Aplicar", id="ok", variant="primary")
                yield Button("Cancelar", id="cancel")

    def action_cancelar(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "ok":
            self.dismiss(list(self.query_one("#opcoes", SelectionList).selected))
            return
        self.dismiss(None)



class ProxyTui(App[None]):
    """Tela unica, vertical, pensada para tela estreita de celular."""

    CSS = CSS
    TITLE = "cline-gemini-proxy"
    BINDINGS = [
        ("s", "salvar", "Salvar"),
        ("i", "iniciar", "Iniciar"),
        ("p", "parar", "Parar"),
        ("d", "descobrir", "Descobrir"),
        ("q", "quit", "Sair"),
    ]

    def __init__(self, state: State | None = None, server: ProxyServer | None = None) -> None:
        super().__init__()
        self.state = state or new_state()
        self.server = server or ProxyServer(self.state)
        self.models: list[str] = list(self.state.config.models)
        self._fechando = False

    def compose(self) -> ComposeResult:
        yield Static(id="status")
        with Horizontal(id="controles"):
            yield Button("Iniciar", id="start", variant="success")
            yield Button("Parar", id="stop", variant="error")
        with VerticalScroll(id="form"):
            yield Button("Descobrir modelos pela chave", id="discover", variant="default")
            yield Label("Modelos (1o = preferido, 429 passa para o proximo)")
            with Horizontal(id="linha-modelo"):
                yield Input(placeholder="gemini-3.8-flash", id="novo")
                yield Button("+", id="add", compact=True)
            yield ListView(id="modelos")
            with Horizontal(id="linha-acoes"):
                yield Button("Subir", id="up", compact=True)
                yield Button("Descer", id="down", compact=True)
                yield Button("Remover", id="remove", compact=True)
            yield Label("Porta do proxy")
            yield Input(id="port", type="integer")
            yield Label("Espera final em segundos (todos os modelos esgotados)")
            yield Input(id="wait", type="number")
            yield Label("Tentativas por modelo")
            yield Input(id="attempts", type="integer")
            yield Label("API key (opcional: senao usa GEMINI_API_KEY)")
            yield Input(id="key", password=True, placeholder="AIza...")
            yield Button("Salvar configuracao", id="save", variant="primary")
            yield Static(id="dica")
        yield RichLog(id="log", wrap=True, markup=False)
        yield Footer()

    def on_mount(self) -> None:
        cfg = self.state.config
        self.query_one("#port", Input).value = str(cfg.port)
        self.query_one("#wait", Input).value = str(cfg.retry_wait)
        self.query_one("#attempts", Input).value = str(cfg.max_attempts)
        self.query_one("#key", Input).value = cfg.api_key
        self._render_modelos()
        self.state.log.subscribe(self._ao_logar)
        for linha in self.state.log.lines():
            self._escrever_log(linha)
        self._atualizar_status()
        self.set_interval(1.0, self._atualizar_status)

    def on_unmount(self) -> None:
        self._fechando = True
        self.state.log.unsubscribe(self._ao_logar)
        if self.server.running:
            self.server.stop()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        acoes = {
            "start": self.action_iniciar,
            "stop": self.action_parar,
            "add": self._adicionar_modelo,
            "remove": self._remover_modelo,
            "up": lambda: self._mover(-1),
            "down": lambda: self._mover(1),
            "discover": self._descobrir,
            "save": self.action_salvar,
        }
        acao = acoes.get(event.button.id or "")
        if acao:
            acao()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "novo":
            self._adicionar_modelo()

    # ------------------------------------------------------------------ #
    # acoes (botoes e atalhos)
    # ------------------------------------------------------------------ #

    def action_salvar(self) -> None:
        self._aplicar(salvar=True)

    def action_iniciar(self) -> None:
        if self._aplicar(salvar=True):
            self.server.start()
            self._atualizar_status()

    def action_parar(self) -> None:
        self.server.stop()
        self._atualizar_status()

    # ------------------------------------------------------------------ #
    # descoberta automática de modelos
    # ------------------------------------------------------------------ #

    def _descobrir(self) -> None:
        self.run_worker(self._buscar_modelos(), name="descobrir", exclusive=True)

    def action_descobrir(self) -> None:
        self._descobrir()

    async def _buscar_modelos(self) -> None:
        chave = self.query_one("#key", Input).value.strip() or self.state.config.resolved_api_key()
        if not chave:
            self.notify("Informe a API key antes de descobrir", severity="warning")
            return
        self.state.log.emit("consultando os modelos disponiveis para a chave...")
        try:
            disponiveis = await listar_modelos(chave, self.state.config.upstream)
        except (httpx.HTTPError, ValueError) as exc:
            self.state.log.emit(f"falha ao descobrir modelos: {exc}")
            self.notify(f"Falha ao descobrir: {exc}", severity="error", timeout=8)
            return
        if not disponiveis:
            self.state.log.emit("nenhum modelo com generateContent para esta chave")
            self.notify("Nenhum modelo utilizavel nessa chave", severity="warning")
            return
        self.state.log.emit(f"{len(disponiveis)} modelos disponiveis")
        escolhidos = await self.push_screen_wait(ModelosScreen(disponiveis, self.models))
        if not escolhidos:
            self.state.log.emit("descoberta cancelada")
            return
        self.models = escolhidos
        self._render_modelos()
        self._aplicar(salvar=True)
        self.state.log.emit(f"rotacao definida: {', '.join(escolhidos)}")

    # ------------------------------------------------------------------ #
    # configuracao
    # ------------------------------------------------------------------ #

    def _ler_numero(self, widget_id: str, padrao: float, inteiro: bool) -> float | int:
        bruto = self.query_one(f"#{widget_id}", Input).value.strip()
        try:
            return int(bruto) if inteiro else float(bruto)
        except ValueError:
            return int(padrao) if inteiro else float(padrao)

    def _aplicar(self, salvar: bool) -> bool:
        anterior = self.state.config
        novo = Config(
            models=list(self.models),
            port=int(self._ler_numero("port", anterior.port, True)),
            retry_wait=float(self._ler_numero("wait", anterior.retry_wait, False)),
            max_attempts=int(self._ler_numero("attempts", anterior.max_attempts, True)),
            api_key=self.query_one("#key", Input).value.strip(),
            upstream=anterior.upstream,
        ).clean()
        self.state.config = novo
        if anterior.port != novo.port and self.server.running:
            self.state.log.emit(f"porta agora e {novo.port}: reinicie o proxy")
            self.notify("Reinicie o proxy para usar a porta nova", timeout=4)
        if salvar:
            try:
                caminho = config_module.save(novo)
            except OSError as exc:
                self.notify(f"Falha ao salvar: {exc}", severity="error")
                return False
            self.state.log.emit(f"config salva em {caminho}")
        self._atualizar_dica()
        self._atualizar_status()
        return True

    # ------------------------------------------------------------------ #
    # lista de modelos
    # ------------------------------------------------------------------ #

    def _render_modelos(self, selecionado: int = 0) -> None:
        lista = self.query_one("#modelos", ListView)
        lista.clear()
        for modelo in self.models:
            lista.append(ListItem(Label(modelo)))
        if self.models:
            lista.index = min(max(selecionado, 0), len(self.models) - 1)
        self._atualizar_dica()

    def _indice(self) -> int:
        return self.query_one("#modelos", ListView).index or 0

    def _adicionar_modelo(self) -> None:
        campo = self.query_one("#novo", Input)
        modelo = campo.value.strip()
        if not modelo:
            self.notify("Digite o nome do modelo", severity="warning")
            return
        if modelo in self.models:
            self.notify("Modelo ja esta na lista", severity="warning")
            return
        self.models.append(modelo)
        campo.value = ""
        self._render_modelos(len(self.models) - 1)
        self._aplicar(salvar=True)

    def _remover_modelo(self) -> None:
        if len(self.models) <= 1:
            self.notify("Mantenha pelo menos um modelo", severity="warning")
            return
        indice = self._indice()
        removido = self.models.pop(indice)
        self._render_modelos(max(indice - 1, 0))
        self._aplicar(salvar=True)
        self.state.log.emit(f"modelo removido: {removido}")

    def _mover(self, passo: int) -> None:
        indice = self._indice()
        alvo = indice + passo
        if not 0 <= alvo < len(self.models):
            return
        self.models[indice], self.models[alvo] = self.models[alvo], self.models[indice]
        self._render_modelos(alvo)
        self._aplicar(salvar=True)

    # ------------------------------------------------------------------ #
    # status e log
    # ------------------------------------------------------------------ #

    def _atualizar_status(self) -> None:
        cfg = self.state.config
        estado = "LIGADO" if self.server.running else "parado"
        porta = cfg.port if not self.server.running else cfg.port
        self.query_one("#status", Static).update(
            f"{estado} | :{porta}/v1 | {len(cfg.models)} modelo(s) | {len(self.models)} na lista"
        )

    def _atualizar_dica(self) -> None:
        url = f"http://127.0.0.1:{self.state.config.port}/v1"
        self.query_one("#dica", Static).update(
            f"Cline: OpenAI Compatible | Base URL {url} | API key: proxy"
        )

    def _ao_logar(self, linha: str) -> None:
        if self._fechando:
            return
        try:
            self.call_from_thread(self._escrever_log, linha)
        except RuntimeError:
            pass

    def _escrever_log(self, linha: str) -> None:
        try:
            self.query_one("#log", RichLog).write(linha)
        except Exception:  # noqa: BLE001 - widget pode sumir ao fechar
            pass

