"""Diálogo PyQt6 para revisão e seleção das gravações encontradas no Zoom."""
from __future__ import annotations

from datetime import date
from typing import List

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from zoom_downloader import ZoomRecordingItem


class HearingSelectionDialog(QDialog):
    """Permite revisar/desmarcar gravações da data antes do download em lote."""

    def __init__(
        self,
        items: List[ZoomRecordingItem],
        target_date: date,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._items = list(items)
        self._target_date = target_date

        self.setWindowTitle(f"Audiências encontradas — {target_date.strftime('%d/%m/%Y')}")
        self.setMinimumSize(740, 420)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        header = QLabel(
            f"<b>{len(self._items)} gravação(ões) encontrada(s) no Zoom em "
            f"{target_date.strftime('%d/%m/%Y')}:</b><br>"
            "Desmarque eventuais gravações de teste, adiamentos ou outras unidades que não devam ser transcritas."
        )
        header.setWordWrap(True)
        layout.addWidget(header)

        self.table = QTableWidget(len(self._items), 5)
        self.table.setHorizontalHeaderLabels(
            ["Selecionar", "Processo / Título", "Horário", "Duração", "Status CNJ"]
        )
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        v_header = self.table.verticalHeader()
        if v_header is not None:
            v_header.setVisible(False)

        h_header = self.table.horizontalHeader()
        if h_header is not None:
            h_header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
            h_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
            h_header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
            h_header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
            h_header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)

        for row, item in enumerate(self._items):
            has_cnj = bool(item.process_number)
            chk_item = QTableWidgetItem()
            chk_item.setFlags(
                Qt.ItemFlag.ItemIsUserCheckable
                | Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
            )
            chk_item.setCheckState(
                Qt.CheckState.Checked if has_cnj else Qt.CheckState.Unchecked
            )
            self.table.setItem(row, 0, chk_item)

            title_item = QTableWidgetItem(item.title)
            self.table.setItem(row, 1, title_item)

            date_item = QTableWidgetItem(item.recorded_at_text)
            self.table.setItem(row, 2, date_item)

            dur_item = QTableWidgetItem(item.duration_text or "-")
            dur_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(row, 3, dur_item)

            status_text = (
                f"CNJ OK ({item.process_number})"
                if has_cnj
                else "Sem nº CNJ (sem busca no PJe)"
            )
            status_item = QTableWidgetItem(status_text)
            self.table.setItem(row, 4, status_item)

        self.table.itemChanged.connect(self._update_count_button)
        layout.addWidget(self.table)

        btn_row = QHBoxLayout()
        self.select_all_btn = QPushButton("Marcar todos")
        self.select_all_btn.clicked.connect(lambda: self._set_all_checked(True))
        self.deselect_all_btn = QPushButton("Desmarcar todos")
        self.deselect_all_btn.clicked.connect(lambda: self._set_all_checked(False))
        btn_row.addWidget(self.select_all_btn)
        btn_row.addWidget(self.deselect_all_btn)
        btn_row.addStretch()

        self.start_btn = QPushButton()
        self.start_btn.setDefault(True)
        self.start_btn.setStyleSheet(
            "padding: 6px 16px; font-weight: bold; background-color: #4CAF50; color: white; border: none; border-radius: 4px;"
        )
        self.start_btn.clicked.connect(self.accept)

        self.cancel_btn = QPushButton("Cancelar")
        self.cancel_btn.clicked.connect(self.reject)

        btn_row.addWidget(self.start_btn)
        btn_row.addWidget(self.cancel_btn)
        layout.addLayout(btn_row)

        self._update_count_button()

    def _set_all_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self.table.blockSignals(True)
        try:
            for row in range(self.table.rowCount()):
                item = self.table.item(row, 0)
                if item is not None:
                    item.setCheckState(state)
        finally:
            self.table.blockSignals(False)
        self._update_count_button()

    def _selected_count(self) -> int:
        count = 0
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                count += 1
        return count

    def _update_count_button(self) -> None:
        count = self._selected_count()
        self.start_btn.setText(f"Iniciar selecionados ({count})")
        self.start_btn.setEnabled(count > 0)

    def get_selected_items(self) -> List[ZoomRecordingItem]:
        """Retorna os itens marcados pelo usuário mantendo a ordem original."""
        selected: List[ZoomRecordingItem] = []
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                selected.append(self._items[row])
        return selected
