"""Diálogo PyQt6 para configuração segura de credenciais (Zoom + PJe TRT10) e navegador."""
from __future__ import annotations

import os
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from browser_session import clear_browser_profile, get_browser_profile_dir
from credential_store import (
    CredentialStorageError,
    DEFAULT_AUTOMATION_CONFIG,
    delete_secret,
    generate_totp_code,
    get_keyring_status,
    get_secret,
    load_automation_config,
    normalize_totp_secret,
    save_automation_config,
    set_secret,
)


class CredentialsDialog(QDialog):
    """Janela de configuração de credenciais da vara (Zoom e PJe) e preferências do lote."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Credenciais e Preferências — Zoom & PJe TRT10")
        self.setMinimumWidth(620)

        self._config = load_automation_config()
        self._keyring_ok, self._keyring_backend = get_keyring_status()
        self._has_zoom_pwd = bool(get_secret("zoom_password", raise_on_unavailable=False))
        self._has_pje_pwd = bool(get_secret("pje_password", raise_on_unavailable=False))
        self._has_totp_secret = bool(get_secret("pje_totp_secret", raise_on_unavailable=False))
        self._clear_totp_requested = False

        main_layout = QVBoxLayout(self)
        main_layout.setSpacing(12)

        # Status do cofre seguro
        self.keyring_status_label = QLabel()
        self.keyring_status_label.setWordWrap(True)
        self._update_keyring_banner()
        main_layout.addWidget(self.keyring_status_label)

        # --- Grupo 1: Zoom ---
        zoom_group = QGroupBox("Zoom (Conta da Vara)")
        zoom_form = QFormLayout(zoom_group)

        self.zoom_email_input = QLineEdit(self._config.get("zoom_email", ""))
        self.zoom_email_input.setPlaceholderText("E-mail de login do Zoom da vara")
        zoom_form.addRow("E-mail do Zoom:", self.zoom_email_input)

        self.zoom_password_input = QLineEdit()
        self.zoom_password_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.zoom_password_input.setPlaceholderText(
            "(salva no cofre seguro — deixe em branco para manter)"
            if self._has_zoom_pwd
            else "Senha do Zoom (armazenada apenas no cofre do sistema)"
        )
        zoom_form.addRow("Senha do Zoom:", self.zoom_password_input)

        self.zoom_url_input = QLineEdit(
            self._config.get("zoom_recordings_url") or DEFAULT_AUTOMATION_CONFIG["zoom_recordings_url"]
        )
        zoom_form.addRow("URL das gravações:", self.zoom_url_input)
        main_layout.addWidget(zoom_group)

        # --- Grupo 2: PJe TRT10 ---
        pje_group = QGroupBox("PJe TRT10 (1º Grau)")
        pje_form = QFormLayout(pje_group)

        self.pje_cpf_input = QLineEdit(self._config.get("pje_cpf", ""))
        self.pje_cpf_input.setPlaceholderText("Somente dígitos ou 000.000.000-00")
        pje_form.addRow("CPF:", self.pje_cpf_input)

        self.pje_password_input = QLineEdit()
        self.pje_password_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.pje_password_input.setPlaceholderText(
            "(salva no cofre seguro — deixe em branco para manter)"
            if self._has_pje_pwd
            else "Senha do PJe (armazenada apenas no cofre do sistema)"
        )
        pje_form.addRow("Senha do PJe:", self.pje_password_input)

        totp_row = QHBoxLayout()
        self.pje_totp_input = QLineEdit()
        self.pje_totp_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.pje_totp_input.setPlaceholderText(
            "(chave 2FA salva no cofre — deixe em branco para manter)"
            if self._has_totp_secret
            else "Opcional: chave Base32 ou URI otpauth:// (deixe vazio para digitar manualmente)"
        )
        self.show_totp_cb = QCheckBox("Mostrar")
        self.show_totp_cb.toggled.connect(self._toggle_totp_visibility)
        self.test_totp_btn = QPushButton("Testar código 2FA")
        self.test_totp_btn.clicked.connect(self._on_test_totp)
        self.clear_totp_btn = QPushButton("Limpar")
        self.clear_totp_btn.setToolTip("Remover segredo TOTP salvo e usar entrada manual no login")
        self.clear_totp_btn.setEnabled(self._has_totp_secret)
        self.clear_totp_btn.clicked.connect(self._on_clear_totp)

        totp_row.addWidget(self.pje_totp_input, 1)
        totp_row.addWidget(self.show_totp_cb)
        totp_row.addWidget(self.test_totp_btn)
        totp_row.addWidget(self.clear_totp_btn)
        pje_form.addRow("Segredo 2FA (TOTP):", totp_row)

        totp_hint = QLabel(
            "Dica: na extensão Chrome 'Authenticator', clique no ícone de lápis (Editar) -> "
            "Exportar/Mostrar segredo (ou leia o QR Code) para copiar a chave Base32 ou URI otpauth://."
        )
        totp_hint.setWordWrap(True)
        totp_hint.setStyleSheet("color: #555; font-size: 11px;")
        pje_form.addRow("", totp_hint)

        self.pje_vara_input = QLineEdit(
            self._config.get("pje_vara_name") or DEFAULT_AUTOMATION_CONFIG["pje_vara_name"]
        )
        pje_form.addRow("Unidade/Vara (GIM):", self.pje_vara_input)

        self.pje_judge_initials_input = QLineEdit(
            self._config.get("pje_judge_initials", DEFAULT_AUTOMATION_CONFIG["pje_judge_initials"])
        )
        self.pje_judge_initials_input.setPlaceholderText(
            "Ex.: JFGB (sigla da Sala de Audiências na Pauta do PJe)"
        )
        self.pje_judge_initials_input.setToolTip(
            "Sigla usada para escolher o juiz no menu suspenso 'Sala de audiência' da Pauta "
            "(geralmente começa com J + iniciais do magistrado, ex.: JFGB)."
        )
        pje_form.addRow("Sigla do Juiz (Pauta):", self.pje_judge_initials_input)

        self.pje_url_input = QLineEdit(
            self._config.get("pje_url") or DEFAULT_AUTOMATION_CONFIG["pje_url"]
        )
        pje_form.addRow("URL inicial do PJe:", self.pje_url_input)
        main_layout.addWidget(pje_group)

        # --- Grupo 3: Navegador e Execução em Lote ---
        browser_group = QGroupBox("Navegador e Lote")
        browser_layout = QVBoxLayout(browser_group)

        self.visible_browser_cb = QCheckBox("Exibir janela do navegador durante o download")
        self.visible_browser_cb.setChecked(not bool(self._config.get("headless", False)))
        self.visible_browser_cb.setToolTip(
            "Recomendado deixar marcado para acompanhar o progresso e resolver eventuais CAPTCHAs."
        )
        browser_layout.addWidget(self.visible_browser_cb)

        self.confirm_recordings_cb = QCheckBox("Confirmar lista de processos encontrados antes de iniciar")
        self.confirm_recordings_cb.setChecked(bool(self._config.get("confirm_recordings_before_run", True)))
        browser_layout.addWidget(self.confirm_recordings_cb)

        self.date_subfolder_cb = QCheckBox("Criar subpasta por data (Audiencias_AAAA-MM-DD)")
        self.date_subfolder_cb.setChecked(bool(self._config.get("create_date_subfolder", True)))
        browser_layout.addWidget(self.date_subfolder_cb)

        exec_row = QHBoxLayout()
        exec_label = QLabel("Navegador (opcional):")
        self.browser_path_input = QLineEdit(self._config.get("browser_executable", ""))
        self.browser_path_input.setPlaceholderText("Detecção automática (Chrome / Edge / Chromium)")
        browse_browser_btn = QPushButton("Procurar...")
        browse_browser_btn.clicked.connect(self._browse_browser)
        exec_row.addWidget(exec_label)
        exec_row.addWidget(self.browser_path_input, 1)
        exec_row.addWidget(browse_browser_btn)
        browser_layout.addLayout(exec_row)

        profile_row = QHBoxLayout()
        self.clear_profile_btn = QPushButton("Limpar sessão salva do navegador")
        self.clear_profile_btn.setToolTip(
            f"Remove cookies e cache de login salvos em {get_browser_profile_dir()}"
        )
        self.clear_profile_btn.clicked.connect(self._on_clear_profile)
        profile_row.addWidget(self.clear_profile_btn)
        profile_row.addStretch()
        browser_layout.addLayout(profile_row)

        main_layout.addWidget(browser_group)

        # --- Botões finais ---
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self.save_btn = QPushButton("Salvar")
        self.save_btn.setDefault(True)
        self.save_btn.setStyleSheet(
            "padding: 6px 16px; font-weight: bold; background-color: #4CAF50; color: white; border: none; border-radius: 4px;"
        )
        self.save_btn.clicked.connect(self._on_save)
        self.cancel_btn = QPushButton("Cancelar")
        self.cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(self.save_btn)
        btn_row.addWidget(self.cancel_btn)
        main_layout.addLayout(btn_row)

    def _update_keyring_banner(self) -> None:
        if self._keyring_ok:
            self.keyring_status_label.setText(
                f"🔒 Cofre seguro do sistema ativo ({self._keyring_backend}). "
                "Senhas e segredo 2FA não são gravados em JSON."
            )
            self.keyring_status_label.setStyleSheet("color: #1b5e20; font-size: 12px;")
        else:
            self.keyring_status_label.setText(
                f"⚠️ Cofre seguro do sistema indisponível ({self._keyring_backend}). "
                "Não será possível armazenar senhas com segurança neste ambiente."
            )
            self.keyring_status_label.setStyleSheet("color: #b71c1c; font-size: 12px;")

    def _toggle_totp_visibility(self, checked: bool) -> None:
        self.pje_totp_input.setEchoMode(
            QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
        )

    def _on_clear_totp(self) -> None:
        self.pje_totp_input.clear()
        self._clear_totp_requested = True
        self._has_totp_secret = False
        self.pje_totp_input.setPlaceholderText(
            "Segredo 2FA será removido ao salvar (usará entrada manual)"
        )
        self.clear_totp_btn.setEnabled(False)

    def _on_test_totp(self) -> None:
        raw = self.pje_totp_input.text().strip()
        if not raw:
            if self._has_totp_secret and not self._clear_totp_requested:
                raw = get_secret("pje_totp_secret", raise_on_unavailable=False)
        if not raw:
            QMessageBox.information(
                self,
                "Testar código 2FA",
                "Informe primeiro a chave secreta Base32 ou URI otpauth:// para testar.",
            )
            return
        try:
            code, remaining = generate_totp_code(raw, min_remaining_seconds=1)
            QMessageBox.information(
                self,
                "Código 2FA Atual",
                f"Código gerado: {code}\nVálido por mais {remaining} segundo(s).\n\n"
                "Compare este número com o exibido na extensão Authenticator do Chrome.",
            )
        except Exception as exc:
            QMessageBox.warning(self, "Segredo 2FA inválido", str(exc))

    def _browse_browser(self) -> None:
        start_dir = os.path.dirname(self.browser_path_input.text().strip()) or os.path.expanduser("~")
        path, _ = QFileDialog.getOpenFileName(self, "Selecionar executável do navegador", start_dir)
        if path:
            self.browser_path_input.setText(path)

    def _on_clear_profile(self) -> None:
        reply = QMessageBox.question(
            self,
            "Limpar sessão do navegador",
            "Deseja remover os cookies e sessões salvas de Zoom e PJe no perfil do Kiwiscribe?\n"
            "Na próxima execução será necessário autenticar novamente.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            clear_browser_profile()
            QMessageBox.information(
                self,
                "Sessão limpa",
                "O perfil persistente do navegador foi removido com sucesso.",
            )
        except Exception as exc:
            QMessageBox.warning(
                self,
                "Erro ao limpar sessão",
                f"Não foi possível remover o perfil (feche o navegador se estiver aberto): {exc}",
            )

    def _on_save(self) -> None:
        raw_totp = self.pje_totp_input.text().strip()
        normalized_totp = ""
        if raw_totp:
            try:
                normalized_totp = normalize_totp_secret(raw_totp)
            except ValueError as exc:
                QMessageBox.warning(self, "Segredo 2FA inválido", str(exc))
                self.pje_totp_input.setFocus()
                return

        cfg = {
            "zoom_email": self.zoom_email_input.text().strip(),
            "zoom_recordings_url": self.zoom_url_input.text().strip()
            or DEFAULT_AUTOMATION_CONFIG["zoom_recordings_url"],
            "pje_cpf": self.pje_cpf_input.text().strip(),
            "pje_url": self.pje_url_input.text().strip() or DEFAULT_AUTOMATION_CONFIG["pje_url"],
            "pje_vara_name": self.pje_vara_input.text().strip()
            or DEFAULT_AUTOMATION_CONFIG["pje_vara_name"],
            "pje_judge_initials": self.pje_judge_initials_input.text().strip().upper(),
            "browser_executable": self.browser_path_input.text().strip(),
            "headless": not self.visible_browser_cb.isChecked(),
            "confirm_recordings_before_run": self.confirm_recordings_cb.isChecked(),
            "create_date_subfolder": self.date_subfolder_cb.isChecked(),
            "download_base_dir": self._config.get("download_base_dir", ""),
        }
        save_automation_config(cfg)

        zoom_pwd = self.zoom_password_input.text()
        pje_pwd = self.pje_password_input.text()
        try:
            if zoom_pwd:
                set_secret("zoom_password", zoom_pwd)
            if pje_pwd:
                set_secret("pje_password", pje_pwd)
            if normalized_totp:
                set_secret("pje_totp_secret", normalized_totp)
            elif self._clear_totp_requested:
                delete_secret("pje_totp_secret")
        except CredentialStorageError as exc:
            QMessageBox.warning(
                self,
                "Cofre de credenciais indisponível",
                f"As preferências não sensíveis foram salvas, mas não foi possível salvar as senhas:\n\n{exc}",
            )
            return

        self.accept()
