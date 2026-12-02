import io
import tempfile
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from fusion_dev import cli, reloader

REPO = reloader.REPO


class FakeScript:
    def __init__(self, folder, running=False, modules=None, on_run=None):
        self.folder = str(folder)
        self.name = Path(str(folder)).name
        self.isAddIn = True
        self.isRunning = running
        self.isRunOnStartup = True
        self.calls = []
        self.on_run = on_run

    def stop(self):
        self.calls.append("stop")
        self.isRunning = False
        return True

    def run(self, wait):
        self.calls.append("run")
        if self.on_run:
            self.on_run()
        self.isRunning = self.on_run is None or getattr(self, "starts", True)
        return True


class Items:
    def __init__(self, items):
        self.items = items
        self.count = len(items)

    def __len__(self):
        return len(self.items)

    def item(self, i):
        return self.items[i]


def doc(name, modified):
    return types.SimpleNamespace(name=name, isModified=modified, isSaved=not modified)


def app(scripts, docs=()):
    return types.SimpleNamespace(scripts=Items(scripts), documents=Items(list(docs)), version="2.0.1")


def module(path):
    return types.SimpleNamespace(__file__=str(path))


class ReloaderTests(unittest.TestCase):
    def test_reload_stops_every_copy_drops_package_and_starts_one(self):
        repo_copy = FakeScript(REPO / "addins/FusionPartsLibrary", running=True)
        linked = FakeScript(REPO / "addins/FusionPartsLibrary", running=True)
        other = FakeScript(REPO / "addins/KiCadFusionSync", running=True)
        stranger = FakeScript("/elsewhere/FusionPartsLibrary", running=True)
        main_file = REPO / "addins/FusionPartsLibrary/FusionPartsLibrary.py"
        modules = {
            "fusion_parts": module(REPO / "fusion_parts/__init__.py"),
            "fusion_parts.service": module(REPO / "fusion_parts/service.py"),
            "kicad_fusion_sync.core": module(REPO / "kicad_fusion_sync/core.py"),
            "fusion_parts_elsewhere": module("/site-packages/fusion_parts_elsewhere.py"),
            "FusionPartsLibrary": module(main_file),
        }

        def reimport():
            modules["FusionPartsLibrary"] = module(main_file)
        repo_copy.on_run = linked.on_run = reimport
        result = reloader.reload(app([repo_copy, linked, other, stranger]), ["parts"], modules=modules)

        self.assertTrue(result["ok"], result)
        entry = result["results"][0]
        self.assertEqual(entry["modules_reloaded"], 2)
        self.assertEqual(entry["copies_stopped"], 2)
        self.assertEqual(repo_copy.calls, ["stop", "run"])
        self.assertEqual(linked.calls, ["stop"])
        self.assertEqual(other.calls, [])  # KiCad keeps running with its modules
        self.assertEqual(stranger.calls, [])
        self.assertIn("kicad_fusion_sync.core", modules)
        self.assertIn("fusion_parts_elsewhere", modules)

    def test_stopped_addin_starts_from_the_addins_folder_link(self):
        repo_copy = FakeScript(REPO / "addins/KiCadFusionSync")
        linked = FakeScript(REPO / "addins/KiCadFusionSync")
        linked.folder = "/Users/x/Library/Application Support/Autodesk/Autodesk Fusion 360/API/AddIns/KiCadFusionSync"
        # The link resolves into the repo.
        original = reloader._real
        reloader._real = lambda p: REPO / "addins/KiCadFusionSync" if "AddIns" in str(p) else original(p)
        try:
            result = reloader.reload(app([repo_copy, linked]), ["kicad"], modules={})
        finally:
            reloader._real = original
        self.assertTrue(result["ok"])
        self.assertEqual(linked.calls, ["run"])
        self.assertEqual(repo_copy.calls, [])

    def test_missing_and_failed_addins_are_reported(self):
        failing = FakeScript(REPO / "addins/FusionPartsLibrary")
        failing.run = lambda wait: False
        helper = FakeScript(REPO / "addins/FusionToolkitDev", running=True)
        result = reloader.reload(app([failing, helper]), ["parts", "kicad", "nope", "FusionToolkitDev"], modules={})
        self.assertFalse(result["ok"])
        errors = [r.get("error", "") for r in result["results"]]
        self.assertIn("refused to start", errors[0])
        self.assertIn("install.py", errors[1])
        self.assertIn("status --all", errors[2])
        self.assertIn("can't restart itself", errors[3])
        self.assertEqual(helper.calls, [])

    def test_status_lists_addins_and_unsaved_designs(self):
        with tempfile.TemporaryDirectory() as tmp:
            other = FakeScript(Path(tmp).resolve() / "Other")
            result = reloader.status(app([FakeScript(REPO / "addins/FusionPartsLibrary", running=True), other],
                                         [doc("Untitled", True), doc("Bracket v3", False)]))
        self.assertEqual(result["unsaved"], ["Untitled"])
        self.assertEqual([(a["name"], a["from_repo"]) for a in result["addins"]],
                         [("FusionPartsLibrary", True), ("Other", False)])


class AnyAddInTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.folder = self.root / "MyAddIn"
        self.folder.mkdir()
        self.script = FakeScript(self.folder, running=True)
        self.script.name = "MyAddIn"
        self.modules = {
            "MyAddIn": module(self.folder / "MyAddIn.py"),  # Fusion re-runs the main file itself
            "commands": module(self.folder / "commands/__init__.py"),
            "lib.util": module(self.folder / "lib/util.py"),
            "mylib": module(self.root / "site/mylib/__init__.py"),
            "mylib.sub": module(self.root / "site/mylib/sub.py"),
            "mylibrary": module(self.root / "site/mylibrary.py"),
            "json": module(self.root / "py/json/__init__.py"),
            "fusion_dev.reloader": module(self.folder / "fusion_dev/reloader.py"),
        }

    def tearDown(self):
        self.tmp.cleanup()

    def test_reload_by_name_drops_folder_modules_and_named_packages(self):
        result = reloader.reload(app([self.script]), ["myaddin"], ["mylib"], self.modules)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["results"][0]["modules_reloaded"], 4)
        self.assertEqual(sorted(self.modules), ["MyAddIn", "fusion_dev.reloader", "json", "mylibrary"])
        self.assertEqual(self.script.calls, ["stop", "run"])

    def test_reload_by_folder_path(self):
        result = reloader.reload(app([self.script]), [str(self.folder)], [], self.modules)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["results"][0]["addin"], "MyAddIn")
        self.assertEqual(result["results"][0]["real_folder"], str(self.folder))

    def test_same_name_in_two_folders_needs_the_path(self):
        twin_folder = self.root / "copy" / "MyAddIn"
        twin_folder.mkdir(parents=True)
        result = reloader.reload(app([self.script, FakeScript(twin_folder)]), ["MyAddIn"], [], self.modules)
        self.assertFalse(result["ok"])
        self.assertIn("pass the folder", result["results"][0]["error"])
        self.assertEqual(self.script.calls, [])

    def test_python_and_fusion_packages_are_never_dropped(self):
        for package in ("os", "adsk.core", "json", "fusion_dev", "../x"):
            result = reloader.reload(app([self.script]), ["MyAddIn"], [package], self.modules)
            self.assertFalse(result["ok"], package)
        self.assertEqual(self.script.calls, [])

    def test_handle_dispatches_and_defaults_to_this_repos_addins(self):
        self.assertTrue(reloader.handle(app([self.script]), "status", {})["ok"])
        result = reloader.handle(app([self.script]), "reload", {})
        self.assertEqual([r["addin"] for r in result["results"]], ["parts", "kicad"])  # not installed here
        with self.assertRaises(ValueError):
            reloader.handle(app([]), "delete", {})


class FakeSystem:
    def __init__(self, running=True, helper=True, unsaved=(), bridges_after=0, quits=True, starts=True):
        self.running = running
        self.helper = helper
        self.unsaved = list(unsaved)
        self.bridges_after = bridges_after  # status polls before the add-in bridges answer
        self.quits = quits
        self.starts = starts
        self.now = 0.0
        self.log = []
        self.dead = {"Sample"}
        self.names = ["FusionPartsLibrary", "KiCadFusionSync", "MyAddIn", "Sample"]
        self.reload_payloads = []

    def sleep(self, s):
        self.now += s

    def clock(self):
        return self.now

    def fusion_running(self):
        return self.running

    def quit_fusion(self):
        self.log.append("quit")
        if self.quits:
            self.running = False
            self.helper = False

    def launch_fusion(self):
        self.log.append("launch")
        if self.starts:
            self.running = True
            self.helper = True
            self.unsaved = []

    def post(self, port, action, payload=None, timeout=10):
        self.log.append((port, action))
        if not self.running:
            return {"ok": False, "connected": False, "error": "refused"}
        if port == cli.HELPER_PORT:
            if not self.helper:
                return {"ok": False, "connected": False, "error": "refused"}
            if action == "reload":
                self.reload_payloads.append(payload)
                names = [cli.ADDINS[k][0] if k in cli.ADDINS else k for k in payload["addins"]]
                return {"ok": True, "results": [{"addin": n, "ok": True, "modules_reloaded": 3,
                                                 "real_folder": "/f/" + n} for n in names]}
            repo = {a for a, _ in cli.ADDINS.values()}
            return {"ok": True, "unsaved": self.unsaved, "documents": [],
                    "addins": [{"name": n, "real_folder": "/f/" + n, "folder": "/f/" + n, "running": n not in self.dead,
                                "from_repo": n in repo, "run_on_startup": n in repo} for n in self.names]}
        if self.bridges_after > 0:
            self.bridges_after -= 1
            return {"ok": False, "connected": False, "error": "refused"}
        return {"ok": True}


def quiet(fn, *args, **kwargs):
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        return fn(*args, **kwargs)


class CliTests(unittest.TestCase):
    def test_reload_waits_for_the_bridges(self):
        system = FakeSystem(bridges_after=3)
        result = cli.reload(system, ["parts"], say=lambda m: None)
        self.assertTrue(result["ok"], result)
        self.assertIn((cli.HELPER_PORT, "reload"), system.log)
        self.assertNotIn("quit", system.log)

    def test_reload_reports_an_addin_that_did_not_start(self):
        system = FakeSystem()
        system.dead = {"KiCadFusionSync"}
        result = cli.reload(system, ["all"], say=lambda m: None)
        self.assertFalse(result["ok"])
        self.assertIn("KiCadFusionSync didn't start", result["error"])

    def test_reload_any_addin_with_packages(self):
        system = FakeSystem()
        result = cli.reload(system, ["MyAddIn"], ["mylib"], say=lambda m: None)
        self.assertTrue(result["ok"], result)
        self.assertEqual(system.reload_payloads, [{"addins": ["MyAddIn"], "packages": ["mylib"]}])
        system.dead.add("MyAddIn")
        result = cli.reload(system, ["MyAddIn"], say=lambda m: None)
        self.assertIn("MyAddIn didn't start", result["error"])

    def test_status_hides_stopped_addins_from_elsewhere_unless_all(self):
        self.assertEqual([a["name"] for a in cli.status(FakeSystem())["addins"]],
                         ["FusionPartsLibrary", "KiCadFusionSync", "MyAddIn"])
        self.assertEqual(cli.status(FakeSystem())["hidden_addins"], 1)
        self.assertEqual(len(cli.status(FakeSystem(), show_all=True)["addins"]), 4)

    def test_reload_without_helper_explains_how_to_start_it(self):
        result = cli.reload(FakeSystem(helper=False), ["all"], say=lambda m: None)
        self.assertFalse(result["ok"])
        self.assertIn("install.py --dev", result["error"])

    def test_reload_starts_fusion_when_it_is_closed(self):
        system = FakeSystem(running=False)
        result = cli.reload(system, [], say=lambda m: None)
        self.assertTrue(result["ok"], result)
        self.assertEqual([e for e in system.log if isinstance(e, str)], ["launch"])
        self.assertEqual(system.reload_payloads, [{"addins": ["parts", "kicad"], "packages": []}])

    def test_relaunch_refuses_with_unsaved_designs_unless_forced(self):
        system = FakeSystem(unsaved=["Untitled"])
        result = cli.relaunch(system, say=lambda m: None)
        self.assertFalse(result["ok"])
        self.assertIn("Untitled", result["error"])
        self.assertNotIn("quit", system.log)

        said = []
        result = cli.relaunch(system, force=True, say=said.append)
        self.assertTrue(result["ok"], result)
        self.assertEqual([e for e in system.log if isinstance(e, str)], ["quit", "launch"])

    def test_relaunch_without_helper_needs_force(self):
        result = cli.relaunch(FakeSystem(helper=False), say=lambda m: None)
        self.assertFalse(result["ok"])
        self.assertIn("--force", result["error"])

    def test_relaunch_gives_up_when_fusion_does_not_quit(self):
        system = FakeSystem(quits=False)
        said = []
        result = cli.relaunch(system, say=said.append)
        self.assertEqual(sum("probably showing a question" in m for m in said), 1)
        self.assertFalse(result["ok"])
        self.assertIn("didn't quit", result["error"])
        self.assertNotIn("launch", system.log)

    def test_unknown_addin_and_exit_codes(self):
        system = FakeSystem()
        system.dead.add("nope")
        self.assertEqual(quiet(cli.main, ["reload", "nope"], system), 1)
        self.assertEqual(quiet(cli.main, ["reload", "MyAddIn", "--package", "a", "--package", "b"], system), 0)
        self.assertEqual(system.reload_payloads[-1]["packages"], ["a", "b"])
        self.assertEqual(quiet(cli.main, ["--json", "status"], FakeSystem()), 0)
        self.assertEqual(quiet(cli.main, ["status"], FakeSystem(running=False)), 1)

    def test_launcher_and_addin_files_exist(self):
        self.assertTrue((REPO / "bin/fusion-dev").exists())
        self.assertTrue((REPO / "addins/FusionToolkitDev/FusionToolkitDev.manifest").exists())
        self.assertEqual(Path(cli.__file__).parent, REPO / "fusion_dev")


if __name__ == "__main__":
    unittest.main()
