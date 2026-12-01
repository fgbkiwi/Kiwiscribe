"""Testes unitários e smoke tests PyQt6 para o módulo de download Zoom + PJe."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from datetime import date
from unittest import mock

# Garante execução headless do Qt em ambientes sem display
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import credential_store
from browser_session import InteractionBridge
from credential_store import (
    AutomationCredentials,
    CredentialStorageError,
    clean_cpf,
    generate_totp_code,
    load_automation_config,
    normalize_totp_secret,
    save_automation_config,
)
from hearing_batch_runner import HearingBatchRunner
from pje_downloader import (
    build_ata_filename,
    compute_month_delta,
    matches_judge_room,
    matches_target_vara,
    parse_pje_calendar_month_year,
    select_best_hearing_timeline_entry,
)
from zoom_downloader import (
    ZoomRecordingItem,
    build_prefixed_audio_filename,
    extract_cnj_number,
    parse_zoom_date,
)


class _FakeMemoryKeyring:
    def __init__(self) -> None:
        self.storage: dict[tuple[str, str], str] = {}

    def get_keyring(self):
        class _ActiveVault:
            pass
        _ActiveVault.__module__ = "keyring.backends.SecretService"
        _ActiveVault.__name__ = "Keyring"
        return _ActiveVault()

    def get_password(self, service: str, username: str):
        return self.storage.get((service, username))

    def set_password(self, service: str, username: str, password: str):
        self.storage[(service, username)] = password

    def delete_password(self, service: str, username: str):
        self.storage.pop((service, username), None)


class _FakeFailKeyring:
    def get_keyring(self):
        class _FailVault:
            pass
        _FailVault.__module__ = "keyring.backends.fail"
        _FailVault.__name__ = "Keyring"
        return _FailVault()


class CredentialStoreTests(unittest.TestCase):
    def test_clean_cpf(self):
        self.assertEqual(clean_cpf("123.456.789-01"), "12345678901")
        self.assertEqual(clean_cpf(" 000 111 222-33 "), "00011122233")
        self.assertEqual(clean_cpf(""), "")

    def test_normalize_totp_secret_base32_and_otpauth(self):
        self.assertEqual(normalize_totp_secret(" jbsw y3dp-ehpk 3pxp "), "JBSWY3DPEHPK3PXP")
        uri = "otpauth://totp/PJe:12345678901?secret=jbswy3dpehpk3pxp&issuer=PJe"
        self.assertEqual(normalize_totp_secret(uri), "JBSWY3DPEHPK3PXP")

        with self.assertRaises(ValueError):
            normalize_totp_secret("")
        with self.assertRaises(ValueError):
            normalize_totp_secret("INVALID_1_0_9!")
        with self.assertRaises(ValueError):
            normalize_totp_secret("otpauth://totp/PJe?issuer=PJe")

    def test_generate_totp_code(self):
        # Segredo legado de 80 bits (16 chars Base32)
        code80, remaining80 = generate_totp_code("JBSWY3DPEHPK3PXP", min_remaining_seconds=1)
        self.assertEqual(len(code80), 6)
        self.assertTrue(code80.isdigit())
        self.assertGreaterEqual(remaining80, 1)
        self.assertLessEqual(remaining80, 30)

        # Segredo padrão de 160 bits (32 chars Base32)
        code160, remaining160 = generate_totp_code("JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP", min_remaining_seconds=1)
        self.assertEqual(len(code160), 6)
        self.assertTrue(code160.isdigit())
        self.assertGreaterEqual(remaining160, 1)
        self.assertLessEqual(remaining160, 30)

        # Segredo muito curto (< 80 bits) deve falhar com ValueError
        with self.assertRaises(ValueError):
            generate_totp_code("JBSWY3DP", min_remaining_seconds=1)

    def test_secrets_stored_in_keyring_never_in_json(self):
        fake_vault = _FakeMemoryKeyring()
        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": tmpdir, "HOME": tmpdir}, clear=False):
                with mock.patch.object(credential_store, "keyring", fake_vault):
                    save_automation_config(
                        {
                            "zoom_email": "vara9@trt10.jus.br",
                            "pje_cpf": "12345678901",
                            "zoom_password": "secret-should-not-hit-json",
                            "pje_password": "another-secret",
                            "pje_totp_secret": "JBSWY3DPEHPK3PXP",
                        }
                    )
                    credential_store.set_secret("zoom_password", "zoom-pass-123")
                    credential_store.set_secret("pje_password", "pje-pass-456")
                    credential_store.set_secret("pje_totp_secret", "JBSWY3DPEHPK3PXP")

                    cfg_path = credential_store.get_automation_config_path()
                    with open(cfg_path, "r", encoding="utf-8") as f:
                        raw_json = f.read()
                    parsed = json.loads(raw_json)

                    self.assertEqual(parsed["zoom_email"], "vara9@trt10.jus.br")
                    self.assertNotIn("zoom_password", parsed)
                    self.assertNotIn("pje_password", parsed)
                    self.assertNotIn("pje_totp_secret", parsed)
                    self.assertNotIn("zoom-pass-123", raw_json)
                    self.assertNotIn("pje-pass-456", raw_json)
                    self.assertNotIn("JBSWY3DPEHPK3PXP", raw_json)

                    creds = credential_store.load_credentials(strict=True)
                    self.assertEqual(creds.zoom_password, "zoom-pass-123")
                    self.assertEqual(creds.pje_password, "pje-pass-456")
                    self.assertEqual(creds.pje_totp_secret, "JBSWY3DPEHPK3PXP")
                    self.assertEqual(load_automation_config()["pje_cpf"], "12345678901")

    def test_fail_keyring_raises_without_plaintext_fallback(self):
        fake_fail = _FakeFailKeyring()
        with mock.patch.object(credential_store, "keyring", fake_fail):
            ok, backend = credential_store.get_keyring_status()
            self.assertFalse(ok)
            self.assertIn("fail", backend.lower())
            with self.assertRaises(CredentialStorageError):
                credential_store.set_secret("zoom_password", "abc")


class ZoomDownloaderHelpersTests(unittest.TestCase):
    def test_extract_cnj_number(self):
        self.assertEqual(
            extract_cnj_number("0001032-04.2026.5.10.0009"),
            "0001032-04.2026.5.10.0009",
        )
        self.assertEqual(
            extract_cnj_number("Audiência 0001082-06.2026.5.10.0017 sala 1"),
            "0001082-06.2026.5.10.0017",
        )
        self.assertIsNone(extract_cnj_number("Reunião administrativa sem processo"))

    def test_parse_zoom_date_formats(self):
        expected = date(2026, 11, 30)
        self.assertEqual(parse_zoom_date("Nov 30, 2026 17:28"), expected)
        self.assertEqual(parse_zoom_date("November 30, 2026 5:28 PM"), expected)
        self.assertEqual(parse_zoom_date("30 de nov. de 2026 17:28"), expected)
        self.assertEqual(parse_zoom_date("30 de novembro de 2026"), expected)
        self.assertEqual(parse_zoom_date("11/30/2026"), expected)
        self.assertEqual(parse_zoom_date("30/11/2026"), expected)
        self.assertEqual(parse_zoom_date("2026-11-30T17:28:00Z"), expected)
        self.assertIsNone(parse_zoom_date("texto sem data"))

    def test_build_prefixed_audio_filename_and_collisions(self):
        proc = "0001032-04.2026.5.10.0009"
        name1 = build_prefixed_audio_filename(proc, proc, "GMT20261130-172800_Recording.m4a")
        self.assertEqual(name1, f"{proc}_GMT20261130-172800_Recording.m4a")
        # Compatibilidade com KiwiscribeWord.py (proc_no = filename[:25])
        self.assertEqual(name1[:25], proc)

        # Não duplica prefixo se já presente
        already = build_prefixed_audio_filename(proc, proc, name1)
        self.assertEqual(already, name1)

        # Colisão na mesma execução gera _parte2, _parte3
        used = {name1}
        name2 = build_prefixed_audio_filename(proc, proc, "GMT20261130-172800_Recording.m4a", used)
        self.assertEqual(name2, f"{proc}_GMT20261130-172800_Recording_parte2.m4a")
        used.add(name2)
        name3 = build_prefixed_audio_filename(proc, proc, "GMT20261130-172800_Recording.m4a", used)
        self.assertEqual(name3, f"{proc}_GMT20261130-172800_Recording_parte3.m4a")


class PjeDownloaderHelpersTests(unittest.TestCase):
    def test_matches_target_vara_rejects_cejusc_and_other_varas(self):
        target = "9ª Vara do Trabalho de Brasília - DF"
        self.assertTrue(matches_target_vara("(9ª Vara do Trabalho de Brasília - DF)", target))
        self.assertTrue(matches_target_vara("9a Vara do Trabalho de Brasilia - DF", target))
        self.assertFalse(matches_target_vara("CEJUSC - JT 1º Grau", target))
        self.assertFalse(matches_target_vara("CEJUSC - 9ª Vara do Trabalho de Brasília - DF", target))
        self.assertFalse(matches_target_vara("19ª Vara do Trabalho de Brasília - DF", target))

    def test_select_best_hearing_timeline_entry(self):
        entries = [
            {"index": 0, "text": "Certidão de publicação 01/12/2026", "date": date(2026, 12, 1)},
            {"index": 1, "text": "Ata da Audiência 30/11/2026", "date": date(2026, 11, 30)},
            {"index": 2, "text": "Ata da Audiência Inicial 10/08/2026", "date": date(2026, 8, 10)},
        ]
        chosen = select_best_hearing_timeline_entry(entries, target_date=date(2026, 11, 30))
        self.assertIsNotNone(chosen)
        self.assertEqual(chosen["index"], 1)

        # Sem correspondência exata de data -> pega a mais recente (menor índice)
        chosen_latest = select_best_hearing_timeline_entry(entries, target_date=date(2026, 12, 5))
        self.assertIsNotNone(chosen_latest)
        self.assertEqual(chosen_latest["index"], 1)

        # Nenhuma ata na timeline
        self.assertIsNone(
            select_best_hearing_timeline_entry(
                [{"index": 0, "text": "Petição Inicial", "date": date(2026, 1, 10)}]
            )
        )

    def test_build_ata_filename(self):
        proc = "0001032-04.2026.5.10.0009"
        self.assertEqual(build_ata_filename(proc), f"{proc}_ata.pdf")

    def test_parse_pje_calendar_month_year_and_delta(self):
        self.assertEqual(parse_pje_calendar_month_year("Dezembro,\n2026"), (2026, 12))
        self.assertEqual(parse_pje_calendar_month_year("Novembro, 2026"), (2026, 11))
        self.assertEqual(parse_pje_calendar_month_year("Março 2026"), (2026, 3))
        self.assertIsNone(parse_pje_calendar_month_year("Hoje"))

        self.assertEqual(compute_month_delta(2026, 12, date(2026, 11, 30)), -1)
        self.assertEqual(compute_month_delta(2026, 12, date(2026, 12, 15)), 0)
        self.assertEqual(compute_month_delta(2026, 11, date(2027, 1, 10)), 2)

    def test_matches_judge_room(self):
        self.assertTrue(matches_judge_room("JFGB - Sala de Audiências - 9ª Vara do Trabalho", "JFGB"))
        self.assertTrue(matches_judge_room("JFGB - Sala de Audiê...", "jfgb"))
        self.assertFalse(matches_judge_room("JABC - Sala de Audiências - 9ª Vara do Trabalho", "JFGB"))
        self.assertFalse(matches_judge_room("CEJUSC - JFGB - Sala", "JFGB"))
        self.assertFalse(matches_judge_room("JFGBX - Sala de Audiências", "JFGB"))
        self.assertFalse(matches_judge_room("JFGB - Sala de Audiências", ""))


class _FakePage:
    pass


class _FakeContext:
    def __init__(self):
        self.pages = [_FakePage()]


class _FakeBrowserSession:
    def __init__(self, **_kwargs):
        self.context = _FakeContext()
        self.closed = False

    def __enter__(self):
        return self

    def new_page(self):
        return _FakePage()

    def close(self):
        self.closed = True

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()


class HearingBatchRunnerTests(unittest.TestCase):
    def test_parallel_producer_consumer_and_ata_cache_and_missing_ata(self):
        target = date(2026, 11, 30)
        proc1 = "0001032-04.2026.5.10.0009"
        proc2 = "0001088-37.2026.5.10.0009"
        items = [
            ZoomRecordingItem(proc1, proc1, "Nov 30, 2026 14:00", target, "00:20:00", detail_url="u1"),
            ZoomRecordingItem(proc1, proc1, "Nov 30, 2026 14:30", target, "00:15:00", detail_url="u2"),
            ZoomRecordingItem(proc2, proc2, "Nov 30, 2026 15:30", target, "00:30:00", detail_url="u3"),
        ]

        item1_transcription_started = threading.Event()
        producer_saw_parallel_consumer = False
        pje_calls = []

        class _FakeZoom:
            def ensure_logged_in(self, *args, **kwargs):
                pass

            def list_recordings_for_date(self, *args, **kwargs):
                return items

            def download_audio_only(self, page, *, item, dest_dir, used_paths=None, **kwargs):
                nonlocal producer_saw_parallel_consumer
                if item.detail_url == "u2":
                    # Aguarda brevemente para comprovar que o consumer já iniciou o item 1 em paralelo
                    producer_saw_parallel_consumer = item1_transcription_started.wait(timeout=2.0)
                path = os.path.join(dest_dir, f"{item.process_number}_{item.detail_url}.m4a")
                with open(path, "wb") as f:
                    f.write(b"audio")
                if used_paths is not None:
                    used_paths.add(path)
                return path

        class _FakePje:
            def ensure_logged_in(self, *args, **kwargs):
                pass

            def download_ata_for_process(self, page, *, process_number, dest_dir, **kwargs):
                pje_calls.append(process_number)
                if process_number == proc2:
                    # Simula ata não encontrada no PJe -> deve continuar sem ata!
                    return None
                path = os.path.join(dest_dir, f"{process_number}_ata.pdf")
                with open(path, "wb") as f:
                    f.write(b"%PDF-1.4")
                return path

        transcribed = []

        def _fake_transcribe(audio_path: str, ata_path: str, prefix: str):
            if "u1.m4a" in audio_path:
                item1_transcription_started.set()
            transcribed.append((os.path.basename(audio_path), os.path.basename(ata_path) if ata_path else ""))
            return {"success": True, "final_output_path": audio_path + ".txt", "docx_path": None}

        with tempfile.TemporaryDirectory() as tmpdir:
            creds = AutomationCredentials(
                zoom_email="v@trt10.jus.br",
                zoom_password="p",
                pje_cpf="12345678901",
                pje_password="p",
                confirm_recordings_before_run=False,
                create_date_subfolder=True,
            )
            logs = []
            runner = HearingBatchRunner(
                target_date=target,
                base_output_dir=tmpdir,
                credentials=creds,
                transcribe_item_fn=_fake_transcribe,
                interaction_bridge=None,
                log_cb=logs.append,
                zoom_downloader=_FakeZoom(),
                pje_downloader=_FakePje(),
                session_factory=_FakeBrowserSession,
            )
            results = runner.run()

        self.assertTrue(producer_saw_parallel_consumer)
        # proc1 apareceu 2x no Zoom -> PJe consultado apenas 1x para proc1 + 1x para proc2
        self.assertEqual(pje_calls, [proc1, proc2])
        self.assertEqual(len(results), 3)
        self.assertTrue(all(r.transcription_ok for r in results))
        self.assertEqual(results[0].ata_status, "OK")
        self.assertEqual(results[1].ata_status, "OK")
        self.assertEqual(results[2].ata_status, "Não encontrada")
        self.assertEqual(
            transcribed,
            [
                (f"{proc1}_u1.m4a", f"{proc1}_ata.pdf"),
                (f"{proc1}_u2.m4a", f"{proc1}_ata.pdf"),
                (f"{proc2}_u3.m4a", ""),
            ],
        )

    def test_error_isolation_and_cancellation(self):
        target = date(2026, 11, 30)
        proc1 = "0001032-04.2026.5.10.0009"
        proc2 = "0001088-37.2026.5.10.0009"
        proc3 = "0001106-58.2026.5.10.0009"
        items = [
            ZoomRecordingItem(proc1, proc1, "Nov 30, 2026 14:00", target, "00:10:00", detail_url="u1"),
            ZoomRecordingItem(proc2, proc2, "Nov 30, 2026 15:00", target, "00:10:00", detail_url="u2"),
            ZoomRecordingItem(proc3, proc3, "Nov 30, 2026 16:00", target, "00:10:00", detail_url="u3"),
        ]
        cancel_event = threading.Event()

        class _FakeZoom:
            def ensure_logged_in(self, *args, **kwargs):
                pass

            def list_recordings_for_date(self, *args, **kwargs):
                return items

            def download_audio_only(self, page, *, item, dest_dir, **kwargs):
                if item.detail_url == "u1":
                    raise RuntimeError("falha simulada no item 1")
                path = os.path.join(dest_dir, f"{item.process_number}.m4a")
                with open(path, "wb") as f:
                    f.write(b"audio")
                if item.detail_url == "u2":
                    cancel_event.set()  # Cancela após baixar item 2 -> item 3 não inicia
                return path

        class _FakePje:
            def ensure_logged_in(self, *args, **kwargs):
                pass

            def download_ata_for_process(self, *args, **kwargs):
                return None

        transcribed = []

        def _fake_transcribe(audio_path: str, ata_path: str, prefix: str):
            transcribed.append(os.path.basename(audio_path))
            return {"success": True}

        with tempfile.TemporaryDirectory() as tmpdir:
            creds = AutomationCredentials(confirm_recordings_before_run=True)
            bridge = InteractionBridge()
            # Simula confirmação sem UI usando stub
            bridge.request_hearing_selection = lambda found, d: found  # type: ignore[method-assign]
            runner = HearingBatchRunner(
                target_date=target,
                base_output_dir=tmpdir,
                credentials=creds,
                transcribe_item_fn=_fake_transcribe,
                interaction_bridge=bridge,
                log_cb=lambda _m: None,
                cancel_event=cancel_event,
                zoom_downloader=_FakeZoom(),
                pje_downloader=_FakePje(),
                session_factory=_FakeBrowserSession,
            )
            results = runner.run()

        # Item 1 falhou no download -> isolado; item 2 foi baixado e cancelado antes da fila; item 3 não iniciou
        self.assertEqual(len(results), 1)
        self.assertFalse(results[0].transcription_ok)
        self.assertEqual(results[0].process_label, proc1)
        self.assertEqual(transcribed, [])

    def test_multipart_zoom_recording_enqueues_all_parts_with_single_ata_query(self):
        target = date(2026, 11, 30)
        proc = "0001032-04.2026.5.10.0009"
        items = [
            ZoomRecordingItem(proc, proc, "Nov 30, 2026 17:28", target, "00:50:06", detail_url="u1"),
        ]
        pje_calls = []
        transcribed = []

        class _FakeZoomMultipart:
            def ensure_logged_in(self, *args, **kwargs):
                pass

            def list_recordings_for_date(self, *args, **kwargs):
                return items

            def download_audio_files(self, page, *, item, dest_dir, **kwargs):
                p1 = os.path.join(dest_dir, f"{item.process_number}_part1.m4a")
                p2 = os.path.join(dest_dir, f"{item.process_number}_part2.m4a")
                for p in (p1, p2):
                    with open(p, "wb") as f:
                        f.write(b"audio")
                return [p1, p2]

        class _FakePje:
            def ensure_logged_in(self, *args, **kwargs):
                pass

            def download_ata_for_process(self, page, *, process_number, dest_dir, **kwargs):
                pje_calls.append(process_number)
                path = os.path.join(dest_dir, f"{process_number}_ata.pdf")
                with open(path, "wb") as f:
                    f.write(b"%PDF-1.4")
                return path

        def _fake_transcribe(audio_path: str, ata_path: str, prefix: str):
            transcribed.append((os.path.basename(audio_path), os.path.basename(ata_path), prefix))
            return {"success": True, "final_output_path": audio_path + ".txt"}

        with tempfile.TemporaryDirectory() as tmpdir:
            creds = AutomationCredentials(
                confirm_recordings_before_run=False,
                create_date_subfolder=True,
            )
            runner = HearingBatchRunner(
                target_date=target,
                base_output_dir=tmpdir,
                credentials=creds,
                transcribe_item_fn=_fake_transcribe,
                interaction_bridge=None,
                log_cb=lambda _m: None,
                zoom_downloader=_FakeZoomMultipart(),
                pje_downloader=_FakePje(),
                session_factory=_FakeBrowserSession,
            )
            results = runner.run()

        self.assertEqual(pje_calls, [proc])
        self.assertEqual(len(results), 2)
        self.assertTrue(all(r.transcription_ok for r in results))
        self.assertEqual(
            transcribed,
            [
                (f"{proc}_part1.m4a", f"{proc}_ata.pdf", f"[1/1 {proc} (parte 1/2)] "),
                (f"{proc}_part2.m4a", f"{proc}_ata.pdf", f"[1/1 {proc} (parte 2/2)] "),
            ],
        )


class PyQt6OffscreenSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_main_window_and_dialogs_offscreen(self):
        import Kiwiscribe
        from credentials_dialog import CredentialsDialog
        from hearing_selection_dialog import HearingSelectionDialog

        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.dict(os.environ, {"HOME": tmpdir, "XDG_DATA_HOME": tmpdir}, clear=False):
                with mock.patch.object(Kiwiscribe.QTimer, "singleShot", lambda *a, **kw: None):
                    win = Kiwiscribe.TranscriptionWindow()
                try:
                    self.assertTrue(Kiwiscribe.AUTO_FETCH_AVAILABLE)
                    self.assertTrue(win.input_mode_local_radio.isChecked())
                    self.assertFalse(win.auto_fetch_container.isVisibleTo(win))
                    self.assertTrue(win.local_files_container.isVisibleTo(win))

                    # Alterna para modo automático
                    win.input_mode_auto_radio.setChecked(True)
                    self.assertTrue(win.auto_fetch_container.isVisibleTo(win))
                    self.assertFalse(win.local_files_container.isVisibleTo(win))
                    self.assertIn("Lote", win.transcribe_btn.text())

                    # Modos TXT local devem desabilitar e sair do modo automático
                    win.service_just_post_process.setChecked(True)
                    self.assertFalse(win.input_mode_auto_radio.isEnabled())
                    self.assertTrue(win.input_mode_local_radio.isChecked())
                    self.assertTrue(win.local_files_container.isVisibleTo(win))

                    win.service_assembly.setChecked(True)
                    self.assertTrue(win.input_mode_auto_radio.isEnabled())
                finally:
                    win.close()

                # Diálogo de credenciais
                cred_dlg = CredentialsDialog()
                try:
                    self.assertIn("9ª Vara", cred_dlg.pje_vara_input.text())
                    self.assertEqual(cred_dlg.pje_judge_initials_input.text(), "JFGB")
                finally:
                    cred_dlg.close()

                # Diálogo de seleção de gravações
                d = date(2026, 11, 30)
                sample_items = [
                    ZoomRecordingItem("0001032-04.2026.5.10.0009", "0001032-04.2026.5.10.0009", "Nov 30, 2026 17:28", d, "01:12:35"),
                    ZoomRecordingItem("Teste de som", None, "Nov 30, 2026 09:00", d, "00:01:10"),
                ]
                sel_dlg = HearingSelectionDialog(sample_items, d)
                try:
                    selected = sel_dlg.get_selected_items()
                    self.assertEqual(len(selected), 1)
                    self.assertEqual(selected[0].process_number, "0001032-04.2026.5.10.0009")
                    sel_dlg._set_all_checked(True)
                    self.assertEqual(len(sel_dlg.get_selected_items()), 2)
                finally:
                    sel_dlg.close()


if __name__ == "__main__":
    unittest.main()
