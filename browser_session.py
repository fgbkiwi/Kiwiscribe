"""Gerenciamento de sessão persistente do navegador (Playwright) e ponte com a UI."""
from __future__ import annotations

import os
import platform
import re
import shutil
import threading
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Callable, Dict, List, Optional

from credential_store import get_app_data_dir

try:
    from playwright.sync_api import BrowserContext, Page, Playwright, sync_playwright
except ImportError:  # pragma: no cover - tratado dinamicamente em runtime
    BrowserContext = Any  # type: ignore[misc,assignment]
    Page = Any  # type: ignore[misc,assignment]
    Playwright = Any  # type: ignore[misc,assignment]
    sync_playwright = None  # type: ignore[assignment]


class BrowserNotFoundError(RuntimeError):
    """Nenhum navegador compatível (Chrome/Edge/Chromium) foi encontrado ou pôde ser iniciado."""


class AutomationCancelledError(RuntimeError):
    """Execução cancelada pelo usuário."""


def get_browser_profile_dir() -> str:
    """Retorna a pasta do perfil persistente do navegador usado pelo Kiwiscribe."""
    return os.path.join(get_app_data_dir(), "browser_profile")


def clear_browser_profile() -> None:
    """Remove o perfil persistente salvo do navegador (cookies/sessão)."""
    profile_dir = get_browser_profile_dir()
    if os.path.exists(profile_dir):
        shutil.rmtree(profile_dir)


def get_diagnostics_dir() -> str:
    """Retorna a pasta de snapshots diagnósticos de falhas de automação."""
    return os.path.join(get_app_data_dir(), "automation_diagnostics")


def _prune_old_diagnostics(diag_dir: str, max_pairs: int = 10) -> None:
    """Mantém no máximo `max_pairs` pares de diagnóstico mais recentes."""
    try:
        entries = [
            os.path.join(diag_dir, name)
            for name in os.listdir(diag_dir)
            if name.endswith((".png", ".txt"))
        ]
        # Agrupa pelo prefixo (sem extensão)
        groups: Dict[str, List[str]] = {}
        for path in entries:
            stem = os.path.splitext(path)[0]
            groups.setdefault(stem, []).append(path)
        if len(groups) <= max_pairs:
            return
        ordered = sorted(
            groups.items(),
            key=lambda kv: max(os.path.getmtime(p) for p in kv[1]),
            reverse=True,
        )
        for _, paths in ordered[max_pairs:]:
            for p in paths:
                try:
                    os.remove(p)
                except OSError:
                    pass
    except OSError:
        pass


def save_diagnostic_snapshot(page: Any, step_name: str) -> Optional[str]:
    """Salva screenshot PNG e metadados da página (sem credenciais) para diagnóstico."""
    if page is None:
        return None
    diag_dir = get_diagnostics_dir()
    try:
        os.makedirs(diag_dir, exist_ok=True)
    except OSError:
        return None

    safe_step = re.sub(r"[^A-Za-z0-9_.-]+", "_", (step_name or "erro").strip())[:50]
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    base_path = os.path.join(diag_dir, f"{stamp}_{safe_step}")
    png_path = f"{base_path}.png"
    txt_path = f"{base_path}.txt"

    saved_png = False
    try:
        page.screenshot(path=png_path, full_page=False, timeout=8000)
        saved_png = True
    except Exception:
        pass

    try:
        url = ""
        title = ""
        body_text = ""
        try:
            url = page.url or ""
        except Exception:
            pass
        try:
            title = page.title() or ""
        except Exception:
            pass
        try:
            body_text = page.evaluate(
                "() => (document.body && document.body.innerText ? document.body.innerText.slice(0, 2000) : '')"
            )
        except Exception:
            pass

        with open(txt_path, "w", encoding="utf-8") as f:
            f.write(f"Etapa: {step_name}\n")
            f.write(f"Timestamp: {datetime.now().isoformat()}\n")
            f.write(f"URL: {url}\n")
            f.write(f"Título: {title}\n")
            f.write("--- Trecho visível ---\n")
            f.write(body_text or "(indisponível)")
            f.write("\n")
    except Exception:
        pass

    _prune_old_diagnostics(diag_dir, max_pairs=10)
    if saved_png and os.path.exists(png_path):
        return png_path
    if os.path.exists(txt_path):
        return txt_path
    return None


@dataclass
class InteractionRequest:
    """Requisição síncrona enviada da thread do Playwright para a thread da GUI."""

    kind: str  # "manual_action" | "totp_code" | "hearing_selection"
    title: str
    message: str = ""
    items: Optional[List[Any]] = None
    target_date: Optional[date] = None
    event: threading.Event = field(default_factory=threading.Event)
    result: Any = None


class InteractionBridge:
    """Ponte thread-safe para abrir diálogos Qt a partir da thread em segundo plano."""

    def __init__(
        self,
        dispatch_fn: Optional[Callable[[InteractionRequest], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        self._dispatch_fn = dispatch_fn
        self._cancel_event = cancel_event

    def _dispatch_and_wait(self, req: InteractionRequest) -> Any:
        if self._dispatch_fn is None:
            return None
        if self._cancel_event is not None and self._cancel_event.is_set():
            return None

        self._dispatch_fn(req)
        while not req.event.wait(timeout=0.25):
            if self._cancel_event is not None and self._cancel_event.is_set():
                return None
        return req.result

    def request_manual_action(self, title: str, message: str) -> bool:
        """Solicita ao usuário concluir etapa manual no navegador (ex.: CAPTCHA/OTP)."""
        req = InteractionRequest(kind="manual_action", title=title, message=message)
        return bool(self._dispatch_and_wait(req))

    def request_totp_code(self, title: str, message: str) -> Optional[str]:
        """Solicita código TOTP de 6 dígitos ao usuário quando o segredo não está salvo."""
        req = InteractionRequest(kind="totp_code", title=title, message=message)
        res = self._dispatch_and_wait(req)
        if res is None:
            return None
        code = re.sub(r"\D", "", str(res))
        return code if code else None

    def request_hearing_selection(self, items: List[Any], target_date: date) -> Optional[List[Any]]:
        """Exibe lista de gravações encontradas na data e retorna as selecionadas."""
        req = InteractionRequest(
            kind="hearing_selection",
            title="Confirmar Audiências",
            items=list(items),
            target_date=target_date,
        )
        res = self._dispatch_and_wait(req)
        if res is None:
            return None
        return list(res)


def detect_system_browser_candidates(custom_path: str = "") -> List[Dict[str, str]]:
    """Lista candidatos de navegador Chromium/Chrome/Edge em ordem de prioridade."""
    candidates: List[Dict[str, str]] = []
    seen_paths: set[str] = set()

    def _add_exec(path: str) -> None:
        if not path:
            return
        expanded = os.path.expandvars(os.path.expanduser(path.strip()))
        norm = os.path.normcase(os.path.abspath(expanded))
        if norm not in seen_paths and os.path.isfile(expanded):
            seen_paths.add(norm)
            candidates.append({"executable_path": expanded})

    if custom_path:
        _add_exec(custom_path)

    candidates.append({"channel": "chrome"})
    candidates.append({"channel": "msedge"})

    system = platform.system()
    if system == "Linux":
        linux_paths = [
            "/usr/bin/google-chrome",
            "/usr/bin/google-chrome-stable",
            "/usr/bin/chromium",
            "/usr/bin/chromium-browser",
            "/usr/bin/microsoft-edge",
            "/usr/bin/brave-browser",
            "/snap/bin/chromium",
        ]
        for path in linux_paths:
            _add_exec(path)
        for cmd in (
            "google-chrome",
            "google-chrome-stable",
            "chromium",
            "chromium-browser",
            "microsoft-edge",
            "brave-browser",
        ):
            found = shutil.which(cmd)
            if found:
                _add_exec(found)
    elif system == "Windows":
        roots = [
            os.environ.get("PROGRAMFILES", r"C:\Program Files"),
            os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
            os.environ.get("LOCALAPPDATA", ""),
        ]
        rel_paths = [
            r"Google\Chrome\Application\chrome.exe",
            r"Microsoft\Edge\Application\msedge.exe",
            r"BraveSoftware\Brave-Browser\Application\brave.exe",
        ]
        for root in roots:
            if not root:
                continue
            for rel in rel_paths:
                _add_exec(os.path.join(root, rel))
    elif system == "Darwin":
        mac_paths = [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
        ]
        for path in mac_paths:
            _add_exec(path)

    # Fallback para Chromium gerenciado pelo Playwright, se instalado
    candidates.append({})
    return candidates


def _is_profile_lock_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    markers = (
        "user data directory is already in use",
        "processsingleton",
        "singletonlock",
        "profile appears to be in use",
        "exclusively locked",
    )
    return any(m in msg for m in markers)


class PersistentBrowserSession:
    """Context manager para abrir/fechar navegador persistente do Playwright na mesma thread."""

    def __init__(
        self,
        *,
        headless: bool = False,
        custom_browser_path: str = "",
        profile_dir: Optional[str] = None,
        log_cb: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.headless = headless
        self.custom_browser_path = custom_browser_path
        self.profile_dir = profile_dir or get_browser_profile_dir()
        self.log_cb = log_cb
        self._playwright: Optional[Playwright] = None
        self.context: Optional[BrowserContext] = None

    def _log(self, message: str) -> None:
        if self.log_cb is not None:
            self.log_cb(message)

    def __enter__(self) -> "PersistentBrowserSession":
        if sync_playwright is None:
            raise BrowserNotFoundError(
                "O pacote 'playwright' não está instalado. Execute a atualização de dependências."
            )

        os.makedirs(self.profile_dir, exist_ok=True)
        self._playwright = sync_playwright().start()

        candidates = detect_system_browser_candidates(self.custom_browser_path)
        errors: List[str] = []

        for candidate in candidates:
            launch_kwargs: Dict[str, Any] = {
                "user_data_dir": self.profile_dir,
                "headless": self.headless,
                "accept_downloads": True,
                "viewport": None if not self.headless else {"width": 1366, "height": 860},
                "args": ["--disable-blink-features=AutomationControlled"],
                **candidate,
            }
            label = (
                candidate.get("executable_path")
                or candidate.get("channel")
                or "Playwright Chromium"
            )
            try:
                self.context = self._playwright.chromium.launch_persistent_context(**launch_kwargs)
                self._log(f"🌐 Navegador iniciado ({label}) com perfil persistente.")
                return self
            except Exception as exc:
                if _is_profile_lock_error(exc):
                    self.close()
                    raise BrowserNotFoundError(
                        "O perfil do navegador do Kiwiscribe já está em uso por outra janela aberta. "
                        "Feche a outra janela do navegador automatizado e tente novamente."
                    ) from exc
                errors.append(f"{label}: {exc}")

        self.close()
        detail = errors[-1] if errors else "nenhum candidato compatível disponível"
        raise BrowserNotFoundError(
            "Não foi possível iniciar Chrome, Edge ou Chromium para a automação.\n"
            "Instale o Google Chrome/Microsoft Edge, configure o caminho em "
            "'Credenciais (Zoom / PJe)...' ou execute 'playwright install chromium'.\n"
            f"Último erro: {detail}"
        )

    def new_page(self) -> Page:
        """Retorna nova aba no contexto persistente."""
        if self.context is None:
            raise RuntimeError("Sessão do navegador não iniciada.")
        return self.context.new_page()

    def close(self) -> None:
        """Fecha o contexto e encerra o Playwright de forma segura."""
        if self.context is not None:
            try:
                self.context.close()
            except Exception:
                pass
            self.context = None
        if self._playwright is not None:
            try:
                self._playwright.stop()
            except Exception:
                pass
            self._playwright = None

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()
