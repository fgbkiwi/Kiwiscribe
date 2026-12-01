"""Automação do PJe TRT10 (PDPJ/SSO + 2FA TOTP + Pauta de Audiências + Download de Ata)."""
from __future__ import annotations

import os
import re
import threading
import time
import unicodedata
from datetime import date
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urljoin

from browser_session import (
    AutomationCancelledError,
    InteractionBridge,
    save_diagnostic_snapshot,
)
from credential_store import (
    AutomationCredentials,
    clean_cpf,
    generate_totp_code,
)

DEFAULT_PJE_URL = "https://pje.trt10.jus.br/primeirograu/"
DEFAULT_VARA_NAME = "9ª Vara do Trabalho de Brasília - DF"

# Seletores centralizados para calibração fácil caso a UI do PJe/SSO mude
PJE_SELECTORS: Dict[str, Any] = {
    "pdpj_login_button": (
        'button#btnSsoPdpj',
        '#btnSsoPdpj',
        'button[id*="pdpj" i]',
        'a[id*="pdpj" i]',
        'button:has-text("Entrar com PDPJ")',
        'a:has-text("Entrar com PDPJ")',
        '[role="button"]:has-text("Entrar com PDPJ")',
        'input[value*="Entrar com PDPJ" i]',
        'button:has(img[alt*="PDPJ" i])',
        'a:has(img[alt*="PDPJ" i])',
        'button:has(img[src*="pdpj" i])',
        'a:has(img[src*="pdpj" i])',
        'img[alt*="PDPJ" i]',
        'img[src*="pdpj" i]',
        'button:has-text("PDPJ")',
        'a:has-text("PDPJ")',
        '[aria-label*="PDPJ" i]',
        '[title*="PDPJ" i]',
        'a[href*="authenticateSSO" i]',
        'a[href*="sso.cloud.pje" i]',
        'button[onclick*="sso" i]',
        'a[onclick*="sso" i]',
        'button[class*="pdpj" i]',
        'a[class*="pdpj" i]',
    ),
    "sso_username": (
        'input#username',
        'input[name="username"]',
        'input[placeholder*="CPF" i]',
    ),
    "sso_password": (
        'input#password',
        'input[name="password"]',
        'input[type="password"]',
    ),
    "sso_submit": (
        'input#kc-login',
        'button#kc-login',
        'button[type="submit"]',
        'input[type="submit"]',
        'button:has-text("Entrar")',
    ),
    "sso_otp_input": (
        'input#otp',
        'input[name="otp"]',
        'input[name="totp"]',
        'input[autocomplete="one-time-code"]',
        'input[placeholder*="código" i]',
        'input[placeholder*="authenticator" i]',
    ),
    "gim_button": (
        'button:has-text("GIM")',
        'a:has-text("GIM")',
        '[aria-label*="GIM" i]',
        '[title*="GIM" i]',
        '[mattooltip*="GIM" i]',
        'button:has(mat-icon:has-text("gavel"))',
        'a:has(mat-icon:has-text("gavel"))',
        'button:has(.fa-gavel)',
        'a:has(.fa-gavel)',
    ),
    "painel_global_link": (
        'a:has-text("Painel Global")',
        'button:has-text("Painel Global")',
        '[aria-label*="Painel Global" i]',
        '[title*="Painel Global" i]',
        '[mattooltip*="Painel Global" i]',
        'a[href*="painel-global" i]',
        'a:has(mat-icon:has-text("computer"))',
        'button:has(mat-icon:has-text("computer"))',
        'a:has(mat-icon:has-text("desktop_windows"))',
        'button:has(mat-icon:has-text("desktop_windows"))',
        'a:has(.fa-desktop)',
        'button:has(.fa-desktop)',
    ),
    "pauta_audiencias_link": (
        'a[href*="pauta-audiencias" i]',
        '[aria-label*="Pauta de Audi" i]',
        '[title*="Pauta de Audi" i]',
        '[mattooltip*="Pauta de Audi" i]',
        'a:has-text("Pauta de Audi")',
        'button:has-text("Pauta de Audi")',
        'a:has(mat-icon:has-text("event_available"))',
        'button:has(mat-icon:has-text("event_available"))',
        'a:has(.fa-calendar-check-o)',
        'a:has(.fa-calendar-check)',
    ),
    "pauta_sala_dropdown": (
        'mat-form-field:has-text("Sala de audi") mat-select',
        'mat-select[aria-label*="Sala" i]',
        '[aria-label*="Sala de audi" i]',
        'select[aria-label*="Sala" i]',
        'p-dropdown:has-text("Sala de Audi")',
        'ng-select:has-text("Sala de Audi")',
        'mat-select:has-text("Sala de Audi")',
        '[role="combobox"]:has-text("Sala de Audi")',
        'mat-select',
        'p-dropdown',
        'select',
    ),
    "visualizar_ata_in_row": (
        '[aria-label*="Visualizar Ata" i]',
        '[title*="Visualizar Ata" i]',
        '[mattooltip*="Visualizar Ata" i]',
        'button:has-text("Visualizar Ata")',
        'a:has-text("Visualizar Ata")',
        'button:has(.fa-file-text)',
        'button:has(.fa-file-text-o)',
        'button:has(.fa-file-alt)',
        'a:has(.fa-file-text)',
        'a:has(.fa-file-text-o)',
        'button:has(mat-icon:has-text("description"))',
        'a:has(mat-icon:has-text("description"))',
    ),
    "process_search_input": (
        'input[placeholder*="Entre com o número do p" i]',
        'input[aria-label*="Entre com o número do processo" i]',
        'input[placeholder*="número do processo para consulta" i]',
        'input[placeholder*="número do processo" i]',
        'mat-form-field:has-text("Entre com o número do processo") input',
    ),
    "process_details_in_row": (
        '[aria-label*="Detalhes do processo" i]',
        '[title*="Detalhes do processo" i]',
        '[mattooltip*="Detalhes do processo" i]',
        'a[href*="detalhe" i]',
        'button:has(.fa-eye)',
        'a:has(.fa-eye)',
        'button:has(mat-icon:has-text("visibility"))',
        'a:has(mat-icon:has-text("visibility"))',
        'button:has(mat-icon:has-text("remove_red_eye"))',
    ),
    "download_ata_buttons": (
        'button:has-text("Baixar documento com capa (sem assinatura digital válida)")',
        'a:has-text("Baixar documento com capa (sem assinatura digital válida)")',
        '[aria-label*="Baixar documento com capa" i]',
        '[title*="Baixar documento com capa" i]',
        '[mattooltip*="Baixar documento com capa" i]',
        '[ptooltip*="Baixar documento com capa" i]',
        '[data-original-title*="Baixar documento com capa" i]',
        'button:has-text("Baixar documento com capa")',
        'a:has-text("Baixar documento com capa")',
    ),
    "download_menu_triggers": (
        'button[aria-label*="Baixar" i]',
        'button[title*="Baixar" i]',
        'button[mattooltip*="Baixar" i]',
        'button:has-text("Baixar")',
        'button:has(mat-icon:has-text("download"))',
        'button:has(mat-icon:has-text("file_download"))',
    ),
}


def normalize_text(text: str) -> str:
    """Remove acentos, normaliza ordinais (9ª -> 9a), minúsculas e colapsa espaços."""
    if not text:
        return ""
    pre = text.replace("ª", "a").replace("º", "o")
    decomposed = unicodedata.normalize("NFD", pre)
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return " ".join(stripped.lower().split())


def matches_target_vara(candidate_text: str, target_vara: str = DEFAULT_VARA_NAME) -> bool:
    """Verifica se o texto do botão corresponde à vara alvo, rejeitando CEJUSC."""
    norm_cand = normalize_text(candidate_text)
    norm_target = normalize_text(target_vara or DEFAULT_VARA_NAME)
    if not norm_cand or not norm_target:
        return False

    if "cejusc" in norm_cand and "cejusc" not in norm_target:
        return False

    clean_cand = re.sub(r"[^\w\s-]+", " ", norm_cand)
    clean_cand = " ".join(clean_cand.split())
    clean_target = re.sub(r"[^\w\s-]+", " ", norm_target)
    clean_target = " ".join(clean_target.split())

    if re.search(r"(?<!\d)" + re.escape(clean_target), clean_cand):
        return True

    # Fallback ignorando hífens/pontuação extras (ex.: "Brasilia DF" vs "Brasilia - DF")
    no_punct_cand = " ".join(re.sub(r"[^\w\s]+", " ", clean_cand).split())
    no_punct_target = " ".join(re.sub(r"[^\w\s]+", " ", clean_target).split())
    return bool(re.search(r"(?<!\d)" + re.escape(no_punct_target), no_punct_cand))


def matches_judge_room(option_text: str, judge_initials: str) -> bool:
    """Verifica se uma opção de Sala de Audiência corresponde à sigla do juiz."""
    norm_opt = normalize_text(option_text)
    norm_sigla = normalize_text(judge_initials)
    if not norm_opt or not norm_sigla:
        return False

    if "cejusc" in norm_opt and "cejusc" not in norm_sigla:
        return False

    return bool(re.search(r"(?<![a-z0-9])" + re.escape(norm_sigla) + r"(?![a-z0-9])", norm_opt))


def select_best_hearing_timeline_entry(
    entries: List[Dict[str, Any]],
    target_date: Optional[date] = None,
) -> Optional[Dict[str, Any]]:
    """Seleciona na linha do tempo a ata da última audiência (ou da data informada)."""
    if not entries:
        return None

    primary: List[Dict[str, Any]] = []
    secondary: List[Dict[str, Any]] = []

    for pos, entry in enumerate(entries):
        text = normalize_text(str(entry.get("text") or ""))
        if not text:
            continue
        item = {
            **entry,
            "index": entry.get("index", pos),
        }
        if "ata da audiencia" in text or "ata de audiencia" in text:
            primary.append(item)
        elif "ata" in text and "audiencia" in text:
            secondary.append(item)

    candidates = primary or secondary
    if not candidates:
        return None

    if target_date is not None:
        date_matches = [c for c in candidates if c.get("date") == target_date]
        if date_matches:
            return min(date_matches, key=lambda c: c["index"])

    return min(candidates, key=lambda c: c["index"])


_PT_CALENDAR_MONTHS: Dict[str, int] = {
    "janeiro": 1,
    "fevereiro": 2,
    "marco": 3,
    "abril": 4,
    "maio": 5,
    "junho": 6,
    "julho": 7,
    "agosto": 8,
    "setembro": 9,
    "outubro": 10,
    "novembro": 11,
    "dezembro": 12,
}


def parse_pje_calendar_month_year(text: str) -> Optional[Tuple[int, int]]:
    """Converte cabeçalho do calendário do PJe (ex.: 'Dezembro, 2026') em (ano, mes)."""
    norm = normalize_text(text)
    if not norm:
        return None
    match = re.search(
        r"\b(janeiro|fevereiro|marco|abril|maio|junho|julho|agosto|setembro|outubro|novembro|dezembro)\b[,\s/-]+(\d{4})\b",
        norm,
    )
    if not match:
        return None
    month_name, year_str = match.groups()
    month_num = _PT_CALENDAR_MONTHS.get(month_name)
    if not month_num:
        return None
    return int(year_str), month_num


def compute_month_delta(current_year: int, current_month: int, target_date: date) -> int:
    """Retorna diferença em meses até a data alvo (< 0 = passado, > 0 = futuro)."""
    return (target_date.year - current_year) * 12 + (target_date.month - current_month)


def build_ata_filename(process_number: str) -> str:
    """Nome padrão do PDF da ata compatível com KiwiscribeWord.py (*{proc_no}*.pdf)."""
    return f"{process_number.strip()}_ata.pdf"


def _check_cancelled(cancel_event: Optional[threading.Event]) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise AutomationCancelledError("Operação cancelada pelo usuário.")


def _first_visible(page: Any, selectors: Tuple[str, ...], timeout_ms: int = 1200) -> Any:
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            if loc.count() > 0 and loc.is_visible(timeout=timeout_ms):
                return loc
        except Exception:
            continue
    return None


def _parse_br_date_in_text(text: str) -> Optional[date]:
    match = re.search(r"\b(\d{2})/(\d{2})/(\d{4})\b", text or "")
    if not match:
        return None
    day, month, year = map(int, match.groups())
    try:
        return date(year, month, day)
    except ValueError:
        return None


class PjeDownloader:
    """Controlador Playwright para o PJe TRT10 e download das atas de audiência."""

    def __init__(self) -> None:
        self.painel_global_url: Optional[str] = None
        self.pauta_url: Optional[str] = None
        self._pauta_selected_date: Optional[date] = None
        self._pauta_selected_sala: Optional[str] = None

    def _is_on_sso(self, page: Any) -> bool:
        try:
            url = (page.url or "").lower()
            if "sso.cloud.pje.jus.br" in url or "/auth/realms/" in url:
                return True
        except Exception:
            pass
        return _first_visible(page, PJE_SELECTORS["sso_username"], timeout_ms=400) is not None

    def _is_otp_screen(self, page: Any) -> bool:
        if _first_visible(page, PJE_SELECTORS["sso_otp_input"], timeout_ms=600) is not None:
            return True
        try:
            body = normalize_text(
                page.evaluate("() => document.body ? document.body.innerText : ''") or ""
            )
            return any(
                marker in body
                for marker in (
                    "codigo de verificacao",
                    "google authenticator",
                    "authenticator",
                    "autenticador",
                    "token",
                    "codigo otp",
                )
            ) and "sso" in (page.url or "").lower()
        except Exception:
            return False

    def _is_painel_global_ready(self, page: Any) -> bool:
        return _first_visible(page, PJE_SELECTORS["process_search_input"], timeout_ms=800) is not None

    def _submit_otp_code(self, page: Any, code: str) -> None:
        otp_input = _first_visible(page, PJE_SELECTORS["sso_otp_input"], timeout_ms=2500)
        if otp_input is None:
            raise RuntimeError("Campo de código 2FA não encontrado na tela do PJe.")
        otp_input.fill("")
        otp_input.fill(code)
        submit_btn = _first_visible(page, PJE_SELECTORS["sso_submit"], timeout_ms=1500)
        if submit_btn is not None:
            submit_btn.click()
        else:
            otp_input.press("Enter")

    def _handle_sso_login(
        self,
        page: Any,
        *,
        cpf: str,
        password: str,
        totp_secret: str,
        interaction_bridge: Optional[InteractionBridge],
        log_cb: Callable[[str], None],
        cancel_event: Optional[threading.Event],
    ) -> None:
        log_cb("🔐 Autenticando no SSO do PJe TRT10...")

        # Aguarda o formulário de CPF/senha ou OTP renderizar após o redirecionamento PDPJ
        for _ in range(25):  # até ~10s
            _check_cancelled(cancel_event)
            if not self._is_on_sso(page):
                return
            if (
                _first_visible(page, PJE_SELECTORS["sso_username"], timeout_ms=250) is not None
                or self._is_otp_screen(page)
            ):
                break
            page.wait_for_timeout(400)

        # Caso haja aba "CPF / Senha" separada do certificado digital
        for tab_sel in (
            'a:has-text("CPF")',
            'button:has-text("CPF")',
            '[role="tab"]:has-text("CPF")',
            'a:has-text("Usuário")',
        ):
            try:
                tab = page.locator(tab_sel).first
                if tab.count() > 0 and tab.is_visible(timeout=500):
                    tab.click()
                    page.wait_for_timeout(400)
                    break
            except Exception:
                continue

        user_input = _first_visible(page, PJE_SELECTORS["sso_username"], timeout_ms=4000)
        if user_input is not None:
            user_input.fill(clean_cpf(cpf))
            pwd_input = _first_visible(page, PJE_SELECTORS["sso_password"], timeout_ms=2500)
            if pwd_input is None:
                raise RuntimeError("Campo de senha não encontrado no SSO do PJe.")
            pwd_input.fill(password)

            submit_btn = _first_visible(page, PJE_SELECTORS["sso_submit"], timeout_ms=2000)
            if submit_btn is not None:
                submit_btn.click()
            else:
                pwd_input.press("Enter")

            # Aguarda sair da tela inicial ou abrir 2FA
            for _ in range(25):
                _check_cancelled(cancel_event)
                if not self._is_on_sso(page) or self._is_otp_screen(page):
                    break
                page.wait_for_timeout(500)

        # Verifica tela 2FA (TOTP)
        if self._is_otp_screen(page):
            if (totp_secret or "").strip():
                log_cb("🔑 Gerando código 2FA automático (TOTP)...")
                code, remaining = generate_totp_code(totp_secret)
                self._submit_otp_code(page, code)

                for _ in range(20):
                    _check_cancelled(cancel_event)
                    if not self._is_on_sso(page):
                        break
                    page.wait_for_timeout(500)

                # Retry uma única vez na próxima janela caso tenha caído na virada dos 30s
                if self._is_on_sso(page) and self._is_otp_screen(page):
                    log_cb("🔄 Código TOTP na virada da janela; aguardando próximo ciclo para tentar novamente...")
                    time.sleep(remaining + 0.5)
                    code2, _ = generate_totp_code(totp_secret)
                    self._submit_otp_code(page, code2)
                    for _ in range(20):
                        _check_cancelled(cancel_event)
                        if not self._is_on_sso(page):
                            break
                        page.wait_for_timeout(500)

            # Fallback manual se não configurado ou se ainda estiver no OTP/CAPTCHA
            if self._is_on_sso(page) and interaction_bridge is not None:
                if self._is_otp_screen(page):
                    manual_code = interaction_bridge.request_totp_code(
                        "Código 2FA do PJe (Authenticator)",
                        "Informe o código de 6 dígitos exibido na extensão Authenticator "
                        "(ou no Google Authenticator) para concluir o login no PJe:",
                    )
                    if manual_code is None:
                        raise AutomationCancelledError("Entrada do código 2FA cancelada pelo usuário.")
                    if self._is_otp_screen(page):
                        self._submit_otp_code(page, manual_code)
                        for _ in range(20):
                            _check_cancelled(cancel_event)
                            if not self._is_on_sso(page):
                                break
                            page.wait_for_timeout(500)

        # Caso ainda exista bloqueio/CAPTCHA no SSO, solicita ação manual na janela aberta
        if self._is_on_sso(page) and interaction_bridge is not None:
            log_cb("⏸️ Aguardando conclusão manual do login/verificação no SSO do PJe...")
            ok = interaction_bridge.request_manual_action(
                "Concluir login no PJe",
                "Finalize qualquer verificação pendente (CAPTCHA ou 2FA) na janela do navegador "
                "e aguarde o portal do PJe carregar. Depois clique em OK.",
            )
            if not ok:
                raise AutomationCancelledError("Login no PJe cancelado pelo usuário.")

        if self._is_on_sso(page):
            snap = save_diagnostic_snapshot(page, "pje_sso_login_failed")
            raise RuntimeError(
                "Não foi possível concluir o login no SSO do PJe."
                + (f" Diagnóstico: {snap}" if snap else "")
            )

    def _select_vara_via_gim(
        self,
        page: Any,
        *,
        vara_name: str,
        log_cb: Callable[[str], None],
        cancel_event: Optional[threading.Event],
    ) -> None:
        """Clica no botão GIM e seleciona a vara alvo (ignorando CEJUSC)."""
        _check_cancelled(cancel_event)
        log_cb("🔨 Acessando GIM no PJe para selecionar a vara...")
        gim_btn = None
        for _ in range(16):  # até ~8s aguardando barra lateral carregar após login
            _check_cancelled(cancel_event)
            gim_btn = _first_visible(page, PJE_SELECTORS["gim_button"], timeout_ms=250)
            if gim_btn is not None:
                break
            page.wait_for_timeout(500)

        if gim_btn is not None:
            gim_btn.scroll_into_view_if_needed()
            gim_btn.click()
            page.wait_for_timeout(1500)
        else:
            log_cb("ℹ️ Botão GIM não visível; verificando se a seleção de vara já está exibida.")

        clicked_vara = False
        deadline = time.time() + 15.0
        while time.time() < deadline and not clicked_vara:
            _check_cancelled(cancel_event)
            candidates = page.locator("button, a, [role='button'], mat-card, .card")
            count = min(candidates.count(), 120)
            for idx in range(count):
                el = candidates.nth(idx)
                try:
                    if not el.is_visible(timeout=200):
                        continue
                    txt = el.inner_text(timeout=300) or ""
                    aria = el.get_attribute("aria-label") or ""
                    title = el.get_attribute("title") or ""
                    combined = f"{txt} {aria} {title}"
                    if matches_target_vara(combined, vara_name):
                        log_cb(f"🏛️ Selecionando unidade: {txt.strip() or vara_name}")
                        el.scroll_into_view_if_needed()
                        el.click()
                        clicked_vara = True
                        # Aguarda conclusão de "Alterando localização do perfil para..."
                        page.wait_for_timeout(2500)
                        break
                except Exception:
                    continue
            if not clicked_vara:
                page.wait_for_timeout(500)

        if not clicked_vara:
            snap = save_diagnostic_snapshot(page, "pje_vara_not_found")
            raise RuntimeError(
                f"Botão da unidade '{vara_name}' não encontrado após clicar no GIM "
                "(CEJUSC ignorado explicitamente)."
                + (f" Diagnóstico: {snap}" if snap else "")
            )

    def _navigate_gim_to_painel_global(
        self,
        page: Any,
        *,
        vara_name: str,
        log_cb: Callable[[str], None],
        cancel_event: Optional[threading.Event],
    ) -> None:
        if self._is_painel_global_ready(page):
            self.painel_global_url = page.url
            return

        self._select_vara_via_gim(
            page, vara_name=vara_name, log_cb=log_cb, cancel_event=cancel_event
        )

        if not self._is_painel_global_ready(page):
            _check_cancelled(cancel_event)
            log_cb("🖥️ Abrindo Painel Global...")
            pg_btn = _first_visible(page, PJE_SELECTORS["painel_global_link"], timeout_ms=10000)
            if pg_btn is None:
                snap = save_diagnostic_snapshot(page, "pje_painel_global_not_found")
                raise RuntimeError(
                    "Link/botão 'Painel Global' não encontrado."
                    + (f" Diagnóstico: {snap}" if snap else "")
                )
            pg_btn.click()

        search_input = _first_visible(page, PJE_SELECTORS["process_search_input"], timeout_ms=20000)
        if search_input is None:
            snap = save_diagnostic_snapshot(page, "pje_search_input_not_found")
            raise RuntimeError(
                "Campo 'Entre com o número do processo para consulta' não apareceu no Painel Global."
                + (f" Diagnóstico: {snap}" if snap else "")
            )
        self.painel_global_url = page.url
        log_cb("✅ Painel Global do PJe pronto para consulta.")

    def _click_pdpj_if_present(
        self,
        page: Any,
        log_cb: Callable[[str], None],
        cancel_event: Optional[threading.Event] = None,
    ) -> bool:
        """Na tela inicial do PJe, clica em 'Entrar com PDPJ' quando exibido."""
        try:
            url = (page.url or "").lower()
        except Exception:
            url = ""
        if "sso.cloud.pje.jus.br" in url or "/auth/realms/" in url:
            return False

        pdpj_btn = None
        for _ in range(10):  # até ~4s para a tela inicial do PJe renderizar
            _check_cancelled(cancel_event)
            pdpj_btn = _first_visible(page, PJE_SELECTORS["pdpj_login_button"], timeout_ms=250)
            if pdpj_btn is not None:
                break
            try:
                for frame in page.frames:
                    if frame is page.main_frame:
                        continue
                    pdpj_btn = _first_visible(frame, PJE_SELECTORS["pdpj_login_button"], timeout_ms=200)
                    if pdpj_btn is not None:
                        break
            except Exception:
                pass
            if pdpj_btn is not None:
                break
            page.wait_for_timeout(400)

        if pdpj_btn is None and "login.seam" in url:
            scopes = [page]
            try:
                scopes.extend([f for f in page.frames if f is not page.main_frame])
            except Exception:
                pass
            for scope in scopes:
                try:
                    forgot = scope.get_by_text(
                        re.compile(r"esqueci minha senha", re.IGNORECASE)
                    ).first
                    if forgot.count() == 0 or not forgot.is_visible(timeout=300):
                        continue
                    for depth in range(1, 5):
                        card = forgot.locator(f"xpath=ancestor::*[{depth}]")
                        if card.count() == 0:
                            break
                        cands = card.locator('button, input[type="image"], a:has(img), a:has(svg)')
                        for idx in range(min(cands.count(), 10)):
                            cand = cands.nth(idx)
                            try:
                                if not cand.is_visible(timeout=200):
                                    continue
                                txt = (cand.inner_text(timeout=200) or "").lower()
                                if "esqueci" in txt:
                                    continue
                                pdpj_btn = cand
                                break
                            except Exception:
                                continue
                        if pdpj_btn is not None:
                            break
                except Exception:
                    continue
                if pdpj_btn is not None:
                    break

        if pdpj_btn is None:
            return False

        log_cb("🔗 Clicando em 'Entrar com PDPJ'...")
        pdpj_btn.scroll_into_view_if_needed()
        pdpj_btn.click()

        for _ in range(38):  # até ~15s aguardando SSO ou entrada direta se sessão estiver ativa
            _check_cancelled(cancel_event)
            try:
                cur_url = (page.url or "").lower()
            except Exception:
                cur_url = ""
            if "sso.cloud.pje.jus.br" in cur_url or "/auth/realms/" in cur_url:
                break
            if (
                _first_visible(page, PJE_SELECTORS["sso_username"], timeout_ms=200) is not None
                or _first_visible(page, PJE_SELECTORS["sso_otp_input"], timeout_ms=200) is not None
                or _first_visible(page, PJE_SELECTORS["gim_button"], timeout_ms=200) is not None
                or self._is_painel_global_ready(page)
            ):
                break
            page.wait_for_timeout(400)
        return True

    def _is_on_pauta_audiencias(self, page: Any) -> bool:
        try:
            url = (page.url or "").lower()
        except Exception:
            return False
        if "pauta-audiencias" not in url:
            return False
        if self._read_calendar_header(page) is not None:
            return True
        try:
            hoje = page.locator('button:has-text("Hoje")').first
            return hoje.count() > 0 and hoje.is_visible(timeout=500)
        except Exception:
            return False

    def _open_pauta_audiencias(
        self,
        page: Any,
        log_cb: Callable[[str], None],
        cancel_event: Optional[threading.Event],
    ) -> None:
        _check_cancelled(cancel_event)
        if self._is_on_pauta_audiencias(page):
            self.pauta_url = page.url
            return

        log_cb("📅 Acessando Pauta de Audiências no PJe...")
        pauta_btn = None
        for _ in range(12):  # até ~6s aguardando menu lateral carregar após login
            _check_cancelled(cancel_event)
            pauta_btn = _first_visible(page, PJE_SELECTORS["pauta_audiencias_link"], timeout_ms=250)
            if pauta_btn is not None:
                break
            page.wait_for_timeout(500)

        if pauta_btn is not None:
            try:
                pauta_btn.scroll_into_view_if_needed()
                pauta_btn.click()
                for _ in range(12):
                    _check_cancelled(cancel_event)
                    if self._is_on_pauta_audiencias(page):
                        self.pauta_url = page.url
                        self._pauta_selected_date = None
                        log_cb("✅ Pauta de Audiências carregada.")
                        return
                    page.wait_for_timeout(400)
            except Exception:
                pass

        # Fallback direto pela rota padrão do PJe-KZ
        pauta_direct = urljoin(page.url or DEFAULT_PJE_URL, "/pjekz/pauta-audiencias")
        page.goto(pauta_direct, wait_until="domcontentloaded", timeout=45000)
        for _ in range(40):  # até 20s para o calendário SPA renderizar
            _check_cancelled(cancel_event)
            if self._is_on_pauta_audiencias(page):
                self.pauta_url = page.url
                self._pauta_selected_date = None
                log_cb("✅ Pauta de Audiências carregada.")
                return
            page.wait_for_timeout(500)

        snap = save_diagnostic_snapshot(page, "pje_pauta_not_found")
        raise RuntimeError(
            "Não foi possível abrir a Pauta de Audiências no PJe."
            + (f" Diagnóstico: {snap}" if snap else "")
        )

    def _read_calendar_header(self, page: Any) -> Optional[Dict[str, Any]]:
        """Lê texto e posição do cabeçalho 'Mês, Ano' do calendário da Pauta."""
        try:
            data = page.evaluate(
                r"""() => {
                    const monthRe = /(janeiro|fevereiro|mar[çc]o|abril|maio|junho|julho|agosto|setembro|outubro|novembro|dezembro)[,\s/-]+\d{4}/i;
                    const els = Array.from(document.querySelectorAll('div, span, h1, h2, h3, h4, p, td, th, strong, b, button'));
                    let best = null;
                    for (const el of els) {
                        const rect = el.getBoundingClientRect();
                        if (rect.width <= 0 || rect.height <= 0) continue;
                        const txt = (el.innerText || '').trim();
                        if (!txt || txt.length > 45 || !monthRe.test(txt)) continue;
                        if (!best || txt.length < best.text.length || rect.width * rect.height < best.area) {
                            best = {
                                text: txt,
                                area: rect.width * rect.height,
                                rect: { x: rect.x, y: rect.y, width: rect.width, height: rect.height },
                            };
                        }
                    }
                    return best;
                }"""
            )
            if not data:
                return None
            parsed = parse_pje_calendar_month_year(data["text"])
            if parsed is None:
                return None
            return {"year": parsed[0], "month": parsed[1], "rect": data["rect"], "text": data["text"]}
        except Exception:
            return None

    def _click_calendar_arrow(self, page: Any, direction: int, hdr_rect: Dict[str, Any]) -> bool:
        """Clica na seta anterior (<0) ou próxima (>0) ao lado do mês no calendário."""
        if direction < 0:
            selectors = (
                'button[aria-label*="anterior" i]',
                'button[title*="anterior" i]',
                'button[mattooltip*="anterior" i]',
                'button:has(.fa-arrow-left)',
                'button:has(.fa-chevron-left)',
                'button:has(mat-icon:has-text("arrow_back"))',
                'button:has(mat-icon:has-text("chevron_left"))',
            )
        else:
            selectors = (
                'button[aria-label*="próxim" i]',
                'button[aria-label*="proxim" i]',
                'button[title*="próxim" i]',
                'button[title*="proxim" i]',
                'button[mattooltip*="próxim" i]',
                'button:has(.fa-arrow-right)',
                'button:has(.fa-chevron-right)',
                'button:has(mat-icon:has-text("arrow_forward"))',
                'button:has(mat-icon:has-text("chevron_right"))',
            )

        btn = _first_visible(page, selectors, timeout_ms=400)
        if btn is not None:
            try:
                btn.click()
                return True
            except Exception:
                pass

        # Fallback posicional baseado na faixa horizontal do cabeçalho do mês
        coords = page.evaluate(
            r"""(hdr, dir) => {
                const hdrCx = hdr.x + hdr.width / 2;
                const hdrCy = hdr.y + hdr.height / 2;
                const nodes = Array.from(document.querySelectorAll('button, a, [role="button"]'));
                const cands = [];
                for (const el of nodes) {
                    const r = el.getBoundingClientRect();
                    if (r.width < 16 || r.height < 16 || r.width > 160 || r.height > 80) continue;
                    const cy = r.y + r.height / 2;
                    if (Math.abs(cy - hdrCy) > 65) continue;
                    const txt = (el.innerText || '').trim().toLowerCase();
                    if (txt === 'hoje' || /\d{4}/.test(txt)) continue;
                    const cx = r.x + r.width / 2;
                    if (dir < 0 && cx < hdrCx - 10) {
                        cands.push({ cx, cy, dist: hdrCx - cx });
                    } else if (dir > 0 && cx > hdrCx + 10) {
                        cands.push({ cx, cy, dist: cx - hdrCx });
                    }
                }
                if (!cands.length) return null;
                cands.sort((a, b) => a.dist - b.dist);
                return cands[0];
            }""",
            hdr_rect,
            direction,
        )
        if coords:
            page.mouse.click(coords["cx"], coords["cy"])
            return True
        return False

    def _click_calendar_day(self, page: Any, day_num: int) -> bool:
        """Clica na célula do dia alvo dentro da grade do calendário da Pauta."""
        coords = page.evaluate(
            r"""(targetDay) => {
                const dayStr = String(targetDay);
                const weekdayRe = /^(segunda|ter[çc]a|quarta|quinta|sexta)/i;
                let weekdayBottom = 0;
                let calLeft = Infinity;
                let calRight = -Infinity;
                for (const el of document.querySelectorAll('th, td, div, span')) {
                    const r = el.getBoundingClientRect();
                    if (r.width <= 0 || r.height <= 0) continue;
                    const t = (el.innerText || '').trim();
                    if (weekdayRe.test(t) && t.length <= 25) {
                        weekdayBottom = Math.max(weekdayBottom, r.bottom);
                        calLeft = Math.min(calLeft, r.left);
                        calRight = Math.max(calRight, r.right);
                    }
                }
                if (!Number.isFinite(calLeft)) calLeft = 0;
                if (!Number.isFinite(calRight)) calRight = Infinity;
                let legendTop = Infinity;
                for (const el of document.querySelectorAll('div, span, p')) {
                    const r = el.getBoundingClientRect();
                    if (r.width <= 0 || r.height <= 0) continue;
                    const t = (el.innerText || '').trim().toLowerCase();
                    if ((t === 'pauta cheia' || t === 'pauta vaga') && r.top > weekdayBottom) {
                        legendTop = Math.min(legendTop, r.top);
                    }
                }

                const matches = [];
                for (const el of document.querySelectorAll('td, div, button, a, span')) {
                    const r = el.getBoundingClientRect();
                    if (r.width < 12 || r.height < 12 || r.width > 160 || r.height > 140) continue;
                    if (r.top < weekdayBottom - 5 || r.bottom > legendTop + 5) continue;
                    if (r.left < calLeft - 20 || r.right > calRight + 20) continue;
                    const raw = (el.innerText || '').trim();
                    const firstLine = raw.split('\n')[0].trim();
                    if (firstLine !== dayStr) continue;
                    matches.push({
                        cx: r.x + r.width / 2,
                        cy: r.y + r.height / 2,
                        area: r.width * r.height,
                        isTd: el.tagName === 'TD' ? 1 : 0,
                    });
                }
                if (!matches.length) return null;
                // Prefere a célula clicável do calendário (TD ou menor container exato do dia)
                matches.sort((a, b) => (b.isTd - a.isTd) || (a.area - b.area));
                return matches[0];
            }""",
            day_num,
        )
        if not coords:
            return False
        page.mouse.click(coords["cx"], coords["cy"])
        return True

    def _select_pauta_date(
        self,
        page: Any,
        target_date: date,
        log_cb: Callable[[str], None],
        cancel_event: Optional[threading.Event],
    ) -> None:
        """Navega até o mês/ano da data alvo na Pauta e clica no dia."""
        _check_cancelled(cancel_event)
        if self._is_on_pauta_audiencias(page) and self._pauta_selected_date == target_date:
            return

        for _ in range(36):
            _check_cancelled(cancel_event)
            hdr = self._read_calendar_header(page)
            if hdr is None:
                page.wait_for_timeout(500)
                hdr = self._read_calendar_header(page)
            if hdr is None:
                raise RuntimeError("Cabeçalho do mês não encontrado no calendário da Pauta de Audiências.")

            delta = compute_month_delta(hdr["year"], hdr["month"], target_date)
            if delta == 0:
                break

            direction = -1 if delta < 0 else 1
            if not self._click_calendar_arrow(page, direction, hdr["rect"]):
                raise RuntimeError("Seta de navegação de mês não encontrada no calendário da Pauta.")
            page.wait_for_timeout(500)
        else:
            raise RuntimeError(
                f"Não foi possível navegar no calendário da Pauta até {target_date.strftime('%m/%Y')}."
            )

        log_cb(f"🗓️ Selecionando dia {target_date.strftime('%d/%m/%Y')} na Pauta de Audiências...")
        if not self._click_calendar_day(page, target_date.day):
            raise RuntimeError(
                f"Dia {target_date.day} não encontrado no calendário da Pauta de Audiências."
            )

        # Aguarda lista de audiências do dia carregar no painel direito
        for _ in range(16):  # até ~8s
            _check_cancelled(cancel_event)
            try:
                body_text = page.evaluate(
                    "() => (document.body && document.body.innerText ? document.body.innerText : '')"
                ) or ""
                if re.search(r"\d{7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4}", body_text):
                    break
                low = normalize_text(body_text)
                if any(m in low for m in ("nenhuma audiencia", "nao ha audiencias", "sem audiencia")):
                    break
            except Exception:
                pass
            page.wait_for_timeout(500)

        self._pauta_selected_date = target_date

    def _find_pauta_sala_dropdown(self, page: Any) -> Any:
        """Localiza o seletor 'Sala de audiência' na Pauta de Audiências."""
        specific_selectors = PJE_SELECTORS["pauta_sala_dropdown"][:-3]
        generic_selectors = PJE_SELECTORS["pauta_sala_dropdown"][-3:]

        loc = _first_visible(page, specific_selectors, timeout_ms=300)
        if loc is not None:
            return loc

        for sel in generic_selectors:
            try:
                cands = page.locator(sel)
                count = min(cands.count(), 12)
                first_visible = None
                for idx in range(count):
                    cand = cands.nth(idx)
                    if not cand.is_visible(timeout=200):
                        continue
                    if first_visible is None:
                        first_visible = cand
                    txt = normalize_text(cand.inner_text(timeout=250) or "")
                    if "sala" in txt or re.match(r"^j[a-z]{1,6}\b", txt):
                        return cand
                if first_visible is not None:
                    return first_visible
            except Exception:
                continue
        return None

    def _select_pauta_sala(
        self,
        page: Any,
        judge_initials: str,
        log_cb: Callable[[str], None],
        cancel_event: Optional[threading.Event],
    ) -> None:
        """Seleciona a sala do juiz (ex.: JFGB) no menu 'Sala de audiência' da Pauta."""
        sigla = (judge_initials or "").strip().upper()
        if not sigla:
            return

        _check_cancelled(cancel_event)
        dropdown = None
        for _ in range(12):  # até ~6s aguardando controles da Pauta hidratarem
            _check_cancelled(cancel_event)
            dropdown = self._find_pauta_sala_dropdown(page)
            if dropdown is not None:
                break
            page.wait_for_timeout(500)

        if dropdown is None:
            log_cb(f"⚠️ Menu suspenso 'Sala de audiência' não encontrado na Pauta (sigla {sigla}).")
            return

        tag = ""
        try:
            tag = (dropdown.evaluate("el => el.tagName") or "").upper()
        except Exception:
            pass

        if tag == "SELECT":
            try:
                selected_text = dropdown.evaluate(
                    "el => (el.options[el.selectedIndex] ? el.options[el.selectedIndex].text : '')"
                ) or ""
                if matches_judge_room(selected_text, sigla):
                    log_cb(f"✅ Sala de audiência já selecionada: {selected_text.strip()}")
                    self._pauta_selected_sala = sigla
                    return

                options_meta = dropdown.evaluate(
                    "el => Array.from(el.options).map(o => ({ value: o.value, text: o.text }))"
                ) or []
                for opt in options_meta:
                    opt_text = str(opt.get("text") or "")
                    if matches_judge_room(opt_text, sigla):
                        log_cb(f"👨‍⚖️ Selecionando sala da pauta: {opt_text.strip()}")
                        dropdown.select_option(value=str(opt.get("value") or ""))
                        page.wait_for_timeout(1500)
                        self._pauta_selected_date = None
                        self._pauta_selected_sala = sigla
                        return
                avail = ", ".join(str(o.get("text") or "").strip() for o in options_meta)
                log_cb(f"⚠️ Opção com sigla '{sigla}' não encontrada na Sala de audiência. Disponíveis: {avail}")
            except Exception as exc:
                log_cb(f"⚠️ Não foi possível selecionar a sala '{sigla}' no <select>: {exc}")
            return

        # Dropdown Angular Material / PrimeNG / combobox
        try:
            current_text = (dropdown.inner_text(timeout=400) or "").strip()
        except Exception:
            current_text = ""

        if matches_judge_room(current_text, sigla):
            log_cb(f"✅ Sala de audiência já selecionada: {current_text}")
            self._pauta_selected_sala = sigla
            return

        dropdown.scroll_into_view_if_needed()
        dropdown.click()

        option_sel = 'mat-option, [role="option"], .ui-dropdown-item, .p-dropdown-item, .ng-option'
        options_loc = page.locator(option_sel)
        for _ in range(16):  # até ~4s aguardando overlay das opções abrir
            _check_cancelled(cancel_event)
            try:
                if options_loc.count() > 0 and options_loc.first.is_visible(timeout=200):
                    break
            except Exception:
                pass
            page.wait_for_timeout(250)

        available_texts: List[str] = []
        count = min(options_loc.count(), 40)
        for idx in range(count):
            opt = options_loc.nth(idx)
            try:
                if not opt.is_visible(timeout=200):
                    continue
                opt_text = (opt.inner_text(timeout=300) or "").strip()
                if opt_text:
                    available_texts.append(opt_text)
                if matches_judge_room(opt_text, sigla):
                    log_cb(f"👨‍⚖️ Selecionando sala da pauta: {opt_text}")
                    opt.scroll_into_view_if_needed()
                    opt.click()
                    page.wait_for_timeout(1500)
                    self._pauta_selected_date = None
                    self._pauta_selected_sala = sigla
                    return
            except Exception:
                continue

        try:
            page.keyboard.press("Escape")
        except Exception:
            pass
        log_cb(
            f"⚠️ Opção com sigla '{sigla}' não encontrada em 'Sala de audiência'. "
            f"Opções lidas: {', '.join(available_texts) or '(nenhuma)'}"
        )

    def ensure_logged_in(
        self,
        page: Any,
        *,
        cpf: str,
        password: str,
        totp_secret: str,
        vara_name: str,
        pje_url: str,
        judge_initials: str = "",
        interaction_bridge: Optional[InteractionBridge],
        log_cb: Callable[[str], None],
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        """Garante login no PJe TRT10 (PDPJ + SSO), seleciona a vara/sala e abre a Pauta."""
        _check_cancelled(cancel_event)
        if self._is_on_pauta_audiencias(page):
            self.pauta_url = page.url
            if (judge_initials or "").strip() and self._pauta_selected_sala != (judge_initials or "").strip().upper():
                self._select_pauta_sala(page, judge_initials, log_cb, cancel_event)
            return

        target_url = (pje_url or DEFAULT_PJE_URL).strip()
        log_cb(f"🔎 Acessando PJe TRT10: {target_url}")
        page.goto(target_url, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(1500)

        self._click_pdpj_if_present(page, log_cb, cancel_event)

        if self._is_on_sso(page):
            self._handle_sso_login(
                page,
                cpf=cpf,
                password=password,
                totp_secret=totp_secret,
                interaction_bridge=interaction_bridge,
                log_cb=log_cb,
                cancel_event=cancel_event,
            )
            page.wait_for_timeout(1500)

        self._select_vara_via_gim(
            page,
            vara_name=vara_name or DEFAULT_VARA_NAME,
            log_cb=log_cb,
            cancel_event=cancel_event,
        )
        self._open_pauta_audiencias(page, log_cb, cancel_event)
        self._select_pauta_sala(page, judge_initials, log_cb, cancel_event)

    def _open_process_details(
        self,
        page: Any,
        process_number: str,
        log_cb: Callable[[str], None],
        cancel_event: Optional[threading.Event],
    ) -> Optional[Tuple[Any, bool]]:
        """Consulta o processo no Painel Global e abre 'Detalhes do processo'."""
        search_input = _first_visible(page, PJE_SELECTORS["process_search_input"], timeout_ms=10000)
        if search_input is None:
            return None

        search_input.click()
        search_input.fill("")
        search_input.fill(process_number)
        search_input.press("Enter")
        page.wait_for_timeout(1200)

        # Aguarda linha de resultado com o número do processo ou mensagem de vazio
        proc_locator = page.get_by_text(process_number, exact=False).first
        empty_found = False
        for _ in range(20):
            _check_cancelled(cancel_event)
            try:
                if proc_locator.count() > 0 and proc_locator.is_visible(timeout=400):
                    break
            except Exception:
                pass
            try:
                body_norm = normalize_text(
                    page.evaluate("() => document.body ? document.body.innerText : ''") or ""
                )
                if any(
                    msg in body_norm
                    for msg in (
                        "nenhum processo encontrado",
                        "nenhum registro encontrado",
                        "nao foram encontrados processos",
                    )
                ):
                    empty_found = True
                    break
            except Exception:
                pass
            page.wait_for_timeout(500)

        if empty_found or proc_locator.count() == 0:
            log_cb(f"⚠️ Processo {process_number} não encontrado na consulta do Painel Global.")
            return None

        # Encontra a linha/card contendo o processo e busca o ícone 'Detalhes do processo'
        row = proc_locator.locator(
            "xpath=ancestor::*[self::tr or self::mat-row or contains(@class,'row') or contains(@class,'item') or contains(@class,'card')][1]"
        )
        details_btn = None
        if row.count() > 0:
            for sel in PJE_SELECTORS["process_details_in_row"]:
                try:
                    cand = row.locator(sel).first
                    if cand.count() > 0 and cand.is_visible(timeout=500):
                        details_btn = cand
                        break
                except Exception:
                    continue

        if details_btn is None:
            for sel in PJE_SELECTORS["process_details_in_row"][:3]:
                cand = page.locator(sel).first
                if cand.count() > 0 and cand.is_visible(timeout=500):
                    details_btn = cand
                    break

        if details_btn is None:
            raise RuntimeError(f"Botão 'Detalhes do processo' não encontrado para {process_number}.")

        context = page.context
        before_url = page.url
        try:
            with context.expect_page(timeout=5000) as popup_info:
                details_btn.click()
            detail_page = popup_info.value
            detail_page.wait_for_load_state("domcontentloaded", timeout=30000)
            detail_page.wait_for_timeout(1500)
            return detail_page, True
        except Exception:
            # Pode ter navegado na mesma aba
            for _ in range(15):
                if page.url != before_url:
                    break
                page.wait_for_timeout(400)
            page.wait_for_timeout(1200)
            return page, False

    def _scrape_timeline_entries(self, detail_page: Any) -> List[Dict[str, Any]]:
        """Extrai itens da linha do tempo à esquerda na página de detalhes do processo."""
        raw = detail_page.evaluate(
            r"""() => {
                const containerSelectors = [
                    '[class*="timeline" i]',
                    '[class*="linha-do-tempo" i]',
                    '[class*="moviment" i]',
                    'pje-timeline',
                    'aside',
                ];
                let container = null;
                for (const sel of containerSelectors) {
                    const el = document.querySelector(sel);
                    if (el && (el.innerText || '').trim().length > 20) {
                        container = el;
                        break;
                    }
                }
                const root = container || document.body;
                const itemNodes = Array.from(root.querySelectorAll(
                    'li, [class*="timeline-item" i], [class*="tl-item" i], a, [role="listitem"]'
                )).filter(el => {
                    const txt = (el.innerText || '').trim();
                    return txt.length >= 3 && txt.length <= 300;
                });

                const out = [];
                itemNodes.forEach((el, idx) => {
                    out.push({
                        idx,
                        text: (el.innerText || '').trim(),
                    });
                });
                return out;
            }"""
        )
        entries: List[Dict[str, Any]] = []
        for item in raw or []:
            text = str(item.get("text") or "").strip()
            entries.append(
                {
                    "index": int(item.get("idx", 0)),
                    "text": text,
                    "date": _parse_br_date_in_text(text),
                }
            )
        return entries

    def _click_timeline_entry(self, detail_page: Any, entry: Dict[str, Any]) -> None:
        """Clica no item da linha do tempo correspondente à ata de audiência."""
        raw_text = str(entry.get("text") or "").strip()
        first_line = raw_text.splitlines()[0].strip() if raw_text else ""

        clicked = detail_page.evaluate(
            r"""(targetIdx, targetLine) => {
                const containerSelectors = [
                    '[class*="timeline" i]',
                    '[class*="linha-do-tempo" i]',
                    '[class*="moviment" i]',
                    'pje-timeline',
                    'aside',
                ];
                let container = null;
                for (const sel of containerSelectors) {
                    const el = document.querySelector(sel);
                    if (el && (el.innerText || '').trim().length > 20) {
                        container = el;
                        break;
                    }
                }
                const root = container || document.body;
                const itemNodes = Array.from(root.querySelectorAll(
                    'li, [class*="timeline-item" i], [class*="tl-item" i], a, [role="listitem"]'
                )).filter(el => {
                    const txt = (el.innerText || '').trim();
                    return txt.length >= 3 && txt.length <= 300;
                });
                const node = itemNodes[targetIdx];
                if (node) {
                    const clickTarget = node.querySelector('a, button') || node;
                    clickTarget.scrollIntoView({ block: 'center' });
                    clickTarget.click();
                    return true;
                }
                if (targetLine) {
                    for (const el of itemNodes) {
                        if ((el.innerText || '').includes(targetLine)) {
                            const clickTarget = el.querySelector('a, button') || el;
                            clickTarget.scrollIntoView({ block: 'center' });
                            clickTarget.click();
                            return true;
                        }
                    }
                }
                return false;
            }""",
            entry["index"],
            first_line,
        )
        if not clicked:
            loc = detail_page.get_by_text(first_line or raw_text, exact=False).first
            loc.scroll_into_view_if_needed()
            loc.click()
        detail_page.wait_for_timeout(1500)

    def _click_download_ata_button(self, detail_page: Any) -> Any:
        """Clica em 'Baixar documento com capa (sem assinatura digital válida)' e captura download."""
        btn = None
        for _ in range(15):  # até ~15s caso a aba recém-aberta esteja montando a barra do documento
            btn = _first_visible(detail_page, PJE_SELECTORS["download_ata_buttons"], timeout_ms=500)
            if btn is not None:
                break
            detail_page.wait_for_timeout(500)

        if btn is None:
            # Pode estar dentro de um menu suspenso de download no painel direito
            menu_btn = _first_visible(detail_page, PJE_SELECTORS["download_menu_triggers"], timeout_ms=3000)
            if menu_btn is not None:
                menu_btn.click()
                detail_page.wait_for_timeout(600)
                btn = _first_visible(detail_page, PJE_SELECTORS["download_ata_buttons"], timeout_ms=4000)

        if btn is None:
            btn = detail_page.get_by_text(
                re.compile(r"Baixar documento com capa", re.IGNORECASE)
            ).first
            btn.wait_for(state="visible", timeout=8000)

        btn.scroll_into_view_if_needed()
        with detail_page.expect_download(timeout=120_000) as dl_info:
            btn.click()
        return dl_info.value

    def _save_ata_download(self, download: Any, final_path: str, log_cb: Callable[[str], None]) -> str:
        temp_path = f"{final_path}.part"
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass
        download.save_as(temp_path)
        if not os.path.exists(temp_path) or os.path.getsize(temp_path) == 0:
            raise RuntimeError("Download da ata gerou arquivo vazio.")
        os.replace(temp_path, final_path)
        log_cb(f"✅ Ata salva: {os.path.basename(final_path)}")
        return final_path

    def _find_tight_pauta_row(self, proc_locator: Any, process_number: str) -> Optional[Any]:
        """Encontra a linha estreita exclusiva do processo na lista da Pauta."""
        cnj_re = re.compile(r"\d{7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4}")
        best = None
        for depth in range(1, 7):
            try:
                cand = proc_locator.locator(f"xpath=ancestor::*[{depth}]")
                if cand.count() == 0:
                    break
                txt = (cand.inner_text(timeout=300) or "").strip()
                if not txt:
                    continue
                cnjs = set(cnj_re.findall(txt))
                if len(txt) > 500 or (cnjs and (len(cnjs) > 1 or process_number not in cnjs)):
                    break
                best = cand
            except Exception:
                break
        return best

    def _download_ata_from_pauta(
        self,
        page: Any,
        *,
        process_number: str,
        target_date: date,
        final_path: str,
        log_cb: Callable[[str], None],
        cancel_event: Optional[threading.Event],
    ) -> Optional[str]:
        """Localiza o processo na Pauta do dia e clica em 'Visualizar Ata' para baixar o PDF."""
        self._select_pauta_date(page, target_date, log_cb, cancel_event)

        proc_locator = page.get_by_text(process_number, exact=False).first
        if proc_locator.count() == 0 or not proc_locator.is_visible(timeout=2500):
            snap = save_diagnostic_snapshot(page, f"pje_pauta_missing_{process_number}")
            if snap:
                log_cb(f"🔎 Diagnóstico da Pauta salvo em: {snap}")
            return None

        proc_locator.scroll_into_view_if_needed()
        row = self._find_tight_pauta_row(proc_locator, process_number)

        vis_btn = None
        if row is not None:
            for sel in PJE_SELECTORS["visualizar_ata_in_row"]:
                try:
                    cand = row.locator(sel).first
                    if cand.count() > 0 and cand.is_visible(timeout=300):
                        vis_btn = cand
                        break
                except Exception:
                    continue

        # Fallback posicional: 1º botão/ícone à esquerda do número do processo na mesma linha
        if vis_btn is None and row is not None:
            try:
                proc_box = proc_locator.bounding_box()
                if proc_box is not None:
                    left_icons = []
                    cands = row.locator('button, a, [role="button"]')
                    for idx in range(min(cands.count(), 20)):
                        cand = cands.nth(idx)
                        try:
                            if not cand.is_visible(timeout=200):
                                continue
                            box = cand.bounding_box()
                            if (
                                box
                                and box["width"] > 0
                                and box["height"] > 0
                                and (box["x"] + box["width"]) <= (proc_box["x"] + 8)
                            ):
                                left_icons.append((box["x"], cand))
                        except Exception:
                            continue
                    if left_icons:
                        left_icons.sort(key=lambda pair: pair[0])
                        vis_btn = left_icons[0][1]
            except Exception:
                pass

        if vis_btn is None:
            raise RuntimeError(
                f"Ícone 'Visualizar Ata' não encontrado à esquerda do processo {process_number}."
            )

        log_cb(f"📄 Abrindo ata pela Pauta ('Visualizar Ata') para {process_number}...")
        context = page.context
        before_pages = list(context.pages)
        before_url = page.url or ""
        ata_page = None
        opened_new_tab = False
        navigated_same_tab = False

        vis_btn.scroll_into_view_if_needed()
        vis_btn.click()

        for _ in range(30):  # até 12s aguardando nova aba da ata abrir
            _check_cancelled(cancel_event)
            new_pages = [p for p in context.pages if p not in before_pages]
            if new_pages:
                ata_page = new_pages[-1]
                opened_new_tab = True
                break
            if (page.url or "") != before_url:
                ata_page = page
                navigated_same_tab = True
                break
            page.wait_for_timeout(400)

        if ata_page is None:
            raise RuntimeError(
                f"Clicar em 'Visualizar Ata' para {process_number} não abriu a aba do documento."
            )

        try:
            ata_page.wait_for_load_state("domcontentloaded", timeout=30000)
            ata_page.wait_for_timeout(1200)
            download = self._click_download_ata_button(ata_page)
            return self._save_ata_download(download, final_path, log_cb)
        finally:
            if opened_new_tab and ata_page is not page:
                try:
                    ata_page.close()
                except Exception:
                    pass
            elif navigated_same_tab and self.pauta_url:
                try:
                    page.goto(self.pauta_url, wait_until="domcontentloaded", timeout=30000)
                    self._pauta_selected_date = None
                except Exception:
                    pass

    def download_ata_for_process(
        self,
        page: Any,
        *,
        process_number: str,
        target_date: date,
        dest_dir: str,
        credentials: AutomationCredentials,
        interaction_bridge: Optional[InteractionBridge],
        log_cb: Callable[[str], None],
        cancel_event: Optional[threading.Event] = None,
    ) -> Optional[str]:
        """Baixa o PDF da ata pela Pauta de Audiências (com fallback para consulta por número)."""
        _check_cancelled(cancel_event)
        os.makedirs(dest_dir, exist_ok=True)
        final_path = os.path.join(dest_dir, build_ata_filename(process_number))

        # Reutilização idempotente se PDF válido já existir localmente
        if os.path.exists(final_path) and os.path.getsize(final_path) > 0:
            try:
                with open(final_path, "rb") as f:
                    header = f.read(5)
                if header.startswith(b"%PDF"):
                    log_cb(f"♻️ Ata já existente reutilizada: {os.path.basename(final_path)}")
                    return final_path
            except OSError:
                pass

        detail_page = None
        opened_new_tab = False
        try:
            cur_url = (page.url or "").lower()
            if self._is_on_sso(page) or "login.seam" in cur_url:
                self.ensure_logged_in(
                    page,
                    cpf=credentials.pje_cpf,
                    password=credentials.pje_password,
                    totp_secret=credentials.pje_totp_secret,
                    vara_name=credentials.pje_vara_name,
                    pje_url=credentials.pje_url,
                    judge_initials=credentials.pje_judge_initials,
                    interaction_bridge=interaction_bridge,
                    log_cb=log_cb,
                    cancel_event=cancel_event,
                )
            elif not self._is_on_pauta_audiencias(page):
                if self.pauta_url:
                    page.goto(self.pauta_url, wait_until="domcontentloaded", timeout=45000)
                    page.wait_for_timeout(1200)
                if self._is_on_sso(page) or "login.seam" in (page.url or "").lower():
                    self.ensure_logged_in(
                        page,
                        cpf=credentials.pje_cpf,
                        password=credentials.pje_password,
                        totp_secret=credentials.pje_totp_secret,
                        vara_name=credentials.pje_vara_name,
                        pje_url=credentials.pje_url,
                        judge_initials=credentials.pje_judge_initials,
                        interaction_bridge=interaction_bridge,
                        log_cb=log_cb,
                        cancel_event=cancel_event,
                    )
                elif not self._is_on_pauta_audiencias(page):
                    self._open_pauta_audiencias(page, log_cb, cancel_event)

            sigla = (credentials.pje_judge_initials or "").strip().upper()
            if sigla and self._pauta_selected_sala != sigla:
                self._select_pauta_sala(page, sigla, log_cb, cancel_event)

            # Caminho principal: Pauta de Audiências
            ata_path = self._download_ata_from_pauta(
                page,
                process_number=process_number,
                target_date=target_date,
                final_path=final_path,
                log_cb=log_cb,
                cancel_event=cancel_event,
            )
            if ata_path:
                return ata_path

            # Fallback: pesquisa rápida no canto superior direito ("Entre com o número do processo para consulta")
            log_cb(
                f"ℹ️ Processo {process_number} não encontrado na Pauta de {target_date.strftime('%d/%m/%Y')}. "
                "Tentando consulta pelo campo superior..."
            )
            opened = self._open_process_details(page, process_number, log_cb, cancel_event)
            if opened is None:
                return None
            detail_page, opened_new_tab = opened

            # Aguarda linha do tempo renderizar
            detail_page.wait_for_timeout(1500)
            entries = self._scrape_timeline_entries(detail_page)
            best_entry = select_best_hearing_timeline_entry(entries, target_date=target_date)
            if best_entry is None:
                detail_page.wait_for_timeout(2000)
                entries = self._scrape_timeline_entries(detail_page)
                best_entry = select_best_hearing_timeline_entry(entries, target_date=target_date)

            if best_entry is None:
                log_cb(f"⚠️ Ata de audiência não encontrada na linha do tempo do processo {process_number}.")
                return None

            log_cb(f"📄 Abrindo ata na linha do tempo ({process_number})...")
            self._click_timeline_entry(detail_page, best_entry)

            download = self._click_download_ata_button(detail_page)
            return self._save_ata_download(download, final_path, log_cb)

        except AutomationCancelledError:
            raise
        except Exception as exc:
            snap = save_diagnostic_snapshot(detail_page or page, f"pje_{process_number}")
            hint = f" (diagnóstico: {snap})" if snap else ""
            log_cb(
                f"⚠️ Não foi possível baixar a ata de {process_number} no PJe: {exc}{hint}. "
                "A transcrição seguirá sem a ata."
            )
            return None
        finally:
            if opened_new_tab and detail_page is not None and detail_page is not page:
                try:
                    detail_page.close()
                except Exception:
                    pass
            elif not opened_new_tab and detail_page is page and self.pauta_url:
                try:
                    if not self._is_on_pauta_audiencias(page):
                        page.goto(self.pauta_url, wait_until="domcontentloaded", timeout=30000)
                        self._pauta_selected_date = None
                except Exception:
                    pass
