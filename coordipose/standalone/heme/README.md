# CoordiPose heme Fe–N

This experimental command-line tool ranks fixed poses of one ligand at one user-selected receptor heme. It reproduces the corrected axial profile evaluated on 3K4F and on two human IDO1 complexes (2D0T and 5EK2). It calculates the Vina 1.2.7 energy at the submitted coordinates with an explicit common unbound reference of zero, then adds the frozen axial well and the ligand-specific Fe–N overlap correction. Lower scores rank first within a ligand. [Download CoordiPose-heme-1.2.0.zip](https://github.com/amgoncalvesusp/VinaLab/releases/download/v1.2.0/CoordiPose-heme-1.2.0.zip)

## Run the included example

Extract the ZIP and open a terminal in its main directory. Install Python 3.10 or later and NumPy. On Windows the Python launcher can be used in place of `python`.

```sh
python -m pip install numpy
python score.py --receptor example/receptor.pdbqt --site A:300 --poses example/poses.pdbqt --center 0 0 0 --size 12 12 12 --use-cache example/native_energies.json --output scored.csv
```

The example is a synthetic two-pose instrument check. It contains a planar heme fragment, a proximal histidine N and a monoatomic N-acceptor probe. Model 1 is on the free face, 2.15 Å from Fe. Its Vina energy is 1.477, its axial term is −2.000, its additional correction is −0.607 and its adjusted score is approximately −1.130. Model 2 lies on the occupied face and receives zero axial correction. No experimental affinity is represented by the example.

## Score your own poses

Use an environment with **NumPy and the official Vina 1.2.7 Python bindings**. The native calculation was tested on Ubuntu 24.04, including Ubuntu under WSL. If the Vina wheel is unavailable for your Python/platform, use a supported Linux environment and transfer its coordinate-bound cache for ranking in Windows. The standalone D2 executable and its Vinardo-based score serve a separate model. [Vina installation](https://autodock-vina.readthedocs.io/en/latest/installation.html)

```sh
python -m pip install numpy vina==1.2.7
python score.py --receptor example/receptor.pdbqt --site A:300 --poses example/poses.pdbqt --center 0 0 0 --size 12 12 12 --save-cache new-energies.json --output new-scores.csv
```

Replace the three example inputs and the box settings with those of your prepared system. Select the HEM residue by its PDBQT chain and residue number (for example `A:404`). The receptor must contain the selected Fe and four porphyrin nitrogens named NA, NB, NC and ND. Retain coordinating protein atoms and any waters required by your chosen receptor state. The scorer derives face occupancy from receptor N/O/S coordinates.

Provide one prepared ligand in PDBQT, either as a single pose or as several numbered MODEL/ENDMDL blocks with identical atom numbering, atom types, charges, protonation and torsion tree. Keep receptor and ligand in the same coordinate frame and enclose every ligand atom in the stated box. No crystal structure of the bound ligand, donor label, pose optimization or Vina output energy remark is required. Each ligand/receptor pair is scored separately. Ligand torsion normalization is inferred from the native energy components. Input that cannot establish that normalization is rejected.

The native calculation calls `score(0.0)` on each fixed pose. The cache binds all eight native energy fields to the exact receptor and pose bytes and the chosen box. Reuse an unmodified cache from a trusted native run with `--use-cache` in place of `--save-cache`. Keep original line endings when transferring files. Fresh output filenames are required.

The output CSV is sorted by the corrected score, with ties resolved by MODEL number. It lists the native Vina energy, axial term, additional correction, adjusted score, ligand torsion scale and serial number of the atom selected for axial scoring. A selected atom may receive a negligible term when it lies far from the metal. The serial number alone does not establish coordination. This workflow examines acceptor-like nitrogens represented by PDBQT type NA. Validation measured pose and donor recovery in fixed receptor structures; binding affinity and spin or oxidation-state selectivity remain uncalibrated.

## Distribution

As an implementation check, the fixed-pose scorer was rerun on 62 archived poses from seed 22037 in 2D0T (13), 5EK2 (11) and 3K4F (38). Native Linux rescoring reproduced the recorded corrected energies and their order in each pool. Windows replay reproduced the same rankings with a maximum numerical difference below 6 × 10⁻¹⁵. The three ligand torsion factors were 0.94477, 0.85079 and 0.77381, respectively.

The two archived scoring modules and frozen profile are included under `coordipose/experiments/heme_axial`. The SHA-256 manifest authenticates the other archive members against corruption. The optional receptor search and relaxation experiments remain separate from this fixed-pose scorer. The package contains neither Vina binaries nor GOLD software. [Source and release files](https://github.com/amgoncalvesusp/VinaLab/tree/v1.2.0/coordipose/standalone/heme)
