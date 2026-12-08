# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path
import sys
import sysconfig

from PyInstaller.utils.hooks import collect_data_files, copy_metadata

repo = Path(SPECPATH).resolve().parents[1]
python_version = f"{sys.version_info.major}.{sys.version_info.minor}"
python_licenses = (
    Path(sys.base_prefix) / "LICENSE.txt",
    Path(sys.base_prefix) / "LICENSE_PYTHON.txt",
    Path(sysconfig.get_path("stdlib")) / "LICENSE.txt",
    Path(f"/usr/share/doc/libpython{python_version}-stdlib/copyright"),
)
datas = (
    collect_data_files("pdb2pqr")
    + collect_data_files("propka", include_py_files=True)
    + copy_metadata("pdb2pqr", recursive=True)
    + [(str(repo / "packaging" / "licenses" / "protonation.md"), ".")]
)
python_license = next((path for path in python_licenses if path.is_file()), None)
if python_license:
    datas.append((str(python_license), "licenses/python"))

a = Analysis(
    [str(repo / "protonation_helper" / "__main__.py")],
    pathex=[str(repo)],
    datas=datas,
    # Keep PROPKA's LGPL library outside the PYZ so users can replace it.
    module_collection_mode={"propka": "py"},
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="vinagui-protonation",
    console=True,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, upx=False, name="protonation")
