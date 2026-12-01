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
        self.main_calls = 0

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
        return {"ok": True, "data_file_id": "urn:file:1", "project": project, "folder": part["category"],
                "message": "Saved."}

    def pick_file(self):
        return self.file

    def pick_folder(self):
        return None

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
        self.assertEqual(self.host.main_calls, 2)
        self.assertEqual(Library().get("ENCODER")["fusion_cloud"]["data_file_id"], "urn:file:1")
        state = self.svc.handle("state")
        self.assertEqual(state["parts"][0]["fusion_cloud"]["project"], "Parts Library")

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

    def test_settings(self):
        self.svc.handle("settings", {"cloud_project": "Shared Parts", "browser_mode": "manual", "bogus": 1})
        self.assertEqual(self.svc.state()["settings"], {"cloud_project": "Shared Parts", "browser_mode": "manual"})


if __name__ == "__main__":
    unittest.main()
