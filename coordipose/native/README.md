# CoordiPose native engine

Experimental CPU scoring function for rigid receptors, built on the AutoDock Vina 1.2.7 search and Vinardo organic potential. Supply ordinary Vina docking arguments with `--scoring coordipose` (directional) or `--scoring coordipose-radial` (pairwise ablation). Both modes score the same ligand degrees of freedom. CoordiPose requires an explicit rigid PDBQT receptor to derive site geometry. Its analytic zinc term also applies in the radial ablation and remains active when fewer or more than three neighbors preclude directional inference.

## Model

- Retained receptor N/O atoms at 1.5â€“2.55 Ã… and S atoms at 1.5â€“2.75 Ã… define the occupied first shell. For exactly three neighbors, normalize their displacement vectors. Each pairwise cosine must lie between âˆ’0.85 and 0.15, and the length of their sum between 0.45 and 1.60. The vacancy axis points opposite that sum. All coordinates come from the prepared receptor, including retained waters.
- Zinc uses specialized interactions with acceptor-type N/O/S donors. Cobalt uses the same provisional parameters when three retained neighbors define a compatible tetrahedral vacancy. Other cobalt centers and other metals retain the Vinardo potential. Assignment of Zn(II) or Co(II) is the user's chemical hypothesis; PDBQT element fields cannot establish oxidation or spin. Active sites and their treatment are printed at the default verbosity.
- Each eligible metalâ€“donor pair replaces the corresponding Vinardo interaction in both the sampled affinity grid and explicit receptor evaluation. The radial component is a Gaussian well around 2.05 Ã… (O), 2.08 Ã… (N) or 2.32 Ã… (S) with width 0.42 Ã…, plus a short-range quadratic repulsion below that distance minus 0.16 Ã…. For a directional site, multiply the attractive well by `0.30 + 0.70 exp(3(cos(theta) âˆ’ 1))`. The explicit evaluator supplies its analytic Cartesian derivative to the Vina optimizer. Ligand donors contribute additively. There is no explicit shared-valence saturation term.
- Development variant d1 gives all eligible donors a well depth of 3.2 score units. Variant d2 uses 5.2 for a topology-detected terminal sulfonamidate N bound only to HD and a tetra-connected S with two terminal OA neighbors. Other donor parameters stay at d1 values. Variants are reported by `--version` and selected at build time with `COORDIPOSE_ANIONIC_DONORS`. These initial constants are empirical priors. CoordiPose scores are not experimentally calibrated binding free energies.
- The pilot organoboron type has radius 1.92 Ã… and covalent radius 0.84 Ã…, is neutral, and uses the generic Vinardo steric terms. The initial van der Waals radius follows [Mantina et al.](https://doi.org/10.1021/jp8111556). The native parser requires ligand B to have three neighbors: an aromatic carbon and two oxygens, each bonded to one explicitly represented polar hydrogen. The preparation layer checks formal chemistry before PDBQT export. Supported application domain is noncovalent neutral arylboronic acids. Metal-containing ligands, covalent adducts, boron clusters and flexible receptor docking are outside the tested protocol.

## Build and test

CMake 3.20+, Git, C++17 and Boost filesystem, program_options, thread and serialization are required. CMake archives only source and license from upstream commit `8eb40404f4f45608acb3b01427587ac049f27c1f`, then applies the checked-in patch to a build-local copy. Pass `-DVINA_SOURCE=/path/to/AutoDock-Vina` for an existing checkout containing the pinned commit. Otherwise CMake fetches it.

```sh
cmake -S coordipose/native -B build_coordipose -DCMAKE_BUILD_TYPE=Release
cmake --build build_coordipose --config Release --parallel
ctest --test-dir build_coordipose -C Release --output-on-failure
cmake --install build_coordipose --config Release --prefix tools/coordipose/linux
```

Linux x86-64 package links libc, libstdc++ and Boost statically for compatibility with the Light Ubuntu 22.04 baseline. For a developer build with shared system libc use `-DCOORDIPOSE_STATIC_LINUX=OFF`.

For Windows use an x64 Visual Studio developer shell. For a static vcpkg installation add `-DCMAKE_TOOLCHAIN_FILE=<vcpkg>/scripts/buildsystems/vcpkg.cmake -DVCPKG_TARGET_TRIPLET=x64-windows-static -DCMAKE_MSVC_RUNTIME_LIBRARY=MultiThreaded`. For conda-forge Boost >=1.83 add `-DCMAKE_PREFIX_PATH=<env>/Library -DCOORDIPOSE_STATIC_BOOST=OFF` and copy the linked Boost DLLs next to the installed executable. Install under `tools/coordipose/windows`. The shipped MSVC build requires the Microsoft Visual C++ x64 runtime.

Native regression tests compare analytic gradients to finite differences and check rotation/radial invariance. CLI tests exercise both grid and explicit-receptor scoring, directional and radial modes, unsupported-metal behavior, and malformed organoboron rejection. The platform packages include the upstream Apache 2.0 and Boost notices.
