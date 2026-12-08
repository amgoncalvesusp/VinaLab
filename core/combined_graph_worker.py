"""Run frozen graph-guided trials in a killable, single-threaded process."""

import os
import sys
import time
from pathlib import Path

from core.combined_search import THREAD_LIMITS, trial_seeds


def _check_graph_mapping(space):
    from rdkit import Chem

    from coordipose.experiments.co_transfer.search.geometry import remarks

    labels = [line[len(b"REMARK SMILES "):].decode("ascii").strip()
              for line in space.template.splitlines()
              if line.startswith(b"REMARK SMILES ") and not line.startswith(b"REMARK SMILES IDX")]
    smiles = Chem.MolFromSmiles(labels[0]) if len(labels) == 1 else None
    original = dict(remarks(space.template, b"REMARK INDEX MAP"))
    canonical = dict(remarks(space.template, b"REMARK SMILES IDX"))
    if smiles is None or smiles.GetNumAtoms() != space.graph.GetNumAtoms():
        raise ValueError("Ligand PDBQT requires the matching Meeko SMILES and atom mapping.")
    graph = Chem.Mol(space.graph)
    for mol, by_index in ((graph, original), (smiles, canonical)):
        serials = tuple(by_index.get(i + 1) for i in range(mol.GetNumAtoms()))
        if None in serials or len(set(serials)) != len(serials):
            raise ValueError("Ligand PDBQT requires complete INDEX MAP and SMILES IDX records.")
        for atom, serial in zip(mol.GetAtoms(), serials, strict=True):
            atom.SetAtomMapNum(serial)
    if Chem.MolToSmiles(graph) != Chem.MolToSmiles(smiles):
        raise ValueError("Ligand SDF chemistry disagrees with the mapped PDBQT SMILES.")


def main(case_dir: Path, output_dir: Path, seed: int) -> int:
    for key in THREAD_LIMITS:
        os.environ[key] = "1"
    from coordipose.experiments.co_transfer.search.geometry import SearchInapplicable, load_context
    from coordipose.experiments.co_transfer.search.run import frozen_params, transferred_trial, write_json

    try:
        space = load_context(case_dir)
        _check_graph_mapping(space)
        params = frozen_params()
    except SearchInapplicable as exc:
        write_json(output_dir / "context.json", dict(status="inapplicable", stage=exc.stage, reason=str(exc)))
        return 0
    except (OSError, ValueError) as exc:
        write_json(output_dir / "context.json", dict(status="failed", stage="inputs", reason=str(exc)))
        return 1

    write_json(output_dir / "context.json", dict(status="ok", space=space.summary()))
    for trial_seed in trial_seeds(seed):
        folder = output_dir / str(trial_seed)
        folder.mkdir()
        result = transferred_trial(space, params, trial_seed, folder)
        write_json(folder / "result.json", {**result, "process_cpu_seconds": time.process_time()})
    return 0


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3])))
