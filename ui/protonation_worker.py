"""Run experimental protein preparation outside the Qt GUI thread."""

from pathlib import Path

from PySide6.QtCore import QThread

from core.protein_protonation import ProtonationCancelled, ProtonationResult, prepare_protein_at_ph


class ProtonationWorker(QThread):
    """Store one preparation outcome for the GUI's finished callback."""

    def __init__(
        self,
        source: Path,
        target: Path,
        *,
        ph: float,
        chain: str | None,
        strip_hetero: bool,
        keep_residues: frozenset[str],
    ) -> None:
        super().__init__()
        self.source = source
        self.target = target
        self.ph = ph
        self.chain = chain
        self.strip_hetero = strip_hetero
        self.keep_residues = keep_residues
        self.result: ProtonationResult | None = None
        self.error = ""
        self.cancelled = False

    def run(self) -> None:
        try:
            self.result = prepare_protein_at_ph(
                self.source, self.target, ph=self.ph, chain=self.chain,
                strip_hetero=self.strip_hetero, keep_residues=self.keep_residues,
                cancel=self.isInterruptionRequested,
            )
        except ProtonationCancelled:
            self.cancelled = True
        except Exception as exc:
            self.error = str(exc) or type(exc).__name__
