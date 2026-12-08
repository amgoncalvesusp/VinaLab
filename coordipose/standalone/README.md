# CoordiPose standalone

CoordiPose 0.1.1-d2 is the CPU docking engine distributed with VinaLab Light 1.2.0. The independent download includes the Windows and Linux x86-64 executables, the Windows runtime DLLs supplied with the engine, a small test system and the CMake source kit. It runs without the Light GUI or a Python environment. [Download the standalone ZIP](https://github.com/amgoncalvesusp/VinaLab/releases/download/v1.2.0/CoordiPose-standalone-1.2.0.zip) · [Release and checksums](https://github.com/amgoncalvesusp/VinaLab/releases/tag/v1.2.0)

## Score a prepared pose

Extract the archive and open a terminal in the extracted `CoordiPose-standalone-1.2.0` directory. The example contains a synthetic tetrahedral Zn receptor fragment with three occupied coordination sites and an oxygen probe placed along the fourth direction. It tests the executable and element typing. The score is expressed in model units.

Windows PowerShell:

```powershell
.\windows\coordipose.exe --version
.\windows\coordipose.exe --scoring coordipose --receptor example/site.pdbqt --ligand example/probe.pdbqt --config example/box.txt --score_only --cpu 1
```

Linux:

```sh
chmod +x linux/coordipose
./linux/coordipose --version
./linux/coordipose --scoring coordipose --receptor example/site.pdbqt --ligand example/probe.pdbqt --config example/box.txt --score_only --cpu 1
```

The example should report `receptor_donors=3 term=directional`, `Zn=1 Co=0` and a score of approximately **−3.335**. On Windows, keep the three Boost DLLs beside the executable. The Windows build uses the Microsoft Visual C++ x64 runtime. On Linux, the executable is statically linked.

## Dock a ligand

Supply a rigid receptor and ligand in **PDBQT**, with the metal retained and the ligand atom types and protonation state checked. Copy the six settings in `example/box.txt` to a new configuration file and enter the pocket center and dimensions in ångströms. This example starts a search and writes its predicted poses:

```sh
./linux/coordipose --scoring coordipose --receptor receptor.pdbqt --ligand ligand.pdbqt --config box.txt --seed 19 --cpu 1 --out docked.pdbqt
```

Use `--scoring coordipose-radial` for the radial control. On Windows use `.\windows\coordipose.exe` with the same arguments. The engine reports which treatment it used for the receptor sites. Directional scoring requires a compatible tetrahedral vacancy. Other Zn sites use the radial term; Co sites outside its supported geometry retain the Vinardo baseline. Ligand support also includes the tested class of neutral trigonal arylboronic acids in noncovalent docking. Heme and other metal-specific research profiles have separate validation records. [Engine scope and benchmarks](https://github.com/amgoncalvesusp/VinaLab/tree/v1.2.0/coordipose)

## Verify and rebuild

`SHA256SUMS.txt` records every other file inside the archive. On Linux run `sha256sum -c SHA256SUMS.txt`. On Windows use `Get-FileHash` with SHA256 to check individual files against the manifest. The distribution includes the engine build instructions and pinned upstream revision in `coordipose/native/README.md` and `coordipose/native/artifact_provenance.json`. Building the source kit requires Git, CMake, a C++17 compiler, Boost and access to the pinned AutoDock Vina sources. To relink against system libraries, set `COORDIPOSE_STATIC_LINUX=OFF` and `COORDIPOSE_STATIC_BOOST=OFF` at CMake configuration. To regenerate this ZIP from the Light checkout:

```sh
python coordipose/standalone/build.py --version 1.2.0 --output dist/standalone
```

CoordiPose modifies AutoDock Vina 1.2.7. The archive includes the Apache 2.0 project and upstream license texts, Boost license, and copyright and license notices for the GNU runtime components. The Ubuntu 24.04 build used GNU C++ 13.3, Boost 1.83 and glibc 2.39. The linked source packages are identified by the compiler signature and the build host's package history. [AutoDock Vina source](https://github.com/ccsb-scripps/AutoDock-Vina/tree/8eb40404f4f45608acb3b01427587ac049f27c1f) · [glibc 2.39-0ubuntu8.9](https://launchpad.net/ubuntu/+source/glibc/2.39-0ubuntu8.9) · [GCC 13.3.0-6ubuntu2~24.04.1](https://launchpad.net/ubuntu/+source/gcc-13/13.3.0-6ubuntu2~24.04.1) · [Boost 1.83.0-2.1ubuntu3.3](https://launchpad.net/ubuntu/+source/boost1.83/1.83.0-2.1ubuntu3.3)

The separate GOLD integration includes its own usage instructions and input requirements. [GOLD integration](https://github.com/amgoncalvesusp/VinaLab/tree/v1.2.0/coordipose/gold)
