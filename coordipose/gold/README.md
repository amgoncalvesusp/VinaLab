# CoordiPose with GOLD

Generate poses with CCDC GOLD and rank the resulting coordinates with the native CoordiPose D2 executable on Windows or Linux. The archive includes an editable, directly runnable [GOLD configuration](example_9H1D/gold.conf), prepared example inputs, and the Python bridge. Download the matching CoordiPose standalone binary from the [VinaLab releases](https://github.com/amgoncalvesusp/VinaLab/releases).

## Run the example

Use Python 3.10 or later, Open Babel 3.x (`obabel` on PATH), and the extracted CoordiPose standalone directory. Generating new GOLD poses requires an installed, licensed CCDC GOLD. Keep the Windows CoordiPose DLLs beside the executable.

1. Copy [example_9H1D](example_9H1D) to a writable work directory. Open its `gold.conf` in Hermes, or run GOLD from that directory. The configuration requests three poses using GoldScore and a zinc-centered cavity. For example, on Windows PowerShell use `& "C:\path\to\gold_win32.exe" gold.conf`; on Linux use your licensed installation's `gold_auto gold.conf`.
2. From the bridge directory, rescore the output. Replace paths to suit the installation. On Windows, use `python` and the path to `windows/coordipose.exe`.

   ```sh
   python3 gold_coordipose.py rescore --solutions /work/9H1D/output --receptor /work/9H1D/receptor.pdbqt --engine /opt/CoordiPose/linux/coordipose --center -15.737 -4.404 19.717 --size 34 --output /work/9H1D/coordipose
   ```

3. Read `ranking.csv` and open its named GOLD solution files in Hermes. D2 is sorted in ascending model units, with filename as the tiebreaker. GOLD's original GoldScore fitness, when present, is reported separately and increases with fitness. The output includes the converted PDBQT files, a combined `poses.pdbqt` indexed by the CSV's `model` column, conversion and scoring logs, tool versions, and SHA-256 input hashes.

For another receptor, prepare a single rigid receptor in both GOLD and CoordiPose formats, with identical heavy atoms and coordinates in the same frame. Prepare one protonated ligand per run. Create a fresh configuration in the working directory containing `protein.pdb` and `ligand.mol2`:

```sh
python3 /path/to/gold_coordipose.py config --center 10 12 14 --runs 10 --out gold.conf
```

Use the same center and a box large enough for *every* solution during rescoring. Supply a fresh output directory. A different native CoordiPose mode can be selected with `--mode coordipose-radial`.

## Scope and verification

GOLD docks with the fitness selected in its configuration. CoordiPose runs on the fixed output coordinates. No minimization, ligand realignment, or protein flexibility is applied by this bridge. Native `--score_only` uses its single-pose unbound-energy convention. These scores support a within-ligand ranking; their values are not calibrated binding free energies. D2 specializes eligible Zn/Co receptor sites. The independently distributed experimental heme Fe–N scorer can consume the combined PDBQT and the same prepared receptor using its own Vina-based profile and scoring instructions.

The adapter supports organic ligand atom types C, N, O, S, P, F, Cl, Br, I and H. GOLD virtual lone pairs are removed before conversion. The heavy-atom coordinates must match to the PDBQT rounding precision (0.00051 Å per coordinate), and the graph, atom typing, charges and torsion tree must remain consistent across solutions. A mismatch stops the batch before rankings are published. Different ligands, changed protonation, covalent complexes, flexible receptor ensembles and boron or metal-containing ligands require separate protocols.

GOLD's `gold_fitfunc_path` / `rescore_fitfunc_path` can load a GOLD scoring-API shared library. No compatible SDK headers or example interface were present in the tested CSD 2024.3 installation. The supplied configuration selects GoldScore for pose generation. The Python script and CoordiPose executables are external rescorers, not GOLD fitness-library plugins. Do not enter them as shared-library paths. [CCDC GOLD configuration manual, scoring functions](https://www.ccdc.cam.ac.uk/media/Documentation/409D221A-F167-455C-8BAC-9E81DADABC34/GOLD_conf_file_user_guide_2020_1.pdf#page=72)

The example uses public coordinates and ligand definitions from [RCSB PDB 9H1D](https://www.rcsb.org/structure/9H1D) and its A1IRR component. Prepared files were derived from the VinaLab D32–41 panel. Open Babel added hydrogens to the GOLD receptor. The two receptor representations contain the same 1,507 heavy atoms at matching coordinates, including Zn at (−15.737, −4.404, 19.717) Å. No GOLD engine, SDK, CCDC license, GOLD output files or CCDC example data are included. [PDB archive usage policy](https://www.rcsb.org/pages/policies)

The [verification receipt](verification.json) records a licensed Windows run using the supplied example configuration and the native fixed-pose D2 results for those GOLD solutions on Windows and Ubuntu. GOLD's genetic search can generate a different pose set on a new run. The CSV rank is reproducible for a given set of coordinates and the recorded software versions.
