import threading
import time
import unittest
from unittest.mock import patch

from fusion_parts import service
from fusion_parts.catalog import Library
from tests.parts.helpers import STEP, TempHome


class FakeHost:
    def __init__(self):
        self.published, self.inserted, self.revealed = [], [], []
        self.file = None
        self.folder = None
        self.project = None
        self.main_calls = 0

    def active_project(self):
        return self.project

    preview_error = None
    bom_rows = ()
    save_path = None

    def design_bom(self):
        return {"ok": True, "design": "Robot Arm v3*", "rows": [dict(r) for r in self.bom_rows]}

    def pick_save_file(self, name):
        self.save_name = name
        return self.save_path

    def make_preview(self, part):
        if self.preview_error:
            raise self.preview_error
        from pathlib import Path
        (Path(part["folder"]) / "preview.png").write_bytes(b"png")
        return {"ok": True}

    def run_on_main(self, fn):
        self.main_calls += 1
        return fn()

    def publish(self, state):
        self.published.append(state)

    def insert(self, part):
        self.inserted.append(part["id"])
        return {"ok": True, "message": f"Inserted {part['name']}."}

    def open_part(self, part):
        return {"ok": True, "opened": part["id"]}

    def save_to_cloud(self, part, project):
        self.cloud_requests = getattr(self, "cloud_requests", []) + [project]
        # Like Fusion: "" means the active design's project, and the result names the real project.
        return {"ok": True, "data_file_id": "urn:file:1", "project": project or "Robot Arm",
                "folder": part["category"], "message": "Saved."}

    def pick_files(self):
        if isinstance(self.file, list):
            return self.file
        return [self.file] if self.file else []

    def pick_folder(self):
        return self.folder

    def reveal(self, path):
        self.revealed.append(path)


def wait(svc, timeout=5):
    end = time.time() + timeout
    while svc.job and svc.job.get("state") == "running" and time.time() < end:
        time.sleep(0.01)
    return svc.job


class ServiceTests(TempHome):
    def setUp(self):
        super().setUp()
        self.host = FakeHost()
        self.svc = service.Service(self.host)

    def test_add_inserts_and_saves_to_cloud_in_background(self):
        path = self.write("Encoder.step", STEP)
        res = self.svc.handle("add", {"source": str(path), "category": "switches", "insert": True, "cloud": True})
        self.assertTrue(res["queued"])
        job = wait(self.svc)
        self.assertEqual(job["state"], "done", job)
        self.assertIn("Added Encoder", job["message"])
        self.assertEqual(self.host.inserted, ["ENCODER"])
        self.assertEqual(self.host.main_calls, 3)  # cloud save, preview, insert
        self.assertEqual(Library().get("ENCODER")["fusion_cloud"]["data_file_id"], "urn:file:1")
        state = self.svc.handle("state")
        self.assertEqual(self.host.cloud_requests, [""], "by default parts go to the current design's project")
        self.assertEqual(state["parts"][0]["fusion_cloud"]["project"], "Robot Arm")

    def test_failures_are_reported_in_the_job(self):
        self.svc.handle("add", {"source": str(self.tmp / "missing.step")})
        job = wait(self.svc)
        self.assertEqual(job["state"], "failed")
        self.assertIn("not found", job["message"])

    def test_one_download_at_a_time(self):
        gate = threading.Event()
        with patch.object(service.Library, "add", side_effect=lambda *a, **k: gate.wait(2) and {}):
            self.svc.handle("add", {"source": "C1"})
            with self.assertRaisesRegex(ValueError, "Wait"):
                self.svc.handle("add", {"source": "C2"})
            gate.set()
        wait(self.svc)

    def test_add_file_cancel_and_pick(self):
        self.assertEqual(self.svc.handle("add_file")["message"], "Cancelled.")
        self.host.file = str(self.write("Picked.step", STEP))
        self.svc.handle("add_file", {"insert": False})
        self.assertEqual(wait(self.svc)["state"], "done")
        self.assertEqual(self.host.inserted, [])

    def test_choose_several_local_files_adds_one_part_each(self):
        knob = self.write("Knob.step", STEP.replace("Test Block", "Knob"))
        flange = self.write("flange/Flange, Coupling 10mm.f3d", b"PK\x03\x04 fusion archive")
        self.host.file = [str(knob), str(flange), str(self.tmp / "gone.step"), str(knob)]
        self.svc.handle("add_file", {"category": "mechanical", "insert": True, "name": "ignored for several"})
        job = wait(self.svc)
        self.assertEqual(job["state"], "done", job)
        self.assertIn("Added 2 parts: Knob, Flange, Coupling 10mm.", job["message"])
        self.assertIn("Already in the library: Knob.", job["message"])
        self.assertIn("Could not add: gone.step", job["message"])
        self.assertEqual(self.host.inserted, ["KNOB", "FLANGE_COUPLING_10MM", "KNOB"])
        parts = {p["id"]: p for p in Library().parts()}
        self.assertEqual(set(parts), {"KNOB", "FLANGE_COUPLING_10MM"})
        self.assertTrue(parts["FLANGE_COUPLING_10MM"]["model_path"].endswith(".f3d"))
        self.assertEqual({p["category"] for p in parts.values()}, {"mechanical"})
        self.assertEqual(self.svc.handle("state")["parts"][0]["source"], str(flange.resolve()))

    def test_part_actions(self):
        Library().add_file(self.write("Knob.step", STEP))
        self.assertEqual(self.svc.handle("open", {"id": "KNOB"})["opened"], "KNOB")
        self.svc.handle("insert", {"id": "KNOB"})
        self.svc.handle("reveal", {"id": "KNOB"})
        self.assertTrue(self.host.revealed[0].endswith("Knob.step"))
        self.svc.handle("edit", {"id": "KNOB", "category": "mechanical"})
        self.assertEqual(Library().get("KNOB")["category"], "mechanical")
        self.svc.handle("remove", {"id": "KNOB"})
        self.assertEqual(self.svc.handle("list")["parts"], [])
        with self.assertRaises(ValueError):
            self.svc.handle("insert", {})
        with self.assertRaises(ValueError):
            self.svc.handle("delete_everything")

    def test_part_actions_use_the_library_the_caller_names(self):
        other = self.tmp / "other-library"
        Library(other).add_file(self.write("Cap.step", STEP))
        with self.assertRaises(KeyError):
            self.svc.handle("insert", {"id": "CAP"})
        self.svc.handle("insert", {"id": "CAP", "library": str(other)})
        self.assertEqual(self.host.inserted, ["CAP"])
        with self.assertRaisesRegex(ValueError, "not a parts library"):
            self.svc.handle("insert", {"id": "CAP", "library": str(self.tmp / "missing")})

    def test_cloud_project_can_be_set_back_to_the_current_project(self):
        self.svc.handle("settings", {"cloud_project": "Shared Parts"})
        self.svc.handle("settings", {"cloud_project": ""})
        self.assertEqual(self.svc.state()["settings"]["cloud_project"], "")

    def test_settings(self):
        self.svc.handle("settings", {"cloud_project": "Shared Parts", "browser_mode": "manual", "bogus": 1})
        self.assertEqual(self.svc.state()["settings"], {"cloud_project": "Shared Parts", "browser_mode": "manual"})


class BomTests(TempHome):
    def setUp(self):
        super().setUp()
        self.host = FakeHost()
        self.svc = service.Service(self.host)
        # Inserted before provenance was stamped: the component only knows its id and MPN.
        Library().add_file(self.write("Pogo.step", STEP), category="connectors", part_id="P70-2200045",
                           meta={"name": "P70-2200045", "mpn": "P70-2200045", "manufacturer": "HARWIN",
                                 "supplier": "TraceParts", "supplier_url": "https://www.traceparts.com/en/product/pogo"},
                           source="https://www.traceparts.com/en/product/pogo?PartNumber=P70-2200045")
        self.host.bom_rows = [
            {"component": "P70-2200045", "part_number": "P70-2200045", "quantity": 3, "from_library": True,
             "id": "P70-2200045", "mpn": "P70-2200045"},
            {"component": "91290A115", "part_number": "91290A115", "description": "", "quantity": 4, "from_library": False},
            {"component": "1", "part_number": "1", "description": "PART--DESC", "quantity": 1, "from_library": False},
            # The same part inserted again later is a new Fusion component: still the same BOM line.
            {"component": "P70-2200045 (1)", "part_number": "P70-2200045", "quantity": 2, "from_library": True,
             "id": "P70-2200045"},
            # A file of your own: no MPN, so the id is the Fusion part number; no supplier.
            {"component": "Bracket", "part_number": "BRACKET", "quantity": 1, "from_library": True, "id": "BRACKET",
             "name": "Bracket", "source": "/Users/me/Downloads/bracket.step"},
        ]

    def test_bom_is_saved_as_csv_with_sources(self):
        import csv as csv_module
        self.host.save_path = str(self.tmp / "bom.csv")
        res = self.svc.handle("bom")
        self.assertEqual(self.host.save_name, "Robot Arm v3 BOM.csv")
        self.assertIn("4 lines (2 from the Parts Library, 1 from McMaster-Carr, 1 of unknown source)", res["message"])
        rows = list(csv_module.DictReader(open(self.host.save_path, encoding="utf-8")))
        bracket, pogo, screw, other = rows
        self.assertEqual((pogo["Quantity"], pogo["Name"], pogo["Supplier"], pogo["Manufacturer"]),
                         ("5", "P70-2200045", "TraceParts", "HARWIN"))
        self.assertEqual((bracket["Supplier"], bracket["Part number (MPN)"], bracket["Library part id"]),
                         ("Local file", "", "BRACKET"))
        self.assertEqual(other["Name"], "1", "the component's name, not its placeholder description")
        self.assertEqual(pogo["Source link"], "https://www.traceparts.com/en/product/pogo", "filled in from the library")
        self.assertEqual(pogo["Original source"], "https://www.traceparts.com/en/product/pogo?PartNumber=P70-2200045")
        self.assertEqual((screw["Quantity"], screw["Supplier"], screw["Part number (MPN)"], screw["Source link"]),
                         ("4", "McMaster-Carr", "91290A115", "https://www.mcmaster.com/91290A115/"))
        self.assertEqual((other["Fusion component"], other["Supplier"]), ("1", service.UNKNOWN_SOURCE))

    def test_bom_rows_for_the_command_line_and_cancel(self):
        res = self.svc.handle("bom", {"format": "rows"})
        self.assertEqual(res["design"], "Robot Arm v3")
        self.assertEqual(res["rows"][0]["supplier"], "TraceParts")
        self.assertEqual(self.svc.handle("bom")["message"], "Cancelled.")
        self.host.bom_rows = ()
        self.assertEqual(self.svc.handle("bom")["message"], "This design has no components yet.")


class PreviewTests(TempHome):
    def setUp(self):
        super().setUp()
        self.host = FakeHost()
        self.svc = service.Service(self.host)

    def test_adding_a_part_makes_its_preview(self):
        self.svc.handle("add", {"source": str(self.write("Knob.step", STEP)), "insert": False})
        self.assertEqual(wait(self.svc)["state"], "done")
        part = self.svc.handle("state")["parts"][0]
        self.assertTrue(part["preview_path"].endswith("preview.png"))

    def test_a_failed_preview_does_not_fail_the_add(self):
        self.host.preview_error = RuntimeError("Fusion could not import the model.")
        self.svc.handle("add", {"source": str(self.write("Knob.step", STEP)), "insert": False})
        self.assertEqual(wait(self.svc)["state"], "done")
        self.assertIsNone(self.svc.handle("state")["parts"][0]["preview_path"])

    def test_make_missing_previews_covers_project_and_shared_libraries(self):
        Library().add_file(self.write("Shared.step", STEP.replace("Test Block", "Shared")))
        project = self.tmp / "robot"
        Library(project).add_file(self.write("Own.step", STEP.replace("Test Block", "Own")))
        from fusion_parts import config
        config.link_project("urn:p", "Robot", project)
        self.host.project = {"id": "urn:p", "name": "Robot"}
        self.svc.refresh_project()
        self.svc.handle("make_previews")
        self.assertEqual(wait(self.svc)["message"], "Made 2 previews.")
        self.assertTrue(all(p["preview_path"] for p in self.svc.handle("state")["parts"]))
        self.svc.handle("make_previews")
        self.assertEqual(wait(self.svc)["message"], "Every part already has a preview.")


class ProjectLibraryTests(TempHome):
    def setUp(self):
        super().setUp()
        self.host = FakeHost()
        self.svc = service.Service(self.host)
        Library().add_file(self.write("Shared Nut.step", STEP))  # one part in the shared library
        self.host.project = {"id": "urn:project:robot", "name": "Robot Arm"}

    def add(self, name, content=STEP):
        self.svc.handle("add", {"source": str(self.write(name, content)), "insert": False})
        return wait(self.svc)

    def test_project_without_library_asks_for_setup_and_shows_shared_parts(self):
        state = self.svc.handle("state")
        self.assertTrue(state["project_setup"])
        self.assertEqual(state["project"]["name"], "Robot Arm")
        self.assertEqual(state["library"], str(self.library_root.resolve()))
        self.assertEqual([p["name"] for p in state["parts"]], ["Shared Nut"])

    def test_new_project_library_takes_new_parts_and_lists_shared_after(self):
        self.host.folder = str(self.tmp / "projects")
        res = self.svc.handle("project_library", {"mode": "new"})
        project_lib = self.tmp / "projects" / "Robot Arm Parts"
        self.assertEqual(res["library"], str(project_lib.resolve()))
        self.assertEqual(Library(project_lib).name, "Robot Arm")
        self.add("Servo.step", STEP.replace("Test Block", "Servo"))
        state = self.svc.handle("state")
        self.assertFalse(state["project_setup"])
        self.assertEqual(state["library_name"], "Robot Arm")
        self.assertEqual([(p["name"], p["shared"]) for p in state["parts"]], [("Servo", False), ("Shared Nut", True)])
        self.assertEqual(state["parts"][1]["library"], str(self.library_root.resolve()))
        self.assertEqual([p["name"] for p in Library(project_lib).parts()], ["Servo"])

    def test_identical_models_are_listed_once(self):
        self.host.folder = str(self.tmp / "existing")
        self.svc.handle("project_library", {"mode": "choose"})
        nut = Library().get("SHARED_NUT")
        self.svc.handle("copy_to_project", {"id": nut["id"], "library": str(self.library_root)})
        names = [(p["name"], p["shared"]) for p in self.svc.handle("state")["parts"]]
        self.assertEqual(names, [("Shared Nut", False)])

    def test_copy_to_project_copies_files_once(self):
        self.host.folder = str(self.tmp / "existing")
        self.svc.handle("project_library", {"mode": "choose"})
        res = self.svc.handle("copy_to_project", {"id": "SHARED_NUT", "library": str(self.library_root)})
        self.assertIn("copied to", res["message"])
        copied = Library(self.tmp / "existing").get("SHARED_NUT")
        self.assertTrue(copied["model_path"].endswith("Shared_Nut.step"))
        again = self.svc.handle("copy_to_project", {"id": "SHARED_NUT", "library": str(self.library_root)})
        self.assertIn("already in", again["message"])
        self.assertEqual(len(Library(self.tmp / "existing").parts()), 1)
        self.assertEqual(len(Library().parts()), 1, "the shared part stays where it was")

    def test_use_shared_library_and_part_actions_follow_the_part(self):
        self.svc.handle("project_library", {"mode": "shared"})
        state = self.svc.handle("state")
        self.assertFalse(state["project_setup"])
        self.assertEqual(state["library"], str(self.library_root.resolve()))
        self.assertEqual([p["shared"] for p in state["parts"]], [False])
        # A part in another library is inserted from that library.
        other = self.tmp / "other"
        Library(other).add_file(self.write("Bracket.step", STEP.replace("Test Block", "Bracket")))
        self.svc.handle("insert", {"id": "BRACKET", "library": str(other)})
        self.assertEqual(self.host.inserted, ["BRACKET"])

    def test_reveal_library_shows_the_named_or_current_library(self):
        self.svc.handle("reveal_library", {"library": str(self.tmp / "not-yet")})
        self.assertTrue((self.tmp / "not-yet").is_dir(), "a library that does not exist yet is created")
        self.svc.handle("reveal_library")
        self.assertEqual(self.host.revealed, [str((self.tmp / "not-yet").resolve()), str(self.library_root.resolve())])

    def test_cancelled_folder_choice_changes_nothing_and_unsaved_designs_use_shared(self):
        self.assertEqual(self.svc.handle("project_library", {"mode": "choose"})["message"], "Cancelled.")
        self.assertTrue(self.svc.handle("state")["project_setup"])
        self.host.project = None
        state = self.svc.handle("state")
        self.assertFalse(state["project_setup"])
        with self.assertRaisesRegex(ValueError, "Save the design to a Fusion project"):
            self.svc.handle("project_library", {"mode": "shared"})
        with self.assertRaisesRegex(ValueError, "own library"):
            self.svc.handle("copy_to_project", {"id": "SHARED_NUT"})

    def test_switching_projects_switches_libraries(self):
        self.host.folder = str(self.tmp / "robot")
        self.svc.handle("project_library", {"mode": "choose"})
        self.host.project = {"id": "urn:project:drone", "name": "Drone"}
        self.host.folder = str(self.tmp / "drone")
        self.svc.handle("project_library", {"mode": "choose"})
        self.add("Prop.step", STEP.replace("Test Block", "Prop"))
        self.host.project = {"id": "urn:project:robot", "name": "Robot Arm"}
        self.assertEqual(self.svc.handle("state")["library"], str((self.tmp / "robot").resolve()))
        self.assertEqual(Library(self.tmp / "robot").parts(), [])
        self.assertEqual([p["name"] for p in Library(self.tmp / "drone").parts()], ["Prop"])


if __name__ == "__main__":
    unittest.main()
