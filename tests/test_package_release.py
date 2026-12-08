# -*- coding: utf-8 -*-
"""Unit tests for release artifact packaging helpers."""

import hashlib
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from scripts.package_release import main, package_unix, package_windows, prepare_linux_deb_tree


class PackageReleaseTests(unittest.TestCase):
    """Cover installer layout without requiring platform-specific build tools."""

    def test_windows_manifest_can_be_verified_on_linux(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "VinaLab.exe").touch()
            args = ["package_release.py", "--dist-dir", tmpdir, "--output-dir", tmpdir]
            with patch("platform.system", return_value="Windows"), patch("sys.argv", args):
                self.assertEqual(main(), 0)

            artifacts = sorted(root.glob("*.zip"))
            self.assertEqual(len(artifacts), 2)
            manifest = root / "SHA256SUMS-windows.txt"
            expected = [
                f"{hashlib.sha256(p.read_bytes()).hexdigest().upper()}  {p.name}\n".encode("ascii")
                for p in artifacts
            ]
            self.assertCountEqual(manifest.read_bytes().splitlines(keepends=True), expected)
            if verifier := shutil.which("sha256sum"):
                subprocess.run([verifier, "-c", manifest.name], cwd=root, check=True)

    def test_windows_pyinstaller_spec_has_no_gnina_bundle(self) -> None:
        """Windows PyInstaller builds should not include GNINA or libtorch DLLs."""
        spec_text = Path("VinaGUI.spec").read_text(encoding="utf-8")

        self.assertNotIn('("tools/gnina", "tools/gnina")', spec_text)
        self.assertNotIn("collect_windows_gnina_torch_dlls", spec_text)
        self.assertNotIn("torch_cuda.dll", spec_text)
        self.assertNotIn("torch_cpu.dll", spec_text)
        self.assertNotIn("c10.dll", spec_text)
        self.assertNotIn('("pontuacao", "pontuacao")', spec_text)

    def test_prepare_linux_deb_tree_installs_launcher_desktop_and_icon(self) -> None:
        """The Ubuntu installer tree should expose a runnable system command."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            executable = tmp_path / "VinaLab"
            executable.write_bytes(b"fake executable")
            package_root = tmp_path / "pkg"

            prepare_linux_deb_tree("0.0.7", executable, package_root)

            installed_app = package_root / "opt" / "vinalab" / "VinaLab"
            launcher = package_root / "usr" / "bin" / "vinalab"
            desktop_entry = (
                package_root / "usr" / "share" / "applications" / "vinalab.desktop"
            )
            icon = (
                package_root
                / "usr"
                / "share"
                / "icons"
                / "hicolor"
                / "256x256"
                / "apps"
                / "vinalab.png"
            )
            control = package_root / "DEBIAN" / "control"

            self.assertEqual((package_root / "usr/share/doc/vinalab/copyright").read_bytes(), Path("LICENSE").read_bytes())
            self.assertTrue(installed_app.exists())
            self.assertTrue(launcher.exists())
            self.assertTrue(desktop_entry.exists())
            self.assertTrue(icon.exists())
            self.assertEqual(installed_app.read_bytes(), b"fake executable")
            launcher_text = launcher.read_text(encoding="ascii")
            self.assertIn('APP_ROOT="/opt/vinalab"', launcher_text)
            self.assertIn('exec "$APP_ROOT/VinaLab"', launcher_text)
            self.assertIn("QTWEBENGINE_DISABLE_SANDBOX", launcher_text)
            self.assertIn("LD_LIBRARY_PATH", launcher_text)
            self.assertNotIn("tools/gnina", launcher_text)

            control_text = control.read_text(encoding="utf-8")
            self.assertTrue(control_text.startswith("Package: vinalab\n"))
            self.assertIn("Package: vinalab", control_text)
            self.assertIn("Version: 0.0.7", control_text)
            self.assertIn("Architecture: amd64", control_text)
            self.assertIn("autodock-vina", control_text)
            self.assertIn("openbabel", control_text)
            self.assertIn("libxkbcommon-x11-0", control_text)
            self.assertIn("Depends: autodock-vina,\n openbabel,\n libc6,", control_text)

    def test_prepare_linux_deb_tree_has_no_gnina_payload(self) -> None:
        """VinaLab Light should not ship GNINA in the Ubuntu installer."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            executable = tmp_path / "VinaLab"
            executable.write_bytes(b"fake executable")
            package_root = tmp_path / "pkg"

            prepare_linux_deb_tree("0.0.7", executable, package_root)

            installed_gnina = package_root / "opt" / "vinalab" / "tools" / "gnina"
            self.assertFalse(installed_gnina.exists())

    def test_linux_packages_keep_the_protonation_file_layout(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            executable = root / "VinaLab"
            executable.touch()
            helper = self._make_protonation_tree(root, "vinagui-protonation")
            archive = package_unix("1.1.2", root, root, "linux")
            with tarfile.open(archive) as bundle:
                self.assertEqual(bundle.extractfile("LICENSE").read(), Path("LICENSE").read_bytes())
                self.assertEqual(
                    bundle.getmember("tools/protonation/vinagui-protonation").mode,
                    0o755,
                )
                self.assertIn("tools/protonation/_internal/propka/__init__.py", bundle.getnames())

            package_root = root / "pkg"
            prepare_linux_deb_tree("1.1.2", executable, package_root)
            installed = package_root / "opt" / "vinalab" / "tools" / "protonation"
            self.assertEqual((installed / helper.name).read_bytes(), b"helper")
            self.assertEqual((installed / "LICENSE.txt").read_bytes(), b"licenses")
            self.assertTrue((installed / "_internal" / "propka" / "__init__.py").is_file())

    def test_windows_archives_keep_the_protonation_file_layout(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "VinaLab.exe").touch()
            self._make_protonation_tree(root, "vinagui-protonation.exe")
            for artifact in package_windows("1.1.2", root, root):
                with zipfile.ZipFile(artifact) as bundle:
                    self.assertEqual(bundle.read("LICENSE"), Path("LICENSE").read_bytes())
                    self.assertEqual(bundle.read("tools/protonation/vinagui-protonation.exe"), b"helper")
                    self.assertEqual(bundle.read("tools/protonation/LICENSE.txt"), b"licenses")
                    self.assertIn("tools/protonation/_internal/propka/__init__.py", bundle.namelist())

    @staticmethod
    def _make_protonation_tree(dist_dir: Path, filename: str) -> Path:
        directory = dist_dir / "tools" / "protonation"
        package = directory / "_internal" / "propka"
        package.mkdir(parents=True)
        (package / "__init__.py").touch()
        (directory / "LICENSE.txt").write_bytes(b"licenses")
        helper = directory / filename
        helper.write_bytes(b"helper")
        return helper


if __name__ == "__main__":
    unittest.main()
