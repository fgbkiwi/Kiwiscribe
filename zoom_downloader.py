"""Automação de login, listagem por data e download 'Audio only' no Zoom."""
from __future__ import annotations

import json
import os
import re
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from urllib.parse import urljoin

from browser_session import (
    AutomationCancelledError,
    InteractionBridge,
    save_diagnostic_snapshot,
)

# Seletores centralizados para facilitar manutenção caso a UI do Zoom mude
ZOOM_SELECTORS: Dict[str, Any] = {
    "email_inputs": (
        'input#email',
        'input[name="email"]',
        'input[type="email"]',
        'input[autocomplete="username"]',
    ),
    "password_inputs": (
        'input#password',
        'input[name="password"]',
        'input[type="password"]',
    ),
    "cookie_dismiss_buttons": (
        '#onetrust-accept-btn-handler',
        '#onetrust-reject-all-handler',
        'button.onetrust-close-btn-handler',
        '#onetrust-consent-sdk button:has-text("Accept")',
        '#onetrust-consent-sdk button:has-text("Aceitar")',
    ),
    "next_buttons": (
        'button#signin_btn_next',
        '[data-testid="account-next-btn"]',
        'button:has-text("Next")',
        'button:has-text("Avançar")',
        'button:has-text("Continuar")',
    ),
    "submit_buttons": (
        'button#js_btn_login',
        'button#signin_btn_submit',
        '[data-testid="login-submit-btn"]',
        'button[type="submit"]',
        'button:has-text("Sign In")',
        'button:has-text("Entrar")',
        'button:has-text("Efetuar login")',
    ),
    "cloud_recordings_tabs": (
        '[role="tab"]:has-text("Cloud recordings")',
        'button:has-text("Cloud recordings")',
        'a:has-text("Cloud recordings")',
        '[role="tab"]:has-text("Gravações na nuvem")',
        'a:has-text("Gravações na nuvem")',
    ),
    "date_range_inputs": (
        'input[placeholder*=" - "]',
        'input[aria-label*="date" i]',
        'input[aria-label*="data" i]',
        '.zm-date-editor input',
        'input[value*=" - "]',
    ),
    "next_page_buttons": (
        'button[aria-label*="Next" i]:not([disabled])',
        'button[aria-label*="Próxim" i]:not([disabled])',
        '.zm-pagination button.btn-next:not([disabled])',
        '.pagination-next:not(.disabled) button',
        'a[aria-label*="Next" i]',
    ),
    "audio_only_labels": (
        r"audio\s*only",
        r"somente\s*[áa]udio",
        r"apenas\s*[áa]udio",
    ),
}

CNJ_RE = re.compile(
    r"\b(\d{7})\s*-\s*(\d{2})\s*\.\s*(\d{4})\s*\.\s*(\d)\s*\.\s*(\d{2})\s*\.\s*(\d{4})\b"
)

_EN_MONTHS = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}

_PT_MONTHS = {
    "jan": 1, "janeiro": 1,
    "fev": 2, "fevereiro": 2,
    "mar": 3, "marco": 3, "março": 3,
    "abr": 4, "abril": 4,
    "mai": 5, "maio": 5,
    "jun": 6, "junho": 6,
    "jul": 7, "julho": 7,
    "ago": 8, "agosto": 8,
    "set": 9, "setembro": 9,
    "out": 10, "outubro": 10,
    "nov": 11, "novembro": 11,
    "dez": 12, "dezembro": 12,
}

_ALL_MONTHS = {**_EN_MONTHS, **_PT_MONTHS}


@dataclass
class ZoomRecordingItem:
    """Representa uma gravação listada na galeria de gravações do Zoom."""

    title: str
    process_number: Optional[str]
    recorded_at_text: str
    recorded_date: Optional[date]
    duration_text: str
    host_text: str = ""
    detail_url: Optional[str] = None
    recording_id: Optional[str] = None
    card_index: int = 0


def extract_cnj_number(text: str) -> Optional[str]:
    """Extrai o primeiro número de processo no padrão CNJ (25 caracteres)."""
    if not text:
        return None
    match = CNJ_RE.search(text)
    if not match:
        return None
    g1, g2, g3, g4, g5, g6 = match.groups()
    return f"{g1}-{g2}.{g3}.{g4}.{g5}.{g6}"


def parse_zoom_date(text: str, *, prefer_day_first: bool = False) -> Optional[date]:
    """Converte strings de data do Zoom (EN/PT/ISO/numéricas) em datetime.date."""
    if not text:
        return None
    cleaned = " ".join(text.strip().split())

    # 1. ISO (YYYY-MM-DD...)
    iso_match = re.search(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)", cleaned)
    if iso_match:
        year, month, day = map(int, iso_match.groups())
        try:
            return date(year, month, day)
        except ValueError:
            pass

    # 2. Português: "30 de nov. de 2026" ou "30 nov 2026"
    pt_match = re.search(
        r"\b(\d{1,2})\s+(?:de\s+)?([A-Za-zÀ-ÿ]+)\.?\s+(?:de\s+)?(\d{4})\b",
        cleaned,
        flags=re.IGNORECASE,
    )
    if pt_match:
        day_s, month_s, year_s = pt_match.groups()
        month_num = _ALL_MONTHS.get(month_s.lower().rstrip("."))
        if month_num:
            try:
                return date(int(year_s), month_num, int(day_s))
            except ValueError:
                pass

    # 3. Inglês: "Nov 30, 2026" / "November 30 2026"
    en_match = re.search(
        r"\b([A-Za-zÀ-ÿ]+)\.?\s+(\d{1,2}),?\s+(\d{4})\b",
        cleaned,
        flags=re.IGNORECASE,
    )
    if en_match:
        month_s, day_s, year_s = en_match.groups()
        month_num = _ALL_MONTHS.get(month_s.lower().rstrip("."))
        if month_num:
            try:
                return date(int(year_s), month_num, int(day_s))
            except ValueError:
                pass

    # 4. Numérico: MM/DD/YYYY ou DD/MM/YYYY
    num_match = re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", cleaned)
    if num_match:
        first, second, year = map(int, num_match.groups())
        if first > 12:
            day, month = first, second
        elif second > 12:
            month, day = first, second
        elif prefer_day_first:
            day, month = first, second
        else:
            month, day = first, second
        try:
            return date(year, month, day)
        except ValueError:
            pass

    return None


def sanitize_filename_component(name: str) -> str:
    """Limpa um texto para uso seguro como componente de nome de arquivo."""
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", (name or "").strip())
    cleaned = re.sub(r"\s+", "_", cleaned)
    cleaned = re.sub(r"_+", "_", cleaned).strip("._ ")
    return cleaned or "audiencia"


def build_prefixed_audio_filename(
    process_number: Optional[str],
    title: str,
    suggested_filename: str,
    existing_paths: Optional[Set[str]] = None,
) -> str:
    """Monta nome de arquivo com o nº do processo como prefixo (25 chars iniciais para KiwiscribeWord)."""
    prefix = process_number.strip() if process_number else sanitize_filename_component(title)
    base_suggested = os.path.basename((suggested_filename or "").strip()) or "audio_only.m4a"
    safe_suggested = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", base_suggested).strip() or "audio_only.m4a"

    if safe_suggested.startswith(f"{prefix}_"):
        candidate = safe_suggested
    else:
        candidate = f"{prefix}_{safe_suggested}"

    if not existing_paths:
        return candidate

    existing_names = {os.path.basename(p).lower() for p in existing_paths}
    if candidate.lower() not in existing_names:
        return candidate

    stem, ext = os.path.splitext(candidate)
    idx = 2
    while True:
        numbered = f"{stem}_parte{idx}{ext}"
        if numbered.lower() not in existing_names:
            return numbered
        idx += 1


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


class ZoomDownloader:
    """Controlador Playwright para listar e baixar gravações 'Audio only' do Zoom."""

    def _is_recordings_ready(self, page: Any) -> bool:
        try:
            url = (page.url or "").lower()
        except Exception:
            return False
        if "zoom.us/signin" in url or "zoom.us/login" in url or "captcha" in url:
            return False
        if "/recording" not in url:
            return False
        for sel in (
            'h1:has-text("Recordings")',
            'h1:has-text("Gravações")',
            '[role="tab"]:has-text("Cloud recordings")',
            '[role="tab"]:has-text("Gravações na nuvem")',
            'input[placeholder*="Search" i]',
            'input[placeholder*="Pesquisar" i]',
        ):
            try:
                loc = page.locator(sel).first
                if loc.count() > 0 and loc.is_visible(timeout=800):
                    return True
            except Exception:
                continue
        return False

    def _has_verification_challenge(self, page: Any) -> bool:
        try:
            url = (page.url or "").lower()
            if "verify" in url or "otp" in url or "mfa" in url or "captcha" in url:
                return True
            body = (page.evaluate("() => document.body ? document.body.innerText : ''") or "").lower()
        except Exception:
            return False
        markers = (
            "verification code",
            "código de verificação",
            "enter the code",
            "two-factor",
            "autenticação de dois fatores",
            "verify you are human",
            "recaptcha",
            "hcaptcha",
            "turnstile",
            "suspicious sign-in",
        )
        return any(m in body for m in markers)

    def _dismiss_cookie_banner(
        self,
        page: Any,
        log_cb: Optional[Callable[[str], None]] = None,
    ) -> bool:
        """Fecha o banner de consentimento de cookies (OneTrust) se estiver visível."""
        btn = _first_visible(page, ZOOM_SELECTORS["cookie_dismiss_buttons"], timeout_ms=600)
        if btn is None:
            return False
        try:
            btn.click(timeout=5000)
            if log_cb is not None:
                log_cb("🍪 Banner de cookies do Zoom fechado.")
            try:
                page.locator("#onetrust-consent-sdk, #onetrust-banner-sdk").first.wait_for(
                    state="hidden", timeout=3000
                )
            except Exception:
                pass
            return True
        except Exception:
            return False

    def _safe_click_login_button(
        self,
        page: Any,
        button_loc: Any,
        fallback_input: Any = None,
        log_cb: Optional[Callable[[str], None]] = None,
    ) -> None:
        """Clica no botão de login removendo eventual overlay de cookies e com fallback Enter."""
        self._dismiss_cookie_banner(page, log_cb)
        try:
            button_loc.click(timeout=10000)
            return
        except Exception:
            self._dismiss_cookie_banner(page, log_cb)
            try:
                button_loc.click(timeout=10000)
                return
            except Exception:
                if fallback_input is not None:
                    fallback_input.press("Enter")
                else:
                    raise

    def ensure_logged_in(
        self,
        page: Any,
        *,
        email: str,
        password: str,
        recordings_url: str,
        interaction_bridge: Optional[InteractionBridge],
        log_cb: Callable[[str], None],
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        """Abre a página de gravações do Zoom e autentica se necessário."""
        _check_cancelled(cancel_event)
        target_url = (recordings_url or "https://zoom.us/recording/").strip()
        log_cb(f"🔎 Acessando gravações do Zoom: {target_url}")
        page.goto(target_url, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(1500)
        self._dismiss_cookie_banner(page, log_cb)

        if self._is_recordings_ready(page):
            log_cb("✅ Sessão do Zoom já autenticada.")
            return

        # Preenche formulário de login caso redirecionado para /signin
        email_input = _first_visible(page, ZOOM_SELECTORS["email_inputs"], timeout_ms=3000)
        if email_input is not None:
            log_cb("🔐 Realizando login no Zoom...")
            email_input.fill(email)
            pwd_input = _first_visible(page, ZOOM_SELECTORS["password_inputs"], timeout_ms=1500)
            if pwd_input is None:
                next_btn = _first_visible(page, ZOOM_SELECTORS["next_buttons"], timeout_ms=1500)
                if next_btn is not None:
                    self._safe_click_login_button(
                        page, next_btn, fallback_input=email_input, log_cb=log_cb
                    )
                else:
                    email_input.press("Enter")

                combined_pwd_sel = ", ".join(ZOOM_SELECTORS["password_inputs"])
                try:
                    page.locator(combined_pwd_sel).first.wait_for(state="visible", timeout=10000)
                except Exception:
                    pass
                pwd_input = _first_visible(page, ZOOM_SELECTORS["password_inputs"], timeout_ms=2000)

            if pwd_input is not None:
                pwd_input.fill(password)
                submit_btn = _first_visible(page, ZOOM_SELECTORS["submit_buttons"], timeout_ms=2500)
                if submit_btn is not None:
                    self._safe_click_login_button(
                        page, submit_btn, fallback_input=pwd_input, log_cb=log_cb
                    )
                else:
                    pwd_input.press("Enter")
            else:
                submit_btn = _first_visible(page, ZOOM_SELECTORS["submit_buttons"], timeout_ms=2500)
                if submit_btn is not None:
                    self._safe_click_login_button(
                        page, submit_btn, fallback_input=email_input, log_cb=log_cb
                    )
                else:
                    page.keyboard.press("Enter")

            # Aguarda redirecionamento ou desafio de verificação
            for _ in range(20):
                _check_cancelled(cancel_event)
                if self._is_recordings_ready(page):
                    log_cb("✅ Login no Zoom concluído.")
                    return
                if self._has_verification_challenge(page):
                    break
                page.wait_for_timeout(600)

        if self._is_recordings_ready(page):
            log_cb("✅ Login no Zoom concluído.")
            return

        # Se houver CAPTCHA, OTP por e-mail ou verificação manual, pede ajuda ao usuário
        if interaction_bridge is not None:
            log_cb("⏸️ Zoom solicitou verificação manual (CAPTCHA/código/confirmação).")
            confirmed = interaction_bridge.request_manual_action(
                "Verificação no Zoom necessária",
                "Conclua a verificação solicitada pelo Zoom (CAPTCHA, código enviado por e-mail "
                "ou autenticação adicional) na janela do navegador aberta.\n\n"
                "Quando a página de gravações ('Recordings') carregar, clique em OK para continuar.",
            )
            if not confirmed:
                raise AutomationCancelledError("Login no Zoom cancelado pelo usuário.")

            if not self._is_recordings_ready(page):
                page.goto(target_url, wait_until="domcontentloaded", timeout=45000)
                page.wait_for_timeout(1500)

        if not self._is_recordings_ready(page):
            snap = save_diagnostic_snapshot(page, "zoom_login_failed")
            raise RuntimeError(
                "Não foi possível acessar a página de gravações do Zoom após o login."
                + (f" Diagnóstico salvo em: {snap}" if snap else "")
            )
        log_cb("✅ Página de gravações do Zoom carregada.")

    def _apply_date_filter(self, page: Any, target_date: date, log_cb: Callable[[str], None]) -> bool:
        """Tenta preencher o filtro de intervalo de datas do Zoom para o dia escolhido."""
        date_input = _first_visible(page, ZOOM_SELECTORS["date_range_inputs"], timeout_ms=2000)
        if date_input is not None:
            try:
                current_val = (date_input.input_value() or "").strip()
                prefer_day_first = False
                m = re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", current_val)
                if m and int(m.group(1)) > 12:
                    prefer_day_first = True

                date_str = (
                    target_date.strftime("%d/%m/%Y")
                    if prefer_day_first
                    else target_date.strftime("%m/%d/%Y")
                )
                range_str = f"{date_str} - {date_str}"
                log_cb(f"📅 Aplicando filtro de data no Zoom: {range_str}")
                date_input.click()
                date_input.fill("")
                date_input.fill(range_str)
                date_input.press("Enter")
                page.wait_for_timeout(1200)
                try:
                    page.keyboard.press("Escape")
                except Exception:
                    pass
                page.wait_for_timeout(1200)
                return True
            except Exception:
                return False

        # Fallback: seletor de intervalo com dois inputs separados (início e fim)
        try:
            date_inputs = []
            inputs = page.locator("input")
            for idx in range(min(inputs.count(), 40)):
                inp = inputs.nth(idx)
                try:
                    if not inp.is_visible(timeout=200):
                        continue
                    val = (inp.input_value() or "").strip()
                    if re.fullmatch(r"\d{1,2}/\d{1,2}/\d{4}", val):
                        date_inputs.append((inp, val))
                except Exception:
                    continue

            if len(date_inputs) >= 2:
                prefer_day_first = False
                for _, val in date_inputs[:2]:
                    m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", val)
                    if m and int(m.group(1)) > 12:
                        prefer_day_first = True
                        break
                date_str = (
                    target_date.strftime("%d/%m/%Y")
                    if prefer_day_first
                    else target_date.strftime("%m/%d/%Y")
                )
                log_cb(f"📅 Aplicando filtro de data no Zoom: {date_str} - {date_str}")
                for inp, _ in date_inputs[:2]:
                    inp.click()
                    inp.fill("")
                    inp.fill(date_str)
                    inp.press("Enter")
                page.wait_for_timeout(1200)
                try:
                    page.keyboard.press("Escape")
                except Exception:
                    pass
                page.wait_for_timeout(1200)
                return True
        except Exception:
            pass
        return False

    def _extract_items_from_xhr_payloads(
        self,
        payloads: List[Any],
        prefer_day_first: bool = False,
    ) -> Dict[str, Dict[str, str]]:
        """Extrai metadados auxiliares (detail_url, id, duration) de respostas JSON do Zoom."""
        meta_by_key: Dict[str, Dict[str, str]] = {}

        def _walk(node: Any) -> None:
            if isinstance(node, list):
                for item in node:
                    _walk(item)
                return
            if not isinstance(node, dict):
                return

            topic = node.get("topic") or node.get("meeting_topic") or node.get("title")
            start_time = node.get("start_time") or node.get("recording_start") or node.get("displayStartTime")
            rec_id = node.get("uuid") or node.get("id") or node.get("meeting_id")
            detail_url = node.get("detail_url") or node.get("recording_play_passcode") or node.get("share_url")
            if topic and start_time:
                key = f"{str(topic).strip()}|{str(start_time).strip()[:16]}"
                meta_by_key[key] = {
                    "topic": str(topic).strip(),
                    "start_time": str(start_time).strip(),
                    "recording_id": str(rec_id or ""),
                    "detail_url": str(detail_url or ""),
                }
            for val in node.values():
                if isinstance(val, (dict, list)):
                    _walk(val)

        for payload in payloads:
            _walk(payload)
        return meta_by_key

    def _scrape_current_page_cards(self, page: Any, prefer_day_first: bool = False) -> List[ZoomRecordingItem]:
        """Extrai cartões (modo galeria) ou linhas (modo lista) visíveis na página do Zoom."""
        raw_items: List[Dict[str, Any]] = page.evaluate(
            r"""() => {
                const results = [];
                const seenNodes = new Set();
                const durationRe = /\b\d{2}:\d{2}:\d{2}\b/;
                const dateLineRe = /(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec|Fev|Abr|Mai|Ago|Set|Out|Dez|Janeiro|Fevereiro|Mar[çc]o|Abril|Maio|Junho|Julho|Agosto|Setembro|Outubro|Novembro|Dezembro|\d{1,2}\/\d{1,2}\/\d{4}|\d{4}-\d{2}-\d{2})/i;

                // 1) Busca links de detalhes de gravação em cards da galeria ou tabela
                const candidates = Array.from(document.querySelectorAll(
                    '[class*="recording-card" i], [class*="grid-item" i], [class*="card-item" i], .zm-card, li[class*="card" i], tr'
                ));

                // Fallback: qualquer bloco contendo duração HH:MM:SS + link ou texto de data
                const extraBlocks = Array.from(document.querySelectorAll('div, li, article')).filter(el => {
                    const txt = (el.innerText || '').trim();
                    if (!txt || txt.length > 600) return false;
                    if (!durationRe.test(txt) || !dateLineRe.test(txt)) return false;
                    // Prefere o container mais interno que tem título + data + duração
                    const childMatches = Array.from(el.children).some(ch => {
                        const ct = (ch.innerText || '').trim();
                        return durationRe.test(ct) && dateLineRe.test(ct);
                    });
                    return !childMatches;
                });

                for (const el of [...candidates, ...extraBlocks]) {
                    if (seenNodes.has(el)) continue;
                    const text = (el.innerText || '').trim();
                    if (!text || text.length > 700) continue;
                    if (!dateLineRe.test(text)) continue;

                    const lines = text.split('\n').map(l => l.trim()).filter(Boolean);
                    if (!lines.length) continue;

                    // Evita cabeçalho de tabela
                    if (el.tagName === 'TR' && el.querySelector('th')) continue;

                    // Procura link para página de detalhes da gravação
                    let detailHref = '';
                    const links = Array.from(el.querySelectorAll('a[href]'));
                    for (const a of links) {
                        const href = a.getAttribute('href') || '';
                        if (href && !href.startsWith('#') && !href.startsWith('javascript:')) {
                            detailHref = href;
                            break;
                        }
                    }

                    // Ignora blocos sem duração nem link nem nº CNJ (provavelmente widgets externos)
                    const durMatch = text.match(durationRe);
                    if (!durMatch && !detailHref && !/\d{7}-\d{2}\.\d{4}/.test(text)) continue;

                    seenNodes.add(el);

                    // Identifica título, data e host
                    let title = '';
                    let dateText = '';
                    let hostText = '';
                    let durationText = durMatch ? durMatch[0] : '';

                    // Se houver link com texto de título (não só duração)
                    for (const a of links) {
                        const lt = (a.innerText || '').trim();
                        if (lt && !durationRe.test(lt) && lt.length >= 3) {
                            title = lt;
                            break;
                        }
                    }

                    for (const line of lines) {
                        if (durationRe.test(line) && line.length <= 15) continue;
                        if (/^\d+$/.test(line)) continue; // contador de visualizações
                        if (!dateText && dateLineRe.test(line)) {
                            dateText = line;
                            continue;
                        }
                        if (!title) {
                            title = line;
                        } else if (!hostText && line !== title) {
                            hostText = line;
                        }
                    }

                    if (title && dateText) {
                        results.push({
                            title,
                            dateText,
                            durationText,
                            hostText,
                            detailHref,
                        });
                    }
                }
                return results;
            }"""
        )

        items: List[ZoomRecordingItem] = []
        base_url = page.url or "https://zoom.us/recording/"
        for idx, raw in enumerate(raw_items or []):
            title = str(raw.get("title") or "").strip()
            recorded_at_text = str(raw.get("dateText") or "").strip()
            duration_text = str(raw.get("durationText") or "").strip()
            host_text = str(raw.get("hostText") or "").strip()
            href = str(raw.get("detailHref") or "").strip()
            detail_url = urljoin(base_url, href) if href else None
            proc_no = extract_cnj_number(title)
            rec_date = parse_zoom_date(recorded_at_text, prefer_day_first=prefer_day_first)

            items.append(
                ZoomRecordingItem(
                    title=title,
                    process_number=proc_no,
                    recorded_at_text=recorded_at_text,
                    recorded_date=rec_date,
                    duration_text=duration_text,
                    host_text=host_text,
                    detail_url=detail_url,
                    card_index=idx,
                )
            )
        return items

    def _wait_for_gallery_load(
        self,
        page: Any,
        *,
        prefer_day_first: bool = False,
        cancel_event: Optional[threading.Event] = None,
    ) -> List[ZoomRecordingItem]:
        """Aguarda a galeria SPA do Zoom renderizar cartões ou estado explicitamente vazio."""
        empty_markers = (
            "no cloud recordings",
            "no recordings",
            "nenhuma gravação",
            "sem gravações",
        )
        for _ in range(16):
            _check_cancelled(cancel_event)
            items = self._scrape_current_page_cards(page, prefer_day_first=prefer_day_first)
            if items:
                return items
            try:
                body_text = (
                    page.evaluate("() => (document.body && document.body.innerText ? document.body.innerText : '')")
                    or ""
                ).lower()
                if any(marker in body_text for marker in empty_markers):
                    return []
            except Exception:
                pass
            page.wait_for_timeout(500)
        return self._scrape_current_page_cards(page, prefer_day_first=prefer_day_first)

    def list_recordings_for_date(
        self,
        page: Any,
        *,
        target_date: date,
        recordings_url: str,
        log_cb: Callable[[str], None],
        cancel_event: Optional[threading.Event] = None,
    ) -> List[ZoomRecordingItem]:
        """Lista e filtra as gravações do Zoom correspondentes à data escolhida."""
        _check_cancelled(cancel_event)

        xhr_payloads: List[Any] = []

        def _on_response(resp: Any) -> None:
            try:
                url_low = (resp.url or "").lower()
                if "recording" not in url_low and "list" not in url_low:
                    return
                ctype = (resp.headers.get("content-type") or "").lower()
                if "json" not in ctype:
                    return
                xhr_payloads.append(resp.json())
            except Exception:
                pass

        page.on("response", _on_response)
        try:
            target_url = (recordings_url or "https://zoom.us/recording/").strip()
            if "/recording" not in (page.url or "").lower() or "/detail" in (page.url or "").lower():
                page.goto(target_url, wait_until="domcontentloaded", timeout=45000)
                page.wait_for_timeout(1500)

            cloud_tab = _first_visible(page, ZOOM_SELECTORS["cloud_recordings_tabs"], timeout_ms=2000)
            if cloud_tab is not None:
                try:
                    cloud_tab.click()
                    page.wait_for_timeout(1000)
                except Exception:
                    pass

            date_input = _first_visible(page, ZOOM_SELECTORS["date_range_inputs"], timeout_ms=2000)
            prefer_day_first = False
            if date_input is not None:
                try:
                    cur = date_input.input_value() or ""
                    m = re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", cur)
                    if m and int(m.group(1)) > 12:
                        prefer_day_first = True
                except Exception:
                    pass

            self._apply_date_filter(page, target_date, log_cb)

            # Varre paginação até esgotar ou até encontrar apenas datas anteriores
            collected: List[ZoomRecordingItem] = []
            seen_keys: Set[str] = set()
            seen_dates: Set[date] = set()
            total_scraped_count = 0

            for page_num in range(1, 15):
                _check_cancelled(cancel_event)
                if page_num == 1:
                    page_items = self._wait_for_gallery_load(
                        page, prefer_day_first=prefer_day_first, cancel_event=cancel_event
                    )
                else:
                    page_items = self._scrape_current_page_cards(page, prefer_day_first=prefer_day_first)

                total_scraped_count += len(page_items)
                older_only = bool(page_items)
                for item in page_items:
                    if item.recorded_date is not None:
                        seen_dates.add(item.recorded_date)
                    if item.recorded_date is None or item.recorded_date >= target_date:
                        older_only = False
                    if item.recorded_date != target_date:
                        continue
                    dedup_key = item.detail_url or item.recording_id or f"{item.title}|{item.recorded_at_text}"
                    if dedup_key in seen_keys:
                        continue
                    seen_keys.add(dedup_key)
                    collected.append(item)

                if older_only:
                    break

                next_btn = _first_visible(page, ZOOM_SELECTORS["next_page_buttons"], timeout_ms=1000)
                if next_btn is None:
                    break
                try:
                    next_btn.click()
                    page.wait_for_timeout(1400)
                except Exception:
                    break

            # Enriquece se capturamos payloads JSON (útil para diagnóstico/IDs)
            _ = self._extract_items_from_xhr_payloads(xhr_payloads, prefer_day_first=prefer_day_first)
            log_cb(
                f"📋 Zoom: {len(collected)} gravação(ões) encontrada(s) para {target_date.strftime('%d/%m/%Y')}."
            )
            if len(collected) == 0:
                if total_scraped_count > 0:
                    dates_preview = ", ".join(
                        d.strftime("%d/%m/%Y") for d in sorted(seen_dates, reverse=True)[:5]
                    ) or "datas não reconhecidas"
                    log_cb(
                        f"ℹ️ Galeria do Zoom exibiu {total_scraped_count} gravação(ões) em outras datas "
                        f"({dates_preview}), mas nenhuma em {target_date.strftime('%d/%m/%Y')}."
                    )
                else:
                    snap = save_diagnostic_snapshot(page, "zoom_gallery_empty")
                    log_cb(
                        "⚠️ Nenhum cartão de gravação foi lido na página do Zoom."
                        + (f" Diagnóstico salvo em: {snap}" if snap else "")
                    )
            return collected
        finally:
            try:
                page.remove_listener("response", _on_response)
            except Exception:
                pass

    def _open_recording_detail(
        self,
        page: Any,
        item: ZoomRecordingItem,
        recordings_url: str,
        target_date: date,
        log_cb: Callable[[str], None],
    ) -> Tuple[Any, bool]:
        """Abre a página de detalhes da gravação. Retorna (detail_page, opened_new_tab)."""
        if item.detail_url:
            page.goto(item.detail_url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(1500)
            return page, False

        # Garante que estamos na galeria
        if "/recording" not in (page.url or "").lower() or "/detail" in (page.url or "").lower():
            page.goto(recordings_url or "https://zoom.us/recording/", wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(1200)
            self._apply_date_filter(page, target_date, log_cb)

        # Clica no título ou cartão correspondente
        context = page.context
        target_loc = page.get_by_text(item.title, exact=True).first
        if target_loc.count() == 0:
            target_loc = page.get_by_text(item.title, exact=False).first
        if target_loc.count() == 0:
            raise RuntimeError(f"Cartão '{item.title}' não encontrado na galeria do Zoom.")

        target_loc.scroll_into_view_if_needed()
        try:
            with context.expect_page(timeout=4000) as popup_info:
                target_loc.click()
            popup = popup_info.value
            popup.wait_for_load_state("domcontentloaded", timeout=30000)
            popup.wait_for_timeout(1500)
            return popup, True
        except Exception:
            page.wait_for_timeout(1800)
            return page, False

    def _dismiss_bulk_download_modal(self, page: Any) -> bool:
        """Fecha o modal 'Download recording files' caso tenha sido aberto acidentalmente."""
        try:
            modal = page.get_by_text(
                re.compile(r"Download recording files|Each file will be downloaded separately", re.IGNORECASE)
            ).first
            if modal.count() > 0 and modal.is_visible(timeout=400):
                for cancel_sel in (
                    'button:has-text("Cancel")',
                    'button:has-text("Cancelar")',
                    '[aria-label="Close"]',
                ):
                    try:
                        btn = page.locator(cancel_sel).first
                        if btn.count() > 0 and btn.is_visible(timeout=400):
                            btn.click()
                            page.wait_for_timeout(300)
                            return True
                    except Exception:
                        continue
        except Exception:
            pass
        return False

    def _find_narrow_file_row(self, audio_label: Any) -> Optional[Any]:
        """Retorna a linha estreita exclusiva do item 'Audio only', evitando o card externo."""
        forbidden_markers = (
            "shared screen",
            "gallery view",
            "audio transcript",
            "copy shareable link",
            "add to zoom clips",
            "the recording includes",
            "tela compartilhada",
            "exibição de galeria",
            "transcrição",
            "copiar link",
            "gravação inclui",
            "download recording files",
        )
        best = None
        for depth in range(1, 7):
            try:
                cand = audio_label.locator(f"xpath=ancestor::*[{depth}]")
                if cand.count() == 0:
                    break
                txt = (cand.inner_text(timeout=400) or "").strip()
                low = txt.lower()
                if not txt:
                    continue
                if len(txt) > 180 or any(marker in low for marker in forbidden_markers):
                    break
                best = cand
            except Exception:
                break
        return best

    def _save_zoom_download(
        self,
        download: Any,
        *,
        item: ZoomRecordingItem,
        dest_dir: str,
        log_cb: Callable[[str], None],
        used_paths: Optional[Set[str]] = None,
    ) -> str:
        """Salva o objeto Download do Playwright com prefixo CNJ de forma atômica."""
        suggested = download.suggested_filename or "audio_only.m4a"
        batch_used_names = {os.path.basename(p) for p in used_paths} if used_paths else None
        target_filename = build_prefixed_audio_filename(
            item.process_number,
            item.title,
            suggested,
            existing_paths=batch_used_names,
        )
        final_path = os.path.join(dest_dir, target_filename)

        if os.path.exists(final_path) and os.path.getsize(final_path) > 0 and (
            used_paths is None or final_path not in used_paths
        ):
            try:
                download.cancel()
            except Exception:
                pass
            log_cb(f"♻️ Áudio já existente reutilizado: {os.path.basename(final_path)}")
            if used_paths is not None:
                used_paths.add(final_path)
            return final_path

        temp_path = f"{final_path}.part"
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass

        log_cb(f"⬇️ Baixando áudio: {target_filename}...")
        download.save_as(temp_path)
        if not os.path.exists(temp_path) or os.path.getsize(temp_path) == 0:
            raise RuntimeError(f"Download de '{target_filename}' resultou em arquivo vazio.")

        os.replace(temp_path, final_path)
        if used_paths is not None:
            used_paths.add(final_path)
        log_cb(f"✅ Áudio salvo: {os.path.basename(final_path)}")
        return final_path

    def _download_single_audio_label(
        self,
        detail_page: Any,
        audio_label: Any,
        *,
        item: ZoomRecordingItem,
        dest_dir: str,
        log_cb: Callable[[str], None],
        cancel_event: Optional[threading.Event] = None,
        used_paths: Optional[Set[str]] = None,
    ) -> str:
        """Baixa um único item 'Audio only' (via ícone na linha estreita ou aba do player)."""
        _check_cancelled(cancel_event)
        self._dismiss_bulk_download_modal(detail_page)
        audio_label.wait_for(state="visible", timeout=20000)
        audio_label.scroll_into_view_if_needed()

        # Passo A: move o mouse sobre 'Audio only' / linha estreita para revelar os 3 ícones à direita
        narrow_row = self._find_narrow_file_row(audio_label)
        try:
            audio_label.hover()
            if narrow_row is not None:
                narrow_row.hover()
            detail_page.wait_for_timeout(400)
        except Exception:
            pass

        if narrow_row is not None:
            explicit_selectors = (
                'a[download]',
                'a[href*="download" i]',
                'button[aria-label*="download" i]',
                'a[aria-label*="download" i]',
                '[title*="download" i]',
                '[data-tooltip*="download" i]',
                '[aria-label*="baixar" i]',
                '[title*="baixar" i]',
                '[data-tooltip*="baixar" i]',
                '[class*="download" i]',
            )
            for dl_sel in explicit_selectors:
                try:
                    dl_btn = narrow_row.locator(dl_sel).first
                    if dl_btn.count() > 0 and dl_btn.is_visible(timeout=400):
                        with detail_page.expect_download(timeout=20000) as dl_info:
                            dl_btn.click()
                        log_cb("🎯 Download direto acionado pelo ícone da linha 'Audio only'.")
                        return self._save_zoom_download(
                            dl_info.value,
                            item=item,
                            dest_dir=dest_dir,
                            log_cb=log_cb,
                            used_paths=used_paths,
                        )
                except Exception:
                    self._dismiss_bulk_download_modal(detail_page)

            # Fallback posicional dentro da linha estreita: 1º ícone à direita do rótulo 'Audio only'
            try:
                label_box = audio_label.bounding_box()
                if label_box is not None:
                    right_threshold = label_box["x"] + (label_box["width"] / 2.0)
                    right_icons = []
                    for icon_sel in ('button, a, [role="button"]', 'i, svg'):
                        candidates = narrow_row.locator(icon_sel)
                        for i in range(min(candidates.count(), 15)):
                            cand = candidates.nth(i)
                            try:
                                if not cand.is_visible(timeout=200):
                                    continue
                                box = cand.bounding_box()
                                if box and box["width"] > 0 and box["height"] > 0 and box["x"] > right_threshold:
                                    right_icons.append((box["x"], cand))
                            except Exception:
                                continue
                        if right_icons:
                            break
                    if right_icons:
                        right_icons.sort(key=lambda pair: pair[0])
                        first_icon = right_icons[0][1]
                        with detail_page.expect_download(timeout=20000) as dl_info:
                            first_icon.click()
                        log_cb("🎯 Download direto acionado pelo ícone da linha 'Audio only'.")
                        return self._save_zoom_download(
                            dl_info.value,
                            item=item,
                            dest_dir=dest_dir,
                            log_cb=log_cb,
                            used_paths=used_paths,
                        )
            except Exception:
                self._dismiss_bulk_download_modal(detail_page)

        # Passo B: clicar no link 'Audio only' (pode baixar direto ou abrir aba/página do player)
        clickable = audio_label
        try:
            link_ancestor = audio_label.locator("xpath=ancestor-or-self::a[1]")
            if link_ancestor.count() > 0:
                clickable = link_ancestor.first
        except Exception:
            pass

        captured_downloads: List[Any] = []

        def _on_download(dl: Any) -> None:
            captured_downloads.append(dl)

        context = detail_page.context
        before_pages = list(context.pages)
        before_url = detail_page.url or ""
        player_page = None
        opened_player_tab = False
        navigated_same_tab = False

        detail_page.on("download", _on_download)
        try:
            clickable.click()
            for _ in range(60):  # até 12s
                _check_cancelled(cancel_event)
                if captured_downloads:
                    break
                current_pages = list(context.pages)
                new_pages = [p for p in current_pages if p not in before_pages]
                if new_pages:
                    player_page = new_pages[-1]
                    opened_player_tab = True
                    break
                if (detail_page.url or "") != before_url:
                    player_page = detail_page
                    navigated_same_tab = True
                    break
                detail_page.wait_for_timeout(200)
        finally:
            try:
                detail_page.remove_listener("download", _on_download)
            except Exception:
                pass

        try:
            if captured_downloads:
                return self._save_zoom_download(
                    captured_downloads[0],
                    item=item,
                    dest_dir=dest_dir,
                    log_cb=log_cb,
                    used_paths=used_paths,
                )

            if player_page is None:
                raise RuntimeError(
                    "Clicar em 'Audio only' não iniciou download nem abriu a página do player."
                )

            player_page.wait_for_load_state("domcontentloaded", timeout=30000)
            player_dl_selectors = (
                'button:has-text("Download")',
                'a:has-text("Download")',
                '[role="button"]:has-text("Download")',
                'button:has-text("Baixar")',
                'a:has-text("Baixar")',
                '[role="button"]:has-text("Baixar")',
                '[aria-label*="Download" i]',
                '[aria-label*="Baixar" i]',
                'a[download]',
            )

            dl_btn = None
            for _ in range(30):  # até 15s para o botão Download (XX MB) aparecer
                _check_cancelled(cancel_event)
                dl_btn = _first_visible(player_page, player_dl_selectors, timeout_ms=400)
                if dl_btn is not None:
                    break
                player_page.wait_for_timeout(500)

            if dl_btn is None:
                raise RuntimeError(
                    "Botão 'Download' não encontrado na aba do player de áudio do Zoom."
                )

            dl_btn.scroll_into_view_if_needed()
            with player_page.expect_download(timeout=60000) as dl_info:
                dl_btn.click()

            return self._save_zoom_download(
                dl_info.value,
                item=item,
                dest_dir=dest_dir,
                log_cb=log_cb,
                used_paths=used_paths,
            )
        finally:
            if opened_player_tab and player_page is not None and player_page is not detail_page:
                try:
                    player_page.close()
                except Exception:
                    pass
            elif navigated_same_tab:
                try:
                    detail_page.go_back(wait_until="domcontentloaded", timeout=20000)
                    detail_page.wait_for_timeout(1000)
                except Exception:
                    pass

    def download_audio_files(
        self,
        page: Any,
        *,
        item: ZoomRecordingItem,
        dest_dir: str,
        recordings_url: str,
        target_date: date,
        log_cb: Callable[[str], None],
        cancel_event: Optional[threading.Event] = None,
        used_paths: Optional[Set[str]] = None,
    ) -> List[str]:
        """Baixa todos os arquivos 'Audio only' da gravação (inclui Recording 1, 2...)."""
        _check_cancelled(cancel_event)
        os.makedirs(dest_dir, exist_ok=True)

        detail_page = page
        opened_new_tab = False
        downloaded_paths: List[str] = []
        label_regex = re.compile("|".join(ZOOM_SELECTORS["audio_only_labels"]), re.IGNORECASE)

        try:
            detail_page, opened_new_tab = self._open_recording_detail(
                page, item, recordings_url, target_date, log_cb
            )
            _check_cancelled(cancel_event)

            all_audio_labels = detail_page.get_by_text(label_regex)
            all_audio_labels.first.wait_for(state="visible", timeout=20000)
            total_parts = all_audio_labels.count()
            if total_parts > 1:
                log_cb(f"🔊 {total_parts} parte(s) 'Audio only' encontrada(s) para '{item.title}'.")

            for idx in range(total_parts):
                _check_cancelled(cancel_event)
                part_label = detail_page.get_by_text(label_regex).nth(idx)
                saved = self._download_single_audio_label(
                    detail_page,
                    part_label,
                    item=item,
                    dest_dir=dest_dir,
                    log_cb=log_cb,
                    cancel_event=cancel_event,
                    used_paths=used_paths,
                )
                downloaded_paths.append(saved)

            return downloaded_paths

        except AutomationCancelledError:
            raise
        except Exception as exc:
            snap = save_diagnostic_snapshot(
                detail_page, f"zoom_{item.process_number or item.card_index}"
            )
            hint = f" (diagnóstico: {snap})" if snap else ""
            raise RuntimeError(f"Falha ao baixar áudio de '{item.title}' no Zoom: {exc}{hint}") from exc
        finally:
            if opened_new_tab and detail_page is not page:
                try:
                    detail_page.close()
                except Exception:
                    pass

    def download_audio_only(
        self,
        page: Any,
        *,
        item: ZoomRecordingItem,
        dest_dir: str,
        recordings_url: str,
        target_date: date,
        log_cb: Callable[[str], None],
        cancel_event: Optional[threading.Event] = None,
        used_paths: Optional[Set[str]] = None,
    ) -> str:
        """Compatibilidade: baixa o arquivo 'Audio only' da gravação e retorna o primeiro caminho."""
        paths = self.download_audio_files(
            page,
            item=item,
            dest_dir=dest_dir,
            recordings_url=recordings_url,
            target_date=target_date,
            log_cb=log_cb,
            cancel_event=cancel_event,
            used_paths=used_paths,
        )
        return paths[0]
