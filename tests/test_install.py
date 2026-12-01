import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import install


class InstallTests(unittest.TestCase):
    def run_install(self, home, *args):
        with redirect_stdout(io.StringIO()) as out:
            install.main(list(args), home=home)
        return out.getvalue()

    def test_install_is_idempotent_keeps_old_copies_and_uninstalls(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            addins = install.fusion_addins_dir(home)
            old = addins / "KiCadFusionSync"
            old.mkdir(parents=True)
            (old / "KiCadFusionSync.py").write_text("# old")
            (addins / "FusionMechSync").mkdir()
            out = self.run_install(home, "--skills")
            self.assertIn("FusionMechSync", out)
            for name in ("KiCadFusionSync", "FusionPartsLibrary"):
                self.assertEqual(Path(os.path.realpath(addins / name)), install.REPO / "addins" / name)
            self.assertTrue((home / ".local/bin/fusion-parts").is_symlink())
            self.assertTrue((home / ".claude/skills/fusion-parts-library").is_symlink())
            backups = list((home / ".fusion-toolkit/previous-installs").iterdir())
            self.assertEqual(len(backups), 1)
            self.assertEqual((backups[0] / "KiCadFusionSync.py").read_text(), "# old")
            self.assertEqual([p.name for p in addins.iterdir() if "previous" in p.name], [])
            self.assertIn("already linked", self.run_install(home))
            self.run_install(home, "--uninstall")
            self.assertFalse((addins / "FusionPartsLibrary").exists())
            self.assertFalse((home / ".claude/skills/fusion-parts-library").exists())
            self.assertTrue(backups[0].exists())

    def test_only_one_tool(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            self.run_install(home, "--only", "parts")
            addins = install.fusion_addins_dir(home)
            self.assertTrue((addins / "FusionPartsLibrary").exists())
            self.assertFalse((addins / "KiCadFusionSync").exists())

    def test_dev_helper_is_opt_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            self.run_install(home)
            self.assertFalse((install.fusion_addins_dir(home) / "FusionToolkitDev").exists())
            self.assertIn("fusion-dev reload", self.run_install(home, "--dev"))
            self.assertTrue((install.fusion_addins_dir(home) / "FusionToolkitDev").is_symlink())
            self.assertTrue((home / ".local/bin/fusion-dev").is_symlink())
            self.run_install(home, "--uninstall")
            self.assertFalse((home / ".local/bin/fusion-dev").exists())

    def test_linked_paths_exist(self):
        for source, _ in install.plan(Path("/h"), sorted(install.TOOLS), True, True, True):
            self.assertTrue(source.exists(), source)


if __name__ == "__main__":
    unittest.main()
