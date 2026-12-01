import csv
import io
import json
import os
import time
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from fusion_parts import catalog, cli, downloads, sources
from fusion_parts.catalog import Library
from tests.parts.helpers import STEP, TempHome


class LibraryTests(TempHome):
    def test_add_step_file(self):
        part = Library().add_file(self.write("USB C Receptacle.step", STEP), category="Connectors",
                                  meta={"mpn": "TYPE-C-31", "manufacturer": "HRO"})
        self.assertEqual(part["category"], "connectors")
        self.assertEqual(part["name"], "USB C Receptacle")
        self.assertEqual(part["size_mm"], [20.0, 10.0, 5.0])
        folder = self.library_root / "connectors" / "USB C Receptacle"
        self.assertTrue((folder / "USB_C_Receptacle.step").is_file())
        stored = json.loads((folder / "part.json").read_text())
        self.assertEqual(stored["mpn"], "TYPE-C-31")
        rows = list(csv.DictReader(io.StringIO((self.library_root / "index.csv").read_text())))
        self.assertEqual(rows[0]["folder"], "connectors/USB C Receptacle")
        self.assertEqual(rows[0]["size_mm"], "20 x 10 x 5")

    def test_stl_parts_get_a_preview_without_fusion(self):
        from tests.parts.helpers import binary_stl
        part = Library().add_file(self.write("Bracket.stl", binary_stl([((0, 0, 0), (10, 0, 0), (0, 10, 0))])))
        self.assertTrue(Library().get(part["id"])["preview_path"].endswith("preview.png"))
        step = Library().add_file(self.write("Block.step", STEP))
        self.assertIsNone(Library().get(step["id"])["preview_path"], "STEP previews are made by Fusion")

    def test_remeasure_fixes_stored_sizes(self):
        lib = Library()
        part = lib.add_file(self.write("Block.step", STEP))
        folder = Path(part["folder"])
        stored = json.loads((folder / "part.json").read_text())
        stored["size_mm"] = [1.77, 10.3, 0.0]  # measured by an older version
        (folder / "part.json").write_text(json.dumps(stored))
        self.assertEqual(lib.remeasure(), [part["id"]])
        self.assertEqual(lib.get(part["id"])["size_mm"], [20.0, 10.0, 5.0])
        self.assertEqual(lib.remeasure(), [])

    def test_zip_picks_step_and_keeps_extras_and_nested_zip(self):
        inner = io.BytesIO()
        with zipfile.ZipFile(inner, "w") as z:
            z.writestr("deep/model.stp", STEP + "\n" * 50)
        archive = self.tmp / "grabcad.zip"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("Part/model.stl", "solid x\nendsolid")
            z.writestr("Part/datasheet.pdf", b"%PDF")
            z.writestr("__MACOSX/._model.step", "junk")
            z.writestr("Part/inner.zip", inner.getvalue())
        part = Library().add_file(archive, name="Bracket")
        self.assertEqual(Path(part["model_path"]).suffix, ".stp")
        self.assertIn("datasheet.pdf", part["files"])
        self.assertIn("model.stl", part["files"])

    def test_zip_traversal_rejected(self):
        archive = self.tmp / "evil.zip"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("../../escape.step", STEP)
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            Library().add_file(archive)
        self.assertFalse((self.tmp / "escape.step").exists())

    def test_no_model_in_zip(self):
        archive = self.tmp / "docs.zip"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("readme.txt", "hi")
        with self.assertRaisesRegex(ValueError, "No 3D model"):
            Library().add_file(archive)

    def test_duplicates_detected_and_ids_unique(self):
        lib = Library()
        first = lib.add_file(self.write("a/Bolt.step", STEP), part_id="M3")
        again = lib.add_file(self.write("b/Bolt copy.step", STEP))
        self.assertTrue(again["duplicate"])
        self.assertEqual(again["id"], "M3")
        other = lib.add_file(self.write("c/Bolt.step", STEP + " "), part_id="M3")
        self.assertNotEqual(other["id"], first["id"])
        self.assertTrue(other["folder"].endswith("Bolt (2)"))
        self.assertEqual(len(lib.parts()), 2)

    def test_search_update_and_remove(self):
        lib = Library()
        lib.add_file(self.write("Switch.step", STEP), category="switches", meta={"mpn": "SKRPACE010", "manufacturer": "ALPS"})
        lib.add_file(self.write("Nut.step", STEP + " "), category="fasteners")
        self.assertEqual([p["name"] for p in lib.parts("alps skrp")], ["Switch"])
        self.assertEqual([p["name"] for p in lib.parts(category="fasteners")], ["Nut"])
        moved = lib.update("SWITCH", name="Tact switch", category="Buttons")
        self.assertTrue(Path(moved["model_path"]).is_file())
        self.assertTrue(moved["folder"].endswith(os.path.join("buttons", "Tact switch")))
        self.assertFalse((self.library_root / "switches").exists(), "empty category folder is pruned")
        result = lib.remove("SWITCH")
        self.assertTrue(Path(result["moved_to"]).is_dir())
        self.assertEqual([p["name"] for p in lib.parts()], ["Nut"])
        with self.assertRaises(KeyError):
            lib.get("SWITCH")

    def test_add_from_source_uses_fetch_metadata(self):
        step = self.write("C2040.step", STEP)
        fetched = sources.Fetched(step, "lcsc", "https://lcsc/C2040", {"lcsc": "C2040", "name": "RP2040", "mpn": "RP2040"})
        with patch.object(sources, "fetch", return_value=fetched):
            part = Library().add("C2040", category="semiconductors")
        self.assertEqual((part["id"], part["name"], part["lcsc"]), ("C2040", "RP2040", "C2040"))
        self.assertEqual(part["source"], "https://lcsc/C2040")


class DownloadWatcherTests(TempHome):
    def test_waits_for_partial_download_to_finish(self):
        folder = self.tmp / "dl"
        folder.mkdir()
        (folder / "old.step").write_text(STEP)
        before = downloads.snapshot([folder])
        steps = []

        def sleep(_):
            steps.append(1)
            if len(steps) == 1:
                (folder / "new.zip.crdownload").write_text("x")
            elif len(steps) == 2:
                (folder / "new.zip.crdownload").rename(folder / "new.zip")
        clock = iter(range(1000)).__next__
        got = downloads.wait_for_download(before, 50, sleep=sleep, clock=lambda: clock())
        self.assertEqual(got.name, "new.zip")

    def test_timeout_message(self):
        with self.assertRaisesRegex(TimeoutError, "No CAD download"):
            downloads.wait_for_download({}, 2, sleep=lambda _: None, clock=iter(range(10)).__next__)

    def test_latest(self):
        folder = self.tmp / "dl2"
        folder.mkdir()
        a = folder / "a.step"; a.write_text("x")
        b = folder / "b.zip"; b.write_text("x")
        (folder / "c.pdf").write_text("x")
        os.utime(a, (time.time() - 100, time.time() - 100))
        self.assertEqual(downloads.latest_download(folder), b)


class CliTests(TempHome):
    def run_cli(self, *args):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli.main(["--json", *args])
        return code, json.loads(buf.getvalue())

    def test_add_list_edit_show(self):
        step = self.write("Spacer.step", STEP)
        code, out = self.run_cli("add", str(step), "--category", "mechanical", "--tag", "m3")
        self.assertEqual(code, 0)
        self.assertEqual(out["part"]["tags"], ["m3"])
        code, out = self.run_cli("list", "spacer")
        self.assertEqual([p["id"] for p in out["parts"]], ["SPACER"])
        code, out = self.run_cli("edit", "SPACER", "--mpn", "M3x10", "--tags", "m3, standoff")
        self.assertEqual(out["part"]["tags"], ["m3", "standoff"])
        code, out = self.run_cli("show", "SPACER")
        self.assertEqual(out["part"]["mpn"], "M3x10")

    def test_missing_part_and_bridge_down(self):
        code, out = self.run_cli("insert", "NOPE")
        self.assertEqual(code, 1)
        self.assertIn("No part", out["error"])
        self.run_cli("add", str(self.write("X.step", STEP)))
        with patch("fusion_parts.bridge.PORT", 1):
            code, out = self.run_cli("insert", "X")
        self.assertEqual(code, 1)
        self.assertIn("Fusion isn't reachable", out["error"])

    def test_part_actions_tell_fusion_which_library(self):
        # The add-in has its own library setting; --library / FUSION_PARTS_LIBRARY must reach it.
        other = self.tmp / "other-library"
        self.run_cli("--library", str(other), "add", str(self.write("Y.step", STEP)))
        with patch("fusion_parts.bridge.call", return_value={"ok": True}) as call:
            code, _ = self.run_cli("--library", str(other), "insert", "Y")
            self.run_cli("--library", str(other), "add", str(self.write("Z.step", STEP)), "--insert")
        self.assertEqual(code, 0)
        self.assertEqual(call.call_args_list[0].args, ("insert", {"id": "Y", "library": str(other.resolve())}))
        self.assertEqual(call.call_args_list[1].args[1]["library"], str(other.resolve()))

    def test_settings(self):
        code, out = self.run_cli("settings", "--cloud-project", "My Parts", "--browser-mode", "manual")
        self.assertEqual(out["settings"]["cloud_project"], "My Parts")
        code, out = self.run_cli("settings")
        self.assertEqual(out["settings"]["browser_mode"], "manual")


class BomCliTests(TempHome):
    def test_bom_csv_from_the_add_in(self):
        rows = [{"component": "P70", "quantity": 2, "from_library": True, "name": "P70-2200045", "mpn": "P70-2200045",
                 "supplier": "TraceParts", "supplier_url": "https://tp/x"},
                {"component": "91290A115", "quantity": 4, "from_library": False}]
        out_file = self.tmp / "bom.csv"
        with patch.object(cli.bridge, "call", return_value={"ok": True, "design": "Robot", "rows": rows}):
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(cli.main(["bom", "--out", str(out_file)]), 0)
            table = io.StringIO()
            with redirect_stdout(table):
                cli.main(["bom"])
        lines = list(csv.DictReader(io.StringIO(out_file.read_text())))
        self.assertEqual([(l["Quantity"], l["Source link"]) for l in lines], [("2", "https://tp/x"), ("4", "")])
        self.assertIn("unknown source", table.getvalue())
        self.assertIn("2 x P70-2200045", table.getvalue())


class ProjectCliTests(TempHome):
    def run_cli(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main(["--json", *argv])
        return code, out.getvalue()

    def test_project_option_uses_the_linked_library(self):
        from fusion_parts import config
        robot = self.tmp / "robot-parts"
        Library(robot).init("Robot Arm")
        config.link_project("urn:p1", "Robot Arm", robot)
        code, out = self.run_cli("--project", "robot arm", "add", str(self.write("Servo.step", STEP)))
        self.assertEqual(code, 0, out)
        self.assertEqual([p["name"] for p in Library(robot).parts()], ["Servo"])
        self.assertEqual(Library().parts(), [], "the shared library is untouched")
        code, out = self.run_cli("projects")
        projects = json.loads(out)["projects"]
        self.assertEqual([(p["name"], p["library_name"]) for p in projects], [("Robot Arm", "Robot Arm")])

    def test_unknown_project_is_an_error(self):
        from contextlib import redirect_stderr
        err = io.StringIO()
        with redirect_stderr(err):
            code, _ = self.run_cli("--project", "Nope", "list")
        self.assertEqual(code, 2)
        self.assertIn("No library is linked to the Fusion project 'Nope'", err.getvalue())


if __name__ == "__main__":
    unittest.main()
