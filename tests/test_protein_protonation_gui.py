"""Exercise the experimental protein preparation through the Light Qt controls."""

import os
from pathlib import Path
from threading import Event
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from tabs.prepare_protein_tab import PrepareProteinTab


APP = QApplication.instance() or QApplication([])
PDB = "ATOM      1  CA  ALA A   1       0.000   0.000   0.000  1.00 10.00           C\nEND\n"


@pytest.fixture
def prepare_tab(tmp_path, monkeypatch):
    source = tmp_path / "protein.pdb"
    source.write_text(PDB, encoding="utf-8")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(source), "PDB"))
    tab = PrepareProteinTab()
    tab.retranslate_ui("en")
    tab.load_button.click()
    yield tab, tmp_path / "protein_prep.pdb"
    worker = getattr(tab, "_protonation_worker", None)
    if worker and worker.isRunning():
        worker.requestInterruption()
        assert worker.wait(5000)
    APP.processEvents()
    tab.close()


def _wait_for_protonation(tab):
    worker = tab._protonation_worker
    if worker is not None and worker.isRunning():
        loop = QEventLoop()
        timeout = QTimer()
        timeout.setSingleShot(True)
        timeout.timeout.connect(loop.quit)
        worker.finished.connect(loop.quit)
        timeout.start(12000)
        if worker.isRunning():
            loop.exec()
        assert timeout.isActive(), "Protein preparation worker timed out"
        timeout.stop()
    APP.processEvents()
    assert tab.run_button.isEnabled()


def test_experimental_is_off_by_default_and_plain_pdb_handoff_still_works(prepare_tab):
    tab, output = prepare_tab
    assert not tab.experimental_proton_checkbox.isChecked()
    assert not tab.ph_input.isEnabled()
    assert tab.proton_checkbox.isEnabled()
    assert tab.pdbqt_checkbox.isEnabled()
    paths = []
    tab.receptor_prepared.connect(paths.append)
    tab.run_button.click()
    assert output.read_text(encoding="utf-8") == PDB
    assert paths == [str(output)]


def test_experimental_uses_selected_ph_and_keeps_review_in_preparation(prepare_tab, monkeypatch):
    tab, output = prepare_tab
    report = output.with_suffix(".protonation.json")
    paths = []
    calls = []

    def backend(source, target, *, ph, chain, strip_hetero, keep_residues, cancel):
        calls.append((source, target, ph, chain, strip_hetero, set(keep_residues)))
        assert not cancel()
        target.write_text(PDB, encoding="utf-8")
        report.write_text("{}", encoding="utf-8")
        return SimpleNamespace(output_path=target, report_path=report, warnings=("Example warning",))

    monkeypatch.setattr("ui.protonation_worker.prepare_protein_at_ph", backend)
    monkeypatch.setattr(tab, "_add_hydrogens_stub", lambda *args: pytest.fail("Ran legacy hydrogen addition"))
    tab.receptor_prepared.connect(paths.append)
    tab.proton_checkbox.setChecked(True)
    tab.pdbqt_checkbox.setChecked(True)
    tab.experimental_proton_checkbox.click()
    assert not tab.proton_checkbox.isEnabled()
    assert not tab.pdbqt_checkbox.isEnabled()
    assert tab.output_edit.text() == str(output)
    tab.ph_input.setValue(6.25)
    tab.chain_combo.setCurrentText("A")
    tab.strip_checkbox.setChecked(True)
    tab.keep_residues_edit.setText("hem, Zn")
    tab.run_button.click()
    assert not tab.ph_input.isEnabled()
    assert tab.cancel_proton_button.isEnabled()
    _wait_for_protonation(tab)

    assert calls == [(tab.input_path, output, 6.25, "A", True, {"HEM", "ZN"})]
    assert not paths
    assert not tab.cancel_proton_button.isEnabled()
    assert tab.ph_input.isEnabled()
    assert tab.open_proton_report_button.isEnabled()
    log = tab.log_console.toPlainText()
    assert str(output) in log
    assert str(report) in log
    assert "Example warning" in log
    tab.convert_proton_button.click()
    assert paths == [str(output)]
    tab.ph_input.setValue(7.25)
    assert not tab.convert_proton_button.isEnabled()
    assert not tab.open_proton_report_button.isEnabled()


def test_experimental_cancellation_guards_close_and_restores_controls(prepare_tab, monkeypatch):
    from core.protein_protonation import ProtonationCancelled
    from mainwindow import MainWindow

    tab, output = prepare_tab
    output.write_bytes(b"existing output")
    check_cancel = Event()
    paths = []

    def backend(source, target, *, cancel, **options):
        assert check_cancel.wait(5)
        assert cancel()
        raise ProtonationCancelled("Cancelled")

    monkeypatch.setattr("ui.protonation_worker.prepare_protein_at_ph", backend)
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    window = SimpleNamespace(prepare_protein_tab=tab, lang="en",
                             converter_tab=SimpleNamespace(worker=None),
                             docking_tab=SimpleNamespace(worker=None))
    tab.receptor_prepared.connect(paths.append)
    tab.experimental_proton_checkbox.click()
    tab.run_button.click()
    try:
        event = QCloseEvent()
        MainWindow.closeEvent(window, event)
        assert not event.isAccepted()
        assert "protein" in warnings[0].lower()
        tab.cancel_proton_button.click()
        assert not tab.cancel_proton_button.isEnabled()
    finally:
        check_cancel.set()
    _wait_for_protonation(tab)

    assert "cancelled" in tab.proton_status.text().lower()
    assert tab.load_button.isEnabled()
    assert not tab.convert_proton_button.isEnabled()
    assert not paths
    assert output.read_bytes() == b"existing output"
    assert not output.with_suffix(".protonation.json").exists()


def test_experimental_failure_keeps_existing_target_and_can_retry(prepare_tab, monkeypatch):
    from core.protein_protonation import ProtonationError

    tab, output = prepare_tab
    output.write_bytes(b"existing output")
    paths = []

    def backend(*args, **options):
        raise ProtonationError("Unsupported residue A:42")

    monkeypatch.setattr("ui.protonation_worker.prepare_protein_at_ph", backend)
    tab.receptor_prepared.connect(paths.append)
    tab.experimental_proton_checkbox.click()
    tab.run_button.click()
    _wait_for_protonation(tab)

    assert "Unsupported residue A:42" in tab.log_console.toPlainText()
    assert "failed" in tab.proton_status.text().lower()
    assert tab.ph_input.isEnabled()
    assert not tab.open_proton_report_button.isEnabled()
    assert not tab.convert_proton_button.isEnabled()
    assert not paths
    assert output.read_bytes() == b"existing output"


@pytest.mark.parametrize("outcome", ["error", "cancelled", "success"])
def test_protonation_worker_stores_backend_outcome(tmp_path, monkeypatch, outcome):
    from core.protein_protonation import ProtonationCancelled, ProtonationResult
    from ui.protonation_worker import ProtonationWorker

    source, target = tmp_path / "source.pdb", tmp_path / "target.pdb"
    result = ProtonationResult(target, target.with_suffix(".protonation.json"), {}, ())

    def prepare(*args, **options):
        if outcome == "error":
            raise OSError("File unavailable")
        if outcome == "cancelled":
            raise ProtonationCancelled("Cancelled")
        return result

    monkeypatch.setattr("ui.protonation_worker.prepare_protein_at_ph", prepare)
    worker = ProtonationWorker(source, target, ph=7, chain=None, strip_hetero=False, keep_residues=frozenset())
    worker.run()
    assert worker.result is (result if outcome == "success" else None)
    assert worker.cancelled is (outcome == "cancelled")
    assert worker.error == ("File unavailable" if outcome == "error" else "")


def test_protonated_structure_remains_unsent_until_explicit_review(prepare_tab, monkeypatch):
    from PySide6.QtGui import QDesktopServices

    tab, output = prepare_tab
    report = output.with_suffix(".protonation.json")
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(Path(url.toLocalFile())) or True)

    def backend(source, target, **options):
        target.write_text(PDB, encoding="utf-8")
        report.write_text("{}", encoding="utf-8")
        return SimpleNamespace(output_path=target, report_path=report, warnings=())

    monkeypatch.setattr("ui.protonation_worker.prepare_protein_at_ph", backend)
    tab.experimental_proton_checkbox.click()
    tab.run_button.click()
    _wait_for_protonation(tab)
    tab.open_proton_report_button.click()
    assert opened == [report]


@pytest.mark.parametrize("molecule_type,backend", [("receptor", "openbabel"), ("ligand", "auto")])
def test_converter_blocks_unguarded_backends_for_manually_selected_ph_pdb(
    tmp_path, monkeypatch, molecule_type, backend,
):
    from core.converter import FileConverter
    from ui.converter_widget import ConversionWorker

    source = tmp_path / "reviewed.pdb"
    source.write_text("REMARK 950 VINALAB PH PREPARATION\n" + PDB, encoding="utf-8")
    output = source.with_suffix(".pdbqt")
    output.write_bytes(b"existing output")

    def unexpected_conversion(*args, **kwargs):
        pytest.fail("Called an unguarded converter")

    monkeypatch.setattr(FileConverter, "_convert_via_openbabel", unexpected_conversion)
    monkeypatch.setattr(FileConverter, "convert_ligand", unexpected_conversion)
    result = ConversionWorker([source], output, molecule_type, backend)._convert_one(source, output)
    assert not result.success
    assert "pH" in result.errors
    assert output.read_bytes() == b"existing output"


def test_converter_prepared_handoff_clears_previous_receptor_result(tmp_path):
    from core.converter import ConversionResult
    from ui.converter_widget import ConverterWidget

    source = tmp_path / "reviewed.pdb"
    source.write_text("REMARK 950 VINALAB PH PREPARATION\n" + PDB, encoding="utf-8")
    converter = ConverterWidget()
    converter.retranslate_ui("en")
    converter.type_combo.setCurrentIndex(1)
    converter.backend_combo.setCurrentIndex(converter.backend_combo.findData("openbabel"))
    converter.last_results = [ConversionResult(True, tmp_path / "old.pdbqt", "", "")]
    converter.use_button.show()

    assert converter.select_prepared_receptor(source)
    assert converter.input_paths == [source]
    assert converter.backend_combo.currentData() == "auto"
    assert converter.last_results == []
    assert converter.use_button.isHidden()
    assert "pH" in converter.note_label.text()
    converter.close()


def test_real_peptide_can_be_prepared_reviewed_and_converted(tmp_path, monkeypatch):
    import json
    from core.protein_protonation import ProtonationError, _helper_command
    from mainwindow import MainWindow

    Chem = pytest.importorskip("rdkit.Chem")
    AllChem = pytest.importorskip("rdkit.Chem.AllChem")
    pytest.importorskip("openbabel")
    try:
        _helper_command()
    except ProtonationError as exc:
        pytest.skip(str(exc))

    monkeypatch.setattr("tabs.results_tab.QWebEngineView", None)
    monkeypatch.setattr("core.environment_manager.EnvironmentManager._user_data_dir", lambda self: tmp_path / "prefs")
    monkeypatch.setattr(MainWindow, "_show_welcome_if_needed", lambda self: None)
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    peptide = Chem.AddHs(Chem.MolFromSequence("AHDA"))
    assert AllChem.EmbedMolecule(peptide, randomSeed=42) == 0
    source = tmp_path / "peptide.pdb"
    Chem.MolToPDBFile(Chem.RemoveHs(peptide), str(source))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(source), "PDB"))

    window = MainWindow()
    window.retranslate_ui("en")
    tab, converter = window.prepare_protein_tab, window.converter_tab
    tab.load_button.click()
    tab.experimental_proton_checkbox.click()
    tab.ph_input.setValue(5)
    try:
        tab.run_button.click()
        _wait_for_protonation(tab)
        assert tab.convert_proton_button.isEnabled(), tab.log_console.toPlainText()
        assert window.tabs.currentWidget() is tab
        tab.convert_proton_button.click()
        assert window.tabs.currentWidget() is converter
        converter.convert_button.click()
        assert converter.worker is not None
        assert converter.worker.wait(12000)
        APP.processEvents()
        assert len(converter.last_results) == 1
        result = converter.last_results[0]
        assert result.success, result.errors
        report = json.loads(result.output_path.with_suffix(".pdbqt.protonation.json").read_text(encoding="utf-8"))
        assert report["ph"] == 5
        assert report["pdbqt"]["polar_hydrogens"] > 0
        assert sum(row[17:20] == "HIS" and row[12:16].strip() in {"HD1", "HE2"}
                   and row[77:].strip() == "HD" for row in result.output_path.read_text().splitlines()) == 2
    finally:
        window.close()
