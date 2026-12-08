# -*- coding: utf-8 -*-
"""Protein preparation tab with optional pH-dependent protonation."""

from __future__ import annotations

from pathlib import Path
import tempfile

from PySide6.QtCore import QLocale, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QTextCursor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.file_utils import hetatm_residue_counts, hetatm_residue_lines
from core.i18n import I18n
from core.scrolling import ScrollManager
from ui.converter_widget import ConversionWorker
from ui.protonation_worker import ProtonationWorker


class PrepareProteinTab(QWidget):
    """Prepare and review a receptor structure before docking conversion."""

    receptor_prepared = Signal(str)
    reference_selected = Signal(str)

    def __init__(self) -> None:
        """Build prepare-protein controls."""
        super().__init__()
        self.lang = "pt"
        self.input_path: Path | None = None

        self.title_label = QLabel()
        self.input_label = QLabel()
        self.input_edit = QLineEdit()
        self.input_edit.setReadOnly(True)
        self.load_button = QPushButton()

        self.strip_group = QGroupBox()
        self.strip_checkbox = QCheckBox()
        self.keep_residues_label = QLabel()
        self.keep_residues_edit = QLineEdit()
        self.keep_residues_edit.setPlaceholderText("HEM, MG, ZN")

        self.chain_group = QGroupBox()
        self.chain_label = QLabel()
        self.chain_combo = QComboBox()
        self.chain_combo.addItem("(todas)")

        self.ligand_group = QGroupBox()
        self.ligand_label = QLabel()
        self.ligand_combo = QComboBox()
        self.extract_button = QPushButton()
        self.extract_button.setEnabled(False)
        self.reference_button = QPushButton()
        self.reference_button.setEnabled(False)
        self.extracted_ligand = None
        self.reference_button.clicked.connect(self._use_reference)

        self.proton_group = QGroupBox()
        self.proton_checkbox = QCheckBox()
        self.experimental_proton_checkbox = QCheckBox()
        self.ph_label = QLabel()
        self.ph_input = QDoubleSpinBox()
        self.ph_input.setRange(0.0, 14.0)
        self.ph_input.setDecimals(2)
        self.ph_input.setSingleStep(0.1)
        self.ph_input.setValue(7.0)
        self.ph_label.setBuddy(self.ph_input)
        self.proton_note = QLabel()
        self.proton_note.setWordWrap(True)
        self.proton_status = QLabel()
        self.proton_status.setTextFormat(Qt.TextFormat.PlainText)
        self.proton_status.setWordWrap(True)
        self.cancel_proton_button = QPushButton()
        self.open_proton_report_button = QPushButton()
        self.convert_proton_button = QPushButton()
        self._protonation_worker: ProtonationWorker | None = None
        self._proton_status_key = ""
        self._protonated_path: Path | None = None
        self._proton_report_path: Path | None = None

        self.output_label = QLabel()
        self.output_edit = QLineEdit()
        self.output_edit.setReadOnly(True)
        self.output_button = QPushButton()
        self.pdbqt_checkbox = QCheckBox()
        self._conversion_worker = None
        self._preparation_directory = None

        self.run_button = QPushButton()
        self.log_console = QTextEdit()
        self.log_console.setReadOnly(True)

        self._build_ui()
        self._connect_signals()
        self.retranslate_ui(self.lang)

    def retranslate_ui(self, lang: str) -> None:
        """Apply PT-BR/EN labels."""
        self.lang = lang
        is_pt = lang == "pt"
        self.title_label.setText("Preparar Proteína" if is_pt else "Prepare Protein")
        self.input_label.setText("Arquivo PDB:" if is_pt else "PDB file:")
        self.load_button.setText("Carregar PDB..." if is_pt else "Load PDB...")
        self.strip_group.setTitle(
            "Remoção de ligantes (HETATM)" if is_pt else "Strip ligands (HETATM)"
        )
        self.strip_checkbox.setText(
            "Remover registros HETATM" if is_pt else "Remove HETATM records"
        )
        self.keep_residues_label.setText(
            "Manter resíduos (vírgula):" if is_pt else "Keep residues (comma):"
        )
        self.chain_group.setTitle("Seleção de cadeia" if is_pt else "Chain selection")
        self.chain_label.setText("Cadeia:" if is_pt else "Chain:")
        self.ligand_group.setTitle(
            "Ligante co-cristalizado" if is_pt else "Co-crystallized ligand"
        )
        self.ligand_label.setText("Resíduo HETATM:" if is_pt else "HETATM residue:")
        self.extract_button.setText(
            "Extrair ligante..." if is_pt else "Extract ligand..."
        )
        self.reference_button.setText("Usar como referência" if is_pt else "Use as reference")
        self.pdbqt_checkbox.setText("Salvar diretamente em PDBQT (Meeko)" if is_pt else "Save directly as PDBQT (Meeko)")
        self.proton_group.setTitle("Protonação" if is_pt else "Protonation")
        self.proton_checkbox.setText(I18n.get("pp_add_h_legacy", lang))
        self.experimental_proton_checkbox.setText(I18n.get("pp_ph_experimental", lang))
        self.ph_label.setText("pH")
        self.ph_input.setAccessibleName("pH")
        self.ph_input.setLocale(QLocale("pt_BR" if is_pt else "en_US"))
        self.proton_status.setText(I18n.get(self._proton_status_key, lang))
        self.cancel_proton_button.setText(I18n.get("pp_ph_cancel", lang))
        self.open_proton_report_button.setText(I18n.get("pp_ph_open_report", lang))
        self.convert_proton_button.setText(I18n.get("pp_ph_convert", lang))
        self._update_proton_controls()
        self.output_label.setText("Arquivo de saída:" if is_pt else "Output file:")
        self.output_button.setText("Procurar..." if is_pt else "Browse...")
        self.run_button.setText("Preparar e salvar" if is_pt else "Prepare and save")

    def _build_ui(self) -> None:
        """Lay out the tab inside a scroll area."""
        outer = QVBoxLayout(self)
        content = QWidget()
        layout = QVBoxLayout(content)

        layout.addWidget(self.title_label)

        input_row = QHBoxLayout()
        input_row.addWidget(self.input_label)
        input_row.addWidget(self.input_edit)
        input_row.addWidget(self.load_button)
        layout.addLayout(input_row)

        strip_layout = QVBoxLayout(self.strip_group)
        strip_layout.addWidget(self.strip_checkbox)
        keep_row = QHBoxLayout()
        keep_row.addWidget(self.keep_residues_label)
        keep_row.addWidget(self.keep_residues_edit)
        strip_layout.addLayout(keep_row)
        layout.addWidget(self.strip_group)

        chain_layout = QHBoxLayout(self.chain_group)
        chain_layout.addWidget(self.chain_label)
        chain_layout.addWidget(self.chain_combo)
        chain_layout.addStretch()
        layout.addWidget(self.chain_group)

        ligand_layout = QVBoxLayout(self.ligand_group)
        ligand_layout.addWidget(self.ligand_label)
        ligand_layout.addWidget(self.ligand_combo)
        ligand_actions = QHBoxLayout()
        ligand_actions.addWidget(self.extract_button)
        ligand_actions.addWidget(self.reference_button)
        ligand_layout.addLayout(ligand_actions)
        layout.addWidget(self.ligand_group)

        proton_layout = QVBoxLayout(self.proton_group)
        proton_layout.addWidget(self.proton_checkbox)
        proton_layout.addWidget(self.experimental_proton_checkbox)
        ph_row = QHBoxLayout()
        ph_row.addWidget(self.ph_label)
        ph_row.addWidget(self.ph_input)
        ph_row.addStretch()
        proton_layout.addLayout(ph_row)
        proton_layout.addWidget(self.proton_note)
        layout.addWidget(self.proton_group)

        output_row = QHBoxLayout()
        output_row.addWidget(self.output_label)
        output_row.addWidget(self.output_edit)
        output_row.addWidget(self.output_button)
        layout.addLayout(output_row)
        layout.addWidget(self.pdbqt_checkbox)

        run_row = QHBoxLayout()
        run_row.addWidget(self.run_button)
        run_row.addWidget(self.cancel_proton_button)
        layout.addLayout(run_row)
        layout.addWidget(self.proton_status)
        review_row = QHBoxLayout()
        review_row.addWidget(self.open_proton_report_button)
        review_row.addWidget(self.convert_proton_button)
        layout.addLayout(review_row)
        layout.addWidget(self.log_console)
        layout.addStretch()

        outer.addWidget(ScrollManager.wrap(content))

    def _connect_signals(self) -> None:
        """Wire button clicks."""
        self.load_button.clicked.connect(self._pick_input)
        self.output_button.clicked.connect(self._pick_output)
        self.run_button.clicked.connect(self._run_preparation)
        self.extract_button.clicked.connect(self._extract_ligand)
        self.pdbqt_checkbox.toggled.connect(self._update_output_format)
        self.experimental_proton_checkbox.toggled.connect(self._experimental_proton_changed)
        self.ph_input.valueChanged.connect(self._invalidate_proton_result)
        self.chain_combo.currentIndexChanged.connect(self._invalidate_proton_result)
        self.strip_checkbox.toggled.connect(self._invalidate_proton_result)
        self.keep_residues_edit.textChanged.connect(self._invalidate_proton_result)
        self.output_edit.textChanged.connect(self._invalidate_proton_result)
        self.cancel_proton_button.clicked.connect(self._cancel_protonation)
        self.open_proton_report_button.clicked.connect(self._open_proton_report)
        self.convert_proton_button.clicked.connect(self._use_protonated_receptor)

    def _update_output_format(self) -> None:
        if self.output_edit.text():
            direct_pdbqt = self.pdbqt_checkbox.isChecked() and not self.experimental_proton_checkbox.isChecked()
            suffix = ".pdbqt" if direct_pdbqt else ".pdb"
            self.output_edit.setText(str(Path(self.output_edit.text()).with_suffix(suffix)))

    def _pick_input(self) -> None:
        """Open a native file dialog for PDB selection."""
        file_name, _ = QFileDialog.getOpenFileName(
            self,
            "Selecionar PDB" if self.lang == "pt" else "Select PDB",
            "",
            "PDB (*.pdb);;Todos os arquivos (*)",
        )
        if not file_name:
            return
        self._clear_proton_result()
        self.input_path = Path(file_name)
        self.input_edit.setText(str(self.input_path))
        self._populate_chains()
        self._populate_ligands()
        self._suggest_output()

    def _pick_output(self) -> None:
        """Pick the prepared-PDB output path."""
        direct_pdbqt = self.pdbqt_checkbox.isEnabled() and self.pdbqt_checkbox.isChecked()
        file_name, _ = QFileDialog.getSaveFileName(
            self,
            "Salvar PDB preparado" if self.lang == "pt" else "Save prepared PDB",
            "",
            "PDBQT (*.pdbqt)" if direct_pdbqt else "PDB (*.pdb)",
        )
        if file_name:
            self.output_edit.setText(str(Path(file_name)))

    def _suggest_output(self) -> None:
        """Suggest an output path next to the input file."""
        if not self.input_path:
            return
        suggestion = self.input_path.with_name(f"{self.input_path.stem}_prep.pdb")
        self.output_edit.setText(str(suggestion))
        self._update_output_format()

    def _populate_chains(self) -> None:
        """Parse chain IDs from the input PDB and fill the combo box."""
        self.chain_combo.clear()
        self.chain_combo.addItem("(todas)" if self.lang == "pt" else "(all)")
        if not self.input_path or not self.input_path.exists():
            return
        try:
            text = self.input_path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            self.log_console.append(("Erro ao ler PDB: " if self.lang == "pt" else "Could not read PDB: ") + str(exc))
            return
        chains: list[str] = []
        for line in text.splitlines():
            if not line.startswith(("ATOM", "HETATM")):
                continue
            if len(line) <= 21:
                continue
            chain_id = line[21].strip()
            if chain_id and chain_id not in chains:
                chains.append(chain_id)
        for chain_id in chains:
            self.chain_combo.addItem(chain_id)
        self.log_console.append(
            f"{len(chains)} cadeia(s) detectada(s): {', '.join(chains) or '—'}"
        )

    def _populate_ligands(self) -> None:
        """List HETATM residues so a co-crystal ligand can be extracted as its own PDB.

        Waters are skipped; everything else (inhibitors, cofactors, cryoprotectants
        such as GOL) is offered with its atom count so the real ligand is obvious.
        """
        self.ligand_combo.clear()
        self.extract_button.setEnabled(False)
        self.reference_button.setEnabled(False)
        self.extracted_ligand = None
        if not self.input_path or not self.input_path.exists():
            return
        try:
            text = self.input_path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            self.log_console.append(f"Erro ao ler PDB: {exc}")
            return
        counts = hetatm_residue_counts(text)
        for (resname, chain, resseq), atom_count in sorted(counts.items()):
            label = f"{resname} {chain}{resseq} ({atom_count} {'átomos' if self.lang == 'pt' else 'atoms'})"
            self.ligand_combo.addItem(label, (resname, chain, resseq))
        self.extract_button.setEnabled(bool(counts))
        self.log_console.append(
            f"{len(counts)} ligante(s) HETATM detectado(s)." if self.lang == "pt"
            else f"{len(counts)} HETATM ligand(s) found (waters excluded)."
        )

    def _extract_ligand(self) -> None:
        """Write the selected HETATM residue to its own PDB file."""
        selection = self.ligand_combo.currentData()
        if not self.input_path or selection is None:
            QMessageBox.warning(
                self,
                I18n.get("pp_prepare_title", self.lang),
                "Carregue um PDB e selecione um resíduo HETATM."
                if self.lang == "pt"
                else "Load a PDB and select a HETATM residue.",
            )
            return
        resname, chain, resseq = selection
        suggested = self.input_path.with_name(
            f"{self.input_path.stem}_{resname}_{chain or 'X'}{resseq}.pdb"
        )
        file_name, _ = QFileDialog.getSaveFileName(
            self,
            "Salvar ligante extraído" if self.lang == "pt" else "Save extracted ligand",
            str(suggested),
            "PDB (*.pdb)",
        )
        if not file_name:
            return
        output_path = Path(file_name)
        try:
            lines = hetatm_residue_lines(
                self.input_path.read_text(encoding="utf-8", errors="replace"),
                (resname, chain, resseq),
            )
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text("\n".join(lines + ["END"]) + "\n", encoding="utf-8")
        except OSError as exc:
            QMessageBox.warning(
                self,
                I18n.get("pp_prepare_title", self.lang),
                I18n.get("pp_save_fail", self.lang).format(exc=exc),
            )
            return
        self.log_console.append(
            ("Ligante salvo: " if self.lang == "pt" else "Ligand saved: ") + str(output_path)
        )

        self.extracted_ligand = output_path
        self.reference_button.setEnabled(True)

    def _use_reference(self):
        if self.extracted_ligand is not None:
            self.reference_selected.emit(str(self.extracted_ligand))

    def _experimental_proton_changed(self) -> None:
        self._invalidate_proton_result()
        self._update_output_format()
        self._update_proton_controls()

    def _update_proton_controls(self) -> None:
        experimental = self.experimental_proton_checkbox.isChecked()
        busy = self._protonation_worker is not None
        self.ph_input.setEnabled(experimental and not busy)
        self.ph_label.setEnabled(experimental and not busy)
        self.proton_checkbox.setEnabled(not experimental and not busy)
        self.pdbqt_checkbox.setEnabled(not experimental and not busy)
        self.proton_note.setText(I18n.get("pp_ph_note" if experimental else "pp_h_note", self.lang))
        self.cancel_proton_button.setVisible(busy)
        self.cancel_proton_button.setEnabled(busy and self._proton_status_key == "pp_ph_running")
        ready = self._protonated_path is not None and not busy
        for control in (self.open_proton_report_button, self.convert_proton_button):
            control.setVisible(ready)
            control.setEnabled(ready)

    def _set_proton_busy(self, busy: bool) -> None:
        for control in (self.run_button, self.load_button, self.output_button, self.strip_group,
                        self.chain_group, self.ligand_group, self.experimental_proton_checkbox):
            control.setEnabled(not busy)
        self._update_proton_controls()

    def _set_proton_status(self, key: str) -> None:
        self._proton_status_key = key
        self.proton_status.setText(I18n.get(key, self.lang))

    def _clear_proton_result(self) -> None:
        self._protonated_path = None
        self._proton_report_path = None
        self._set_proton_status("")
        self._update_proton_controls()

    def _invalidate_proton_result(self) -> None:
        if self._protonated_path is not None:
            self._clear_proton_result()

    def _run_protonation(self, output_path: Path) -> None:
        self._update_output_format()
        worker = ProtonationWorker(
            self.input_path, output_path.with_suffix(".pdb"), ph=self.ph_input.value(),
            chain=self._selected_chain(), strip_hetero=self.strip_checkbox.isChecked(),
            keep_residues=self._keep_residues(),
        )
        self._protonation_worker = worker
        self._set_proton_status("pp_ph_running")
        self._set_proton_busy(True)
        worker.finished.connect(self._protonation_finished)
        worker.start()

    def _cancel_protonation(self) -> None:
        if self._protonation_worker is not None:
            self._protonation_worker.requestInterruption()
            self._set_proton_status("pp_ph_cancelling")
            self._update_proton_controls()

    def _protonation_finished(self) -> None:
        worker = self._protonation_worker
        if worker is None:
            return
        self._protonation_worker = None
        worker.deleteLater()
        result = worker.result
        if result is not None:
            self._protonated_path = result.output_path
            self._proton_report_path = result.report_path
            self._set_proton_status("pp_ph_ready")
            self._append_proton_log(I18n.get("pp_ph_result", self.lang).format(
                pdb=result.output_path, report=result.report_path,
            ))
            warnings = result.warnings
            if self.lang == "pt":
                warnings = getattr(result, "report", {}).get("warnings_pt", warnings)
            for warning in warnings:
                self._append_proton_log(warning)
        elif worker.cancelled:
            self._set_proton_status("pp_ph_cancelled")
        else:
            self._set_proton_status("pp_ph_failed")
            self._append_proton_log(worker.error)
        self._set_proton_busy(False)

    def _append_proton_log(self, message: str) -> None:
        self.log_console.moveCursor(QTextCursor.MoveOperation.End)
        prefix = "\n" if not self.log_console.document().isEmpty() else ""
        self.log_console.insertPlainText(prefix + message)

    def _open_proton_report(self) -> None:
        report = self._proton_report_path
        if report is not None and not QDesktopServices.openUrl(QUrl.fromLocalFile(str(report.resolve()))):
            self._append_proton_log(I18n.get("pp_ph_open_failed", self.lang).format(report=report))

    def _use_protonated_receptor(self) -> None:
        if self._protonated_path is not None:
            self.receptor_prepared.emit(str(self._protonated_path))

    def _keep_residues(self) -> frozenset[str]:
        return frozenset(
            token.strip().upper()
            for token in self.keep_residues_edit.text().split(",")
            if token.strip()
        )

    def _selected_chain(self) -> str | None:
        chain = self.chain_combo.currentText()
        return chain if len(chain) == 1 else None

    def _run_preparation(self) -> None:
        """Prepare the selected structure using the requested mode."""
        if self._protonation_worker is not None:
            return
        if not self.input_path or not self.input_path.exists():
            QMessageBox.warning(
                self,
                I18n.get("pp_prepare_title", self.lang),
                I18n.get("pp_select_valid_pdb", self.lang),
            )
            return
        output_text = self.output_edit.text().strip()
        if not output_text:
            QMessageBox.warning(
                self,
                I18n.get("pp_prepare_title", self.lang),
                I18n.get("pp_define_output", self.lang),
            )
            return
        output_path = Path(output_text)
        self._clear_proton_result()
        if self.experimental_proton_checkbox.isChecked():
            self._run_protonation(output_path)
            return
        pdbqt_output = output_path.with_suffix(".pdbqt") if self.pdbqt_checkbox.isChecked() else None
        if pdbqt_output is not None:
            self._preparation_directory = tempfile.TemporaryDirectory(prefix="vinalab_prepare_")
            output_path = Path(self._preparation_directory.name) / "prepared.pdb"

        try:
            lines = self.input_path.read_text(
                encoding="utf-8", errors="replace"
            ).splitlines()
        except OSError as exc:
            QMessageBox.warning(
                self,
                I18n.get("pp_prepare_title", self.lang),
                I18n.get("pp_read_fail", self.lang).format(exc=exc),
            )
            return

        keep_residues = self._keep_residues()
        chain_filter = self._selected_chain()

        kept: list[str] = []
        removed_hetatm = 0
        skipped_chain = 0
        for line in lines:
            if line.startswith("HETATM") and self.strip_checkbox.isChecked():
                resname = line[17:20].strip().upper() if len(line) > 20 else ""
                if resname not in keep_residues:
                    removed_hetatm += 1
                    continue
            if line.startswith(("ATOM", "HETATM")) and chain_filter is not None:
                line_chain = line[21] if len(line) > 21 else ""
                if line_chain != chain_filter:
                    skipped_chain += 1
                    continue
            kept.append(line)

        try:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text("\n".join(kept) + "\n", encoding="utf-8")
        except OSError as exc:
            QMessageBox.warning(
                self,
                I18n.get("pp_prepare_title", self.lang),
                I18n.get("pp_save_fail", self.lang).format(exc=exc),
            )
            return

        self.log_console.append(
            f"PDB preparado salvo em {output_path}. HETATM removidos: {removed_hetatm}; "
            f"linhas descartadas por cadeia: {skipped_chain}."
        )

        if self.proton_checkbox.isChecked():
            self._add_hydrogens_stub(output_path)

        if pdbqt_output is not None:
            self.run_button.setEnabled(False)
            self._conversion_worker = ConversionWorker([output_path], pdbqt_output, "receptor")
            self._conversion_worker.log_signal.connect(self.log_console.append)
            self._conversion_worker.finished_signal.connect(self._pdbqt_finished)
            self._conversion_worker.start()
        else:
            self.receptor_prepared.emit(str(output_path))

    def _pdbqt_finished(self, results) -> None:
        self._conversion_worker.wait()
        self.run_button.setEnabled(True)
        if self._preparation_directory is not None:
            self._preparation_directory.cleanup()
            self._preparation_directory = None
        if results and results[0].success:
            self.receptor_prepared.emit(str(results[0].output_path))
        else:
            QMessageBox.warning(self, I18n.get("pp_prepare_title", self.lang),
                                results[0].errors if results else "PDBQT não gerado.")

    def _add_hydrogens_stub(self, output_path: Path) -> None:
        """Use Open Babel's explicit hydrogen addition for the basic option."""
        import subprocess
        import sys
        from core.native_tools import find_obabel_executable, native_tool_env

        obabel = find_obabel_executable()
        if obabel is None:
            QMessageBox.information(
                self,
                I18n.get("pp_add_h_title", self.lang),
                I18n.get("pp_obabel_missing", self.lang),
            )
            self.log_console.append(
                f"Adição de hidrogênios solicitada para {output_path.name} — Open Babel indisponível."
            )
            return

        no_window = subprocess.CREATE_NO_WINDOW if sys.platform.startswith("win") else 0
        protonated_path = output_path.with_name(f"{output_path.stem}_H.pdb")
        try:
            completed = subprocess.run(
                [str(obabel), str(output_path), "-O", str(protonated_path), "-h"],
                env=native_tool_env(obabel),
                capture_output=True,
                text=True,
                check=False,
                creationflags=no_window,
            )
        except OSError as exc:
            QMessageBox.warning(
                self,
                I18n.get("pp_add_h_title", self.lang),
                I18n.get("pp_obabel_run_fail", self.lang).format(exc=exc),
            )
            return

        if completed.returncode != 0 or not protonated_path.exists():
            message = (
                completed.stderr.strip()
                or completed.stdout.strip()
                or "Open Babel retornou erro."
            )
            QMessageBox.warning(self, I18n.get("pp_add_h_title", self.lang), message)
            self.log_console.append(f"Adição de hidrogênios falhou: {message}")
            return

        try:
            output_path.write_text(
                protonated_path.read_text(encoding="utf-8", errors="replace"),
                encoding="utf-8",
            )
        finally:
            try:
                protonated_path.unlink(missing_ok=True)
            except OSError:
                pass

        self.log_console.append(
            ("Hidrogênios adicionados via Open Babel em " if self.lang == "pt"
             else "Hydrogens added with Open Babel to ") + output_path.name
        )
