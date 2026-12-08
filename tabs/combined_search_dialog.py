"""Inputs, progress and fixed-coordinate results for the source-checkout prototype."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QThread, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog, QDoubleSpinBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
    QLineEdit, QProgressBar, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from core.combined_budget import SearchCancelled
from core.combined_search import DEFAULT_SEED, MAX_SEED
from core.combined_search_app import AppInputs, default_d2_executable, run_from_app


class _CombinedWorker(QThread):
    progress = Signal(str)
    result = Signal(object, dict)
    failure = Signal(str)
    cancelled = Signal()

    def __init__(self, inputs: AppInputs, parent: QWidget) -> None:
        super().__init__(parent)
        self.inputs = inputs

    def run(self) -> None:
        try:
            directory, report = run_from_app(self.inputs, self.isInterruptionRequested, self.progress.emit)
        except SearchCancelled:
            self.cancelled.emit()
        except Exception as exc:
            self.failure.emit(str(exc))
        else:
            self.result.emit(directory, report)


class CombinedSearchDialog(QDialog):
    """Run on real files while keeping the normal Vina affinity table independent."""

    def __init__(self, parent, lang, receptor=None, ligand=None, output=None):
        super().__init__(parent)
        self.lang = lang
        self.worker = None
        self.result_directory = None
        self.setObjectName("combined_search_dialog")
        self.setWindowTitle(self._t("Busca combinada Co(II) O,O (experimental)", "Co(II) O,O combined search (experimental)"))
        self.resize(850, 560)
        self.receptor = QLineEdit(str(receptor) if receptor else "")
        self.ligand = QLineEdit(str(ligand) if ligand else "")
        sibling = ligand.with_suffix(".sdf") if ligand else None
        self.ligand_sdf = QLineEdit(str(sibling) if sibling and sibling.is_file() else "")
        self.output = QLineEdit(str(output) if output else "")
        native = default_d2_executable()
        self.native = QLineEdit(str(native) if native else "")
        self.cpu = QDoubleSpinBox()
        self.cpu.setRange(2.0, 3600.0)
        self.cpu.setDecimals(2)
        self.cpu.setValue(20.0)
        self.cpu.setSuffix(" s")
        self.seed = QSpinBox()
        self.seed.setRange(1, MAX_SEED)
        self.seed.setValue(DEFAULT_SEED)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.progress = QProgressBar()
        self.progress.hide()
        self.table = self._result_table()
        self.start_button = QPushButton(self._t("Executar busca combinada", "Run combined search"))
        self.cancel_button = QPushButton(self._t("Cancelar", "Cancel"))
        self.cancel_button.setEnabled(False)
        self.open_button = QPushButton(self._t("Abrir arquivos exportados", "Open exported files"))
        self.open_button.setEnabled(False)
        self.start_button.clicked.connect(self.start_search)
        self.cancel_button.clicked.connect(self._cancel)
        self.open_button.clicked.connect(self._open_result_directory)
        self._layout()

    def _t(self, pt, en):
        return pt if self.lang == "pt" else en

    def _layout(self):
        layout = QVBoxLayout(self)
        help_text = QLabel(self._t(
            "Use um receptor rígido com um Co e um ligante O,O. Selecione o SDF e o PDBQT do mesmo microestado, com mapeamento Meeko. "
            "A busca D2 usa um cubo de 24 Å centrado no Co. O orçamento reserva 1 s para desduplicação e divide o restante entre D2 e grafo. "
            "A reclassificação D2 em coordenadas fixas tem medição separada. Outro executável exige validação própria.",
            "Use a rigid receptor with one Co site and an O,O ligand. Select the SDF and Meeko-mapped PDBQT of the same microstate. "
            "D2 searches a 24 Å cube centered on Co. The budget reserves 1 s for deduplication and splits the remainder between D2 and graph search. "
            "Fixed-coordinate D2 ranking is measured separately. A different executable requires separate validation.",
        ))
        help_text.setWordWrap(True)
        layout.addWidget(help_text)
        form = QFormLayout()
        form.addRow(self._t("Receptor rígido", "Rigid receptor"), self._path_row(self.receptor, "PDBQT (*.pdbqt)"))
        form.addRow(self._t("Ligante preparado", "Prepared ligand"), self._path_row(self.ligand, "PDBQT (*.pdbqt)"))
        form.addRow(self._t("Grafo do ligante", "Ligand graph"), self._path_row(self.ligand_sdf, "SDF (*.sdf)"))
        form.addRow(self._t("Executável CoordiPose", "CoordiPose executable"), self._path_row(self.native, ""))
        form.addRow(self._t("Pasta de saída", "Output directory"), self._path_row(self.output, None))
        form.addRow(self._t("Limite de CPU da busca", "Search CPU budget"), self.cpu)
        form.addRow(self._t("Semente", "Seed"), self.seed)
        layout.addLayout(form)
        actions = QHBoxLayout()
        for button in (self.start_button, self.cancel_button, self.open_button):
            actions.addWidget(button)
        layout.addLayout(actions)
        layout.addWidget(self.progress)
        layout.addWidget(self.status)
        layout.addWidget(self.table)

    def _path_row(self, field, file_filter):
        button = QPushButton(self._t("Selecionar…", "Browse…"))
        button.clicked.connect(lambda: self._browse(field, file_filter))
        row = QHBoxLayout()
        row.addWidget(field, 1)
        row.addWidget(button)
        return row

    def _browse(self, field, file_filter):
        if file_filter is None:
            selected = QFileDialog.getExistingDirectory(self, self._t("Pasta de saída", "Output directory"), field.text())
        else:
            title = self._t("Selecionar arquivo", "Select file")
            selected, _ = QFileDialog.getOpenFileName(self, title, field.text(), file_filter)
        if selected:
            field.setText(selected)

    def _result_table(self):
        table = QTableWidget(0, 5)
        table.setHorizontalHeaderLabels([
            self._t("Ordem", "Rank"), self._t("Pose", "Pose"), self._t("Origem", "Source"),
            self._t("Escore D2", "D2 score"), self._t("Termo Co", "Co term"),
        ])
        table.horizontalHeader().setStretchLastSection(True)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        return table

    def start_search(self):
        fields = tuple(field.text().strip() for field in (self.receptor, self.ligand, self.ligand_sdf, self.native, self.output))
        if any(not path for path in fields):
            self.status.setText(self._t("Preencha os caminhos de entrada e saída.", "Select input files and an output directory."))
            return
        if self.worker and self.worker.isRunning():
            return
        paths = tuple(Path(path).expanduser() for path in fields)
        inputs = AppInputs(*paths, self.cpu.value(), self.seed.value())
        self.table.setRowCount(0)
        self.result_directory = None
        self.open_button.setEnabled(False)
        self.start_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.progress.setRange(0, 0)
        self.progress.show()
        self.status.setText(self._t("Preparando entradas…", "Preparing inputs…"))
        self.worker = _CombinedWorker(inputs, self)
        self.worker.progress.connect(self._phase)
        self.worker.result.connect(self._show_result)
        self.worker.failure.connect(self._show_error)
        self.worker.cancelled.connect(self._show_cancelled)
        self.worker.finished.connect(self._finished)
        self.worker.start()

    def _phase(self, name):
        if name == "search":
            self.status.setText(self._t("Gerando e desduplicando poses…", "Generating and deduplicating poses…"))
        else:
            self.status.setText(self._t("Reclassificando em coordenadas fixas…", "Ranking fixed coordinates…"))

    def _show_error(self, reason):
        self.status.setText(f"{self._t('Falha na execução', 'Run failed')} — {reason}")

    def _show_cancelled(self):
        self.status.setText(self._t("Busca cancelada.", "Search cancelled."))

    def _show_result(self, directory, report):
        self.result_directory = directory
        self.open_button.setEnabled(True)
        self.open_button.setToolTip(str(directory))
        rows = report["poses"]
        unit = report["ranking"]["unit"]
        if unit == "model units":
            unit = self._t("unidades do modelo", "model units")
        self.table.horizontalHeaderItem(3).setText(f"{self._t('Escore D2', 'D2 score')} ({unit})")
        self.table.setRowCount(len(rows))
        for row_index, row in enumerate(rows):
            values = (row.get("rank", ""), row["pose_id"], row["source"], row.get("score", ""), row.get("native_term", ""))
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                item.setToolTip(row.get("reason", row["path"]))
                self.table.setItem(row_index, column, item)
        self.table.resizeColumnsToContents()
        generation = report["generation"]
        cpu = generation["cpu_seconds"]
        ranking = report["ranking"]["cpu_seconds"]
        summary = self._t(
            f"{len(rows)} poses únicas e {generation['candidate_count']} candidatas. CPU da geração e desduplicação {cpu:.2f} s. CPU da reclassificação {ranking:.2f} s.",
            f"{len(rows)} unique poses from {generation['candidate_count']} candidates. Generation and deduplication CPU {cpu:.2f} s. Ranking CPU {ranking:.2f} s.",
        )
        if report["status"] == "partial":
            reasons = [stage["error"] for stage in generation["stages"] if stage["error"]]
            reason = " ".join(reasons) or self._t("Consulte o recibo run.json.", "See the run.json receipt.")
            summary += f" {self._t('Resultado parcial.', 'Partial result.')} {reason}"
        if not report["executable"]["same_binary_as_benchmark"]:
            summary += " " + self._t("Executável diferente do usado na comparação.", "Executable differs from the comparison.")
        self.status.setText(summary)

    def _finished(self):
        self.worker.deleteLater()
        self.worker = None
        self.start_button.setEnabled(True)
        self.cancel_button.setEnabled(False)
        self.progress.hide()

    def _cancel(self):
        if self.worker and self.worker.isRunning():
            self.worker.requestInterruption()
            self.status.setText(self._t("Cancelando…", "Cancelling…"))
            self.cancel_button.setEnabled(False)

    def _open_result_directory(self):
        if self.result_directory is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.result_directory)))

    def reject(self):
        if self.worker and self.worker.isRunning():
            self._cancel()
            return
        super().reject()
