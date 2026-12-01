"""Testes unitários para memorização do modelo de transcrição selecionado."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from contextlib import contextmanager
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from PyQt6.QtWidgets import QApplication

import Kiwiscribe


class TranscriptionModelPersistenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    @contextmanager
    def _isolated_env(self, tmpdir):
        with (
            mock.patch.dict(os.environ, {"HOME": tmpdir, "XDG_DATA_HOME": tmpdir}, clear=False),
            mock.patch.object(Kiwiscribe.QTimer, "singleShot", lambda *a, **kw: None),
            mock.patch.object(Kiwiscribe, "load_api_keys", return_value={}),
            mock.patch.object(Kiwiscribe.TranscriptionWindow, "_refresh_model_combos_async", lambda self: None),
            mock.patch.object(
                Kiwiscribe.TranscriptionWindow,
                "_fetch_assemblyai_models",
                side_effect=RuntimeError("offline test"),
            ),
        ):
            yield

    def _settings_path(self, tmpdir):
        return os.path.join(tmpdir, ".kiwiscribe_settings.json")

    def _read_settings(self, tmpdir):
        with open(self._settings_path(tmpdir), "r", encoding="utf-8") as f:
            return json.load(f)

    def _write_settings(self, tmpdir, payload):
        with open(self._settings_path(tmpdir), "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=4)

    def test_combo_change_persists_immediately_and_restores_without_running(self):
        with tempfile.TemporaryDirectory() as tmpdir, self._isolated_env(tmpdir):
            win1 = Kiwiscribe.TranscriptionWindow()
            try:
                idx = win1.transcription_model_combo.findData("universal-3-pro")
                self.assertGreaterEqual(idx, 0)
                win1.transcription_model_combo.setCurrentIndex(idx)

                saved = self._read_settings(tmpdir)
                self.assertEqual(saved["transcription_model"], "universal-3-pro")
                self.assertEqual(saved["transcription_models_by_provider"]["AssemblyAI"], "universal-3-pro")
            finally:
                win1.close()

            win2 = Kiwiscribe.TranscriptionWindow()
            try:
                self.assertEqual(win2._current_transcription_service(), "AssemblyAI")
                self.assertEqual(win2.transcription_model_combo.currentData(), "universal-3-pro")
            finally:
                win2.close()

    def test_activating_already_selected_default_memorizes_it(self):
        with tempfile.TemporaryDirectory() as tmpdir, self._isolated_env(tmpdir):
            win = Kiwiscribe.TranscriptionWindow()
            try:
                self.assertEqual(win.transcription_model_combo.currentIndex(), 0)
                default_id = win.transcription_model_combo.currentData()
                self.assertEqual(win._saved_transcription_models, {})

                win.transcription_model_combo.activated.emit(0)

                saved = self._read_settings(tmpdir)
                self.assertEqual(saved["transcription_models_by_provider"]["AssemblyAI"], default_id)
                self.assertEqual(win._saved_transcription_models["AssemblyAI"], default_id)
            finally:
                win.close()

    def test_remote_only_saved_model_startup_offline_refresh_and_removal(self):
        with tempfile.TemporaryDirectory() as tmpdir, self._isolated_env(tmpdir):
            self._write_settings(
                tmpdir,
                {
                    "service_assembly": False,
                    "service_openrouter": True,
                    "transcription_model": "xiaomi/mimo-v2-5",
                    "transcription_models_by_provider": {"OpenRouter": "xiaomi/mimo-v2-5"},
                    "transcription_model_labels_by_provider": {"OpenRouter": "Xiaomi MiMo v2.5 (antigo)"},
                },
            )

            win = Kiwiscribe.TranscriptionWindow()
            try:
                # Disponível imediatamente no startup antes da busca remota
                self.assertEqual(win._current_transcription_service(), "OpenRouter")
                self.assertEqual(win.transcription_model_combo.currentData(), "xiaomi/mimo-v2-5")
                self.assertEqual(win.transcription_model_combo.currentText(), "Xiaomi MiMo v2.5 (antigo)")

                # Sobrevive a atualização falha / offline (from_remote=False)
                fallback = list(Kiwiscribe.TRANSCRIPTION_MODELS["OpenRouter"])
                win._apply_remote_models("transcription", "OpenRouter", fallback, False)
                self.assertEqual(win.transcription_model_combo.currentData(), "xiaomi/mimo-v2-5")

                # Quando a lista remota inclui o modelo, mantém selecionado e atualiza o rótulo salvo
                remote_with_model = [
                    ("Gemini 2.5 Flash", "google/gemini-2.5-flash"),
                    ("Xiaomi MiMo v2.5", "xiaomi/mimo-v2-5"),
                ]
                win._apply_remote_models("transcription", "OpenRouter", remote_with_model, True)
                self.assertEqual(win.transcription_model_combo.currentData(), "xiaomi/mimo-v2-5")
                self.assertEqual(win.transcription_model_combo.currentText(), "Xiaomi MiMo v2.5")
                self.assertEqual(win._saved_transcription_model_labels["OpenRouter"], "Xiaomi MiMo v2.5")

                # Quando uma lista remota autoritativa não inclui mais o modelo, cai para o índice 0
                remote_without_model = [
                    ("Gemini 2.5 Flash", "google/gemini-2.5-flash"),
                    ("GPT-4o Audio", "openai/gpt-4o-audio-preview"),
                ]
                win._apply_remote_models("transcription", "OpenRouter", remote_without_model, True)
                self.assertEqual(win.transcription_model_combo.currentIndex(), 0)
                self.assertEqual(win.transcription_model_combo.currentData(), "google/gemini-2.5-flash")
            finally:
                win.close()

    def test_per_provider_memory_persists_across_switches_and_restarts(self):
        with tempfile.TemporaryDirectory() as tmpdir, self._isolated_env(tmpdir):
            win1 = Kiwiscribe.TranscriptionWindow()
            try:
                idx_aai = win1.transcription_model_combo.findData("universal-3-pro")
                win1.transcription_model_combo.setCurrentIndex(idx_aai)

                win1.service_soniox.setChecked(True)
                idx_soniox = win1.transcription_model_combo.findData("stt-async-v4")
                self.assertGreaterEqual(idx_soniox, 0)
                win1.transcription_model_combo.setCurrentIndex(idx_soniox)

                # Modo TXT local não deve sobrescrever os provedores reais
                win1.service_just_post_process.setChecked(True)
                self.assertEqual(win1.transcription_model_combo.currentData(), "local_txt")

                win1.service_assembly.setChecked(True)
                self.assertEqual(win1.transcription_model_combo.currentData(), "universal-3-pro")

                win1.service_soniox.setChecked(True)
                self.assertEqual(win1.transcription_model_combo.currentData(), "stt-async-v4")
            finally:
                win1.close()

            win2 = Kiwiscribe.TranscriptionWindow()
            try:
                self.assertEqual(win2._current_transcription_service(), "Soniox")
                self.assertEqual(win2.transcription_model_combo.currentData(), "stt-async-v4")

                win2.service_assembly.setChecked(True)
                self.assertEqual(win2.transcription_model_combo.currentData(), "universal-3-pro")
            finally:
                win2.close()

    def test_legacy_flat_settings_migration_and_rejection_of_invalid_ids(self):
        with tempfile.TemporaryDirectory() as tmpdir, self._isolated_env(tmpdir):
            # 1. Migra modelo remoto válido sem transcription_models_by_provider
            self._write_settings(
                tmpdir,
                {
                    "service_assembly": False,
                    "service_openrouter": True,
                    "transcription_model": "xiaomi/mimo-v2-5",
                },
            )
            win1 = Kiwiscribe.TranscriptionWindow()
            try:
                self.assertEqual(win1._saved_transcription_models.get("OpenRouter"), "xiaomi/mimo-v2-5")
                self.assertEqual(win1.transcription_model_combo.currentData(), "xiaomi/mimo-v2-5")
            finally:
                win1.close()

            # 2. Rejeita IDs legados/excluídos/locais
            invalid_cases = [
                ({"service_assembly": False, "service_soniox": True, "transcription_model": "soniox_async"}, "Soniox", "stt-async-v5"),
                ({"service_assembly": True, "transcription_model": "universal-3-6-pro"}, "AssemblyAI", "universal-3-5-pro"),
                ({"service_assembly": False, "service_just_post_process": True, "transcription_model": "local_txt"}, "JustPostProcess", "local_txt"),
            ]
            for payload, provider, expected_combo in invalid_cases:
                self._write_settings(tmpdir, payload)
                win = Kiwiscribe.TranscriptionWindow()
                try:
                    self.assertNotIn(provider, win._saved_transcription_models)
                    self.assertEqual(win.transcription_model_combo.currentData(), expected_combo)
                finally:
                    win.close()

    def test_user_selection_before_remote_apply_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmpdir, self._isolated_env(tmpdir):
            self._write_settings(
                tmpdir,
                {
                    "service_assembly": False,
                    "service_openrouter": True,
                    "transcription_models_by_provider": {"OpenRouter": "google/gemini-2.5-flash"},
                },
            )
            win = Kiwiscribe.TranscriptionWindow()
            try:
                self.assertEqual(win.transcription_model_combo.currentData(), "google/gemini-2.5-flash")

                # Usuário muda a seleção antes da resposta assíncrona chegar
                idx_new = win.transcription_model_combo.findData("openai/gpt-4o-audio-preview")
                self.assertGreaterEqual(idx_new, 0)
                win.transcription_model_combo.setCurrentIndex(idx_new)

                remote_models = [
                    ("Gemini 2.5 Flash", "google/gemini-2.5-flash"),
                    ("GPT-4o Audio", "openai/gpt-4o-audio-preview"),
                    ("Xiaomi MiMo v2.5", "xiaomi/mimo-v2-5"),
                ]
                win._apply_remote_models("transcription", "OpenRouter", remote_models, True)
                self.assertEqual(win.transcription_model_combo.currentData(), "openai/gpt-4o-audio-preview")
                self.assertEqual(win._saved_transcription_models["OpenRouter"], "openai/gpt-4o-audio-preview")
            finally:
                win.close()

    def test_early_save_preserves_unloaded_remote_post_model(self):
        with tempfile.TemporaryDirectory() as tmpdir, self._isolated_env(tmpdir):
            self._write_settings(
                tmpdir,
                {
                    "service_assembly": True,
                    "transcription_models_by_provider": {"AssemblyAI": "universal-3-5-pro"},
                    "use_claude": False,
                    "use_openrouter": True,
                    "post_model": "openrouter/auto",
                },
            )
            win = Kiwiscribe.TranscriptionWindow()
            try:
                self.assertEqual(win._pending_post_model, ("OpenRouter", "openrouter/auto"))

                # Alterar o modelo de transcrição aciona save_settings antes da carga remota do pós-processamento
                idx = win.transcription_model_combo.findData("universal-2")
                self.assertGreaterEqual(idx, 0)
                win.transcription_model_combo.setCurrentIndex(idx)

                saved = self._read_settings(tmpdir)
                self.assertEqual(saved["post_model"], "openrouter/auto")

                # Quando a lista remota de pós-processamento chega, o modelo remoto é selecionado
                remote_post_models = [
                    ("Claude Sonnet", "anthropic/claude-sonnet-4"),
                    ("OpenRouter Auto", "openrouter/auto"),
                ]
                win._apply_remote_models("post", "OpenRouter", remote_post_models, True)
                self.assertEqual(win.post_model_combo.currentData(), "openrouter/auto")
                self.assertIsNone(win._pending_post_model)
            finally:
                win.close()

    def test_fetch_openrouter_models_preserves_preferred_model_past_250_limit(self):
        with tempfile.TemporaryDirectory() as tmpdir, self._isolated_env(tmpdir):
            win = Kiwiscribe.TranscriptionWindow()
            try:
                items = [
                    {
                        "id": f"provider/model-{i:03d}",
                        "name": f"Audio Model {i:03d}",
                        "architecture": {"input_modalities": ["audio"], "output_modalities": ["text"]},
                    }
                    for i in range(260)
                ]
                items.append(
                    {
                        "id": "z-vendor/late-audio-model",
                        "name": "Zzz Late Audio Model",
                        "architecture": {"input_modalities": ["audio"], "output_modalities": ["text"]},
                    }
                )
                fake_resp = mock.Mock()
                fake_resp.json.return_value = {"data": items}
                fake_resp.raise_for_status.return_value = None

                with mock.patch.object(Kiwiscribe.requests, "get", return_value=fake_resp):
                    result = win._fetch_openrouter_models(
                        "fake-key",
                        "transcription",
                        notify=lambda _msg: None,
                        preferred_model="z-vendor/late-audio-model",
                    )

                self.assertEqual(len(result), 250)
                self.assertTrue(any(value == "z-vendor/late-audio-model" for _label, value in result))
            finally:
                win.close()


if __name__ == "__main__":
    unittest.main()
