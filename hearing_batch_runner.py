"""Orquestrador em pipeline paralelo (Producer-Consumer) para lote Zoom + PJe."""
from __future__ import annotations

import os
import queue
import threading
from dataclasses import dataclass
from datetime import date
from typing import Any, Callable, Dict, List, Optional, Set

from browser_session import (
    AutomationCancelledError,
    InteractionBridge,
    PersistentBrowserSession,
)
from credential_store import AutomationCredentials
from pje_downloader import PjeDownloader
from zoom_downloader import ZoomDownloader, ZoomRecordingItem


@dataclass
class BatchWorkItem:
    """Par (áudio + ata opcional) enfileirado pelo Producer para o Consumer transcrever."""

    index: int
    total: int
    recording: ZoomRecordingItem
    audio_path: str
    ata_path: Optional[str]
    part_index: int = 1
    part_total: int = 1


@dataclass
class BatchItemResult:
    """Resultado consolidado do processamento de uma audiência no lote."""

    process_label: str
    audio_path: str
    ata_path: Optional[str]
    ata_status: str  # "OK" | "Não encontrada" | "Ignorada (sem CNJ)" | "Erro"
    transcription_ok: bool
    final_output_path: Optional[str] = None
    docx_path: Optional[str] = None
    error: Optional[str] = None


class HearingBatchRunner:
    """Executa download (Zoom + PJe) em thread produtora e transcrição em thread consumidora."""

    def __init__(
        self,
        *,
        target_date: date,
        base_output_dir: str,
        credentials: AutomationCredentials,
        transcribe_item_fn: Callable[[str, str, str], Dict[str, Any]],
        interaction_bridge: Optional[InteractionBridge],
        log_cb: Callable[[str], None],
        cancel_event: Optional[threading.Event] = None,
        status_cb: Optional[Callable[[str], None]] = None,
        zoom_downloader: Optional[ZoomDownloader] = None,
        pje_downloader: Optional[PjeDownloader] = None,
        session_factory: Optional[Callable[..., Any]] = None,
    ) -> None:
        self.target_date = target_date
        self.base_output_dir = base_output_dir
        self.credentials = credentials
        self.transcribe_item_fn = transcribe_item_fn
        self.interaction_bridge = interaction_bridge
        self.log_cb = log_cb
        self.cancel_event = cancel_event
        self.status_cb = status_cb
        self.zoom_downloader = zoom_downloader or ZoomDownloader()
        self.pje_downloader = pje_downloader or PjeDownloader()
        self.session_factory = session_factory or PersistentBrowserSession

    def _set_status(self, text: str) -> None:
        if self.status_cb is not None:
            self.status_cb(text)

    def _is_cancelled(self) -> bool:
        return self.cancel_event is not None and self.cancel_event.is_set()

    def _resolve_dest_dir(self) -> str:
        base = (self.base_output_dir or "").strip() or os.path.expanduser("~/Downloads")
        if self.credentials.create_date_subfolder:
            return os.path.join(base, f"Audiencias_{self.target_date.isoformat()}")
        return base

    def run(self) -> List[BatchItemResult]:
        """Executa o fluxo completo do lote e retorna os resultados por processo."""
        dest_dir = self._resolve_dest_dir()
        os.makedirs(dest_dir, exist_ok=True)
        self.log_cb(f"📁 Pasta de destino do lote: {dest_dir}")

        work_queue: queue.Queue[Optional[BatchWorkItem]] = queue.Queue()
        results: List[BatchItemResult] = []
        results_lock = threading.Lock()
        consumer_thread: Optional[threading.Thread] = None

        def _consumer_loop() -> None:
            while True:
                work_item = work_queue.get()
                try:
                    if work_item is None:
                        break
                    if self._is_cancelled():
                        continue

                    label = work_item.recording.process_number or work_item.recording.title
                    part_tag = (
                        f" (parte {work_item.part_index}/{work_item.part_total})"
                        if work_item.part_total > 1
                        else ""
                    )
                    prefix = f"[{work_item.index}/{work_item.total} {label}{part_tag}] "
                    self._set_status(f"Transcrevendo {work_item.index}/{work_item.total}: {label}{part_tag}")
                    self.log_cb(f"\n🎙️ {prefix}Iniciando transcrição...")

                    if not work_item.recording.process_number:
                        ata_status = "Ignorada (sem CNJ)"
                    elif work_item.ata_path:
                        ata_status = "OK"
                    else:
                        ata_status = "Não encontrada"

                    try:
                        res = self.transcribe_item_fn(
                            work_item.audio_path,
                            work_item.ata_path or "",
                            prefix,
                        )
                        ok = bool(res.get("success", False))
                        with results_lock:
                            results.append(
                                BatchItemResult(
                                    process_label=label,
                                    audio_path=work_item.audio_path,
                                    ata_path=work_item.ata_path,
                                    ata_status=ata_status,
                                    transcription_ok=ok,
                                    final_output_path=res.get("final_output_path"),
                                    docx_path=res.get("docx_path"),
                                    error=res.get("error"),
                                )
                            )
                    except Exception as exc:
                        self.log_cb(f"❌ {prefix}Falha na transcrição: {exc}")
                        with results_lock:
                            results.append(
                                BatchItemResult(
                                    process_label=label,
                                    audio_path=work_item.audio_path,
                                    ata_path=work_item.ata_path,
                                    ata_status=ata_status,
                                    transcription_ok=False,
                                    error=str(exc),
                                )
                            )
                finally:
                    work_queue.task_done()

        try:
            session = self.session_factory(
                headless=self.credentials.headless,
                custom_browser_path=self.credentials.browser_executable,
                log_cb=self.log_cb,
            )
            with session:
                self._set_status("Conectando ao Zoom...")
                pages = getattr(getattr(session, "context", None), "pages", None) or []
                zoom_page = pages[0] if pages else session.new_page()

                self.zoom_downloader.ensure_logged_in(
                    zoom_page,
                    email=self.credentials.zoom_email,
                    password=self.credentials.zoom_password,
                    recordings_url=self.credentials.zoom_recordings_url,
                    interaction_bridge=self.interaction_bridge,
                    log_cb=self.log_cb,
                    cancel_event=self.cancel_event,
                )

                self._set_status(f"Listando gravações de {self.target_date.strftime('%d/%m/%Y')}...")
                items = self.zoom_downloader.list_recordings_for_date(
                    zoom_page,
                    target_date=self.target_date,
                    recordings_url=self.credentials.zoom_recordings_url,
                    log_cb=self.log_cb,
                    cancel_event=self.cancel_event,
                )

                if not items:
                    self.log_cb(
                        f"ℹ️ Nenhuma gravação encontrada no Zoom para {self.target_date.strftime('%d/%m/%Y')}."
                    )
                    return []

                if self.credentials.confirm_recordings_before_run and self.interaction_bridge is not None:
                    selected = self.interaction_bridge.request_hearing_selection(items, self.target_date)
                    if not selected:
                        self.log_cb("ℹ️ Lote cancelado ou nenhuma gravação selecionada para processamento.")
                        return []
                    items = selected

                consumer_thread = threading.Thread(target=_consumer_loop, daemon=True)
                consumer_thread.start()

                pje_page = None
                pje_logged_in = False
                pje_login_failed = False
                downloaded_atas: Dict[str, Optional[str]] = {}
                used_audio_paths: Set[str] = set()
                total = len(items)

                for idx, rec in enumerate(items, start=1):
                    if self._is_cancelled():
                        self.log_cb("⏹️ Cancelamento solicitado. Interrompendo novos downloads...")
                        break

                    label = rec.process_number or rec.title
                    self._set_status(f"Baixando áudio {idx}/{total}: {label}")
                    self.log_cb(f"\n⬇️ [{idx}/{total}] Baixando áudio do Zoom: {rec.title}")

                    try:
                        if hasattr(self.zoom_downloader, "download_audio_files"):
                            audio_paths = self.zoom_downloader.download_audio_files(
                                zoom_page,
                                item=rec,
                                dest_dir=dest_dir,
                                recordings_url=self.credentials.zoom_recordings_url,
                                target_date=self.target_date,
                                log_cb=self.log_cb,
                                cancel_event=self.cancel_event,
                                used_paths=used_audio_paths,
                            )
                        else:
                            single_path = self.zoom_downloader.download_audio_only(
                                zoom_page,
                                item=rec,
                                dest_dir=dest_dir,
                                recordings_url=self.credentials.zoom_recordings_url,
                                target_date=self.target_date,
                                log_cb=self.log_cb,
                                cancel_event=self.cancel_event,
                                used_paths=used_audio_paths,
                            )
                            audio_paths = [single_path] if single_path else []
                    except AutomationCancelledError:
                        self.log_cb("⏹️ Download no Zoom cancelado pelo usuário.")
                        break
                    except Exception as exc:
                        self.log_cb(f"❌ [{idx}/{total} {label}] Erro ao baixar áudio no Zoom: {exc}")
                        with results_lock:
                            results.append(
                                BatchItemResult(
                                    process_label=label,
                                    audio_path="",
                                    ata_path=None,
                                    ata_status="Erro",
                                    transcription_ok=False,
                                    error=str(exc),
                                )
                            )
                        continue

                    if self._is_cancelled():
                        self.log_cb("⏹️ Cancelamento solicitado após download do áudio.")
                        break

                    ata_path: Optional[str] = None
                    if rec.process_number:
                        if rec.process_number in downloaded_atas:
                            ata_path = downloaded_atas[rec.process_number]
                            if ata_path:
                                self.log_cb(
                                    f"♻️ [{idx}/{total}] Reutilizando ata já baixada para {rec.process_number}."
                                )
                        elif not pje_login_failed:
                            self._set_status(f"Baixando ata {idx}/{total}: {rec.process_number}")
                            if pje_page is None:
                                pje_page = session.new_page()
                            if not pje_logged_in:
                                try:
                                    self.pje_downloader.ensure_logged_in(
                                        pje_page,
                                        cpf=self.credentials.pje_cpf,
                                        password=self.credentials.pje_password,
                                        totp_secret=self.credentials.pje_totp_secret,
                                        vara_name=self.credentials.pje_vara_name,
                                        pje_url=self.credentials.pje_url,
                                        judge_initials=self.credentials.pje_judge_initials,
                                        interaction_bridge=self.interaction_bridge,
                                        log_cb=self.log_cb,
                                        cancel_event=self.cancel_event,
                                    )
                                    pje_logged_in = True
                                except AutomationCancelledError:
                                    self.log_cb("⏹️ Login no PJe cancelado pelo usuário.")
                                    break
                                except Exception as exc:
                                    pje_login_failed = True
                                    self.log_cb(
                                        f"⚠️ Falha no login/navegação inicial do PJe: {exc}. "
                                        "As transcrições seguirão sem as atas."
                                    )
                            if pje_logged_in:
                                try:
                                    ata_path = self.pje_downloader.download_ata_for_process(
                                        pje_page,
                                        process_number=rec.process_number,
                                        target_date=self.target_date,
                                        dest_dir=dest_dir,
                                        credentials=self.credentials,
                                        interaction_bridge=self.interaction_bridge,
                                        log_cb=self.log_cb,
                                        cancel_event=self.cancel_event,
                                    )
                                except AutomationCancelledError:
                                    self.log_cb("⏹️ Download no PJe cancelado pelo usuário.")
                                    break
                            downloaded_atas[rec.process_number] = ata_path
                    else:
                        self.log_cb(
                            f"ℹ️ [{idx}/{total}] Gravação '{rec.title}' sem nº CNJ; busca de ata no PJe ignorada."
                        )

                    part_total = len(audio_paths)
                    if part_total > 1:
                        self.log_cb(
                            f"ℹ️ [{idx}/{total} {label}] {part_total} partes de áudio serão transcritas com a mesma ata."
                        )
                    for part_idx, audio_path in enumerate(audio_paths, start=1):
                        work_queue.put(
                            BatchWorkItem(
                                index=idx,
                                total=total,
                                recording=rec,
                                audio_path=audio_path,
                                ata_path=ata_path,
                                part_index=part_idx,
                                part_total=part_total,
                            )
                        )
                    self.log_cb(
                        f"📤 [{idx}/{total} {label}] {part_total} arquivo(s) enviado(s) para a fila de transcrição."
                    )

            # A sessão do navegador já foi encerrada ao sair do `with session:`
            if consumer_thread is not None and not self._is_cancelled():
                self._set_status("Downloads concluídos; finalizando transcrições na fila...")
        finally:
            if consumer_thread is not None:
                work_queue.put(None)
                consumer_thread.join()

        self._emit_summary(results, dest_dir)
        self._set_status("")
        return results

    def _emit_summary(self, results: List[BatchItemResult], dest_dir: str) -> None:
        if not results:
            return
        total = len(results)
        ok_count = sum(1 for r in results if r.transcription_ok)
        no_ata_count = sum(1 for r in results if r.transcription_ok and not r.ata_path)
        fail_count = total - ok_count

        self.log_cb("\n" + "=" * 60)
        self.log_cb(
            f"📊 RESUMO DO LOTE ({self.target_date.strftime('%d/%m/%Y')}): "
            f"{ok_count}/{total} transcrição(ões) concluída(s) "
            f"(sem ata: {no_ata_count}, falhas: {fail_count})"
        )
        self.log_cb(f"📁 Pasta do lote: {dest_dir}")
        for idx, item in enumerate(results, start=1):
            status_icon = "✅" if item.transcription_ok else "❌"
            extra = f" — erro: {item.error}" if item.error else ""
            out_name = os.path.basename(item.final_output_path) if item.final_output_path else "-"
            docx_name = f" | DOCX: {os.path.basename(item.docx_path)}" if item.docx_path else ""
            self.log_cb(
                f"  {idx}. {status_icon} {item.process_label} | Ata: {item.ata_status} "
                f"| Saída: {out_name}{docx_name}{extra}"
            )
        self.log_cb("=" * 60)
