"""Exercise the Fusion-side code against a small fake of the adsk API (real Fusion is tested by hand)."""
import importlib
import importlib.util
import json
import sys
import threading
import time
import types
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import MagicMock, patch

from tests.parts.helpers import STEP, TempHome

ROOT = Path(__file__).resolve().parents[2]


class Attributes(dict):
    def add(self, group, key, value):
        self[group, key] = value

    def itemByName(self, group, key):
        return types.SimpleNamespace(value=self[group, key]) if (group, key) in self else None


class Component:
    def __init__(self, name="Imported"):
        self.name, self.partNumber, self.description = name, "", ""
        self.attributes = Attributes()


class Items(list):
    """A Fusion collection (count/item/add) over a list; for folders, add() makes a child folder."""
    def __init__(self, owner_or_items=()):
        if isinstance(owner_or_items, (list, tuple)):
            super().__init__(owner_or_items)
            self.owner = None
        else:
            super().__init__()
            self.owner = owner_or_items

    @property
    def count(self):
        return len(self)

    def item(self, i):
        return self[i]

    def add(self, name):
        child = types.SimpleNamespace(name=name, children=[])
        child.dataFolders = Items(child)
        self.append(child)
        if self.owner is not None:
            self.owner.children.append(child)
        return child


class Occurrences(list):
    @property
    def count(self):
        return len(self)

    def item(self, i):
        return self[i]

    def addByInsert(self, data_file, matrix, ref):
        occ = types.SimpleNamespace(component=Component(data_file.name), isGroundToParent=True)
        self.append(occ)
        return occ


def fake_adsk():
    core, fusion = types.ModuleType("adsk.core"), types.ModuleType("adsk.fusion")
    for name in ("CustomEventHandler", "HTMLEventHandler", "CommandCreatedEventHandler", "CommandEventHandler",
                 "DocumentEventHandler", "ApplicationCommandEventHandler"):
        setattr(core, name, object)
    core.UserInterfaceThemes = types.SimpleNamespace(
        ClassicUserInterfaceTheme=0, LightGrayUserInterfaceTheme=1, DarkBlueUserInterfaceTheme=2,
        DarkGrayUserInterfaceTheme=3, DeviceUserInterfaceTheme=4)
    core.Matrix3D = types.SimpleNamespace(create=lambda: "I")
    core.DialogResults = types.SimpleNamespace(DialogOK=1)
    core.PaletteDockingStates = types.SimpleNamespace(PaletteDockStateRight=2)
    fusion.Design = types.SimpleNamespace(cast=lambda x: x)
    fusion.DesignIntentTypes = types.SimpleNamespace(PartDesignIntentType=1, HybridDesignIntentType=3)
    adsk = types.ModuleType("adsk")
    adsk.core, adsk.fusion = core, fusion
    adsk.doEvents = lambda: None
    return adsk


class FusionOpsTests(TempHome):
    def setUp(self):
        super().setUp()
        adsk = fake_adsk()
        p = patch.dict(sys.modules, {"adsk": adsk, "adsk.core": adsk.core, "adsk.fusion": adsk.fusion})
        p.start()
        self.addCleanup(p.stop)
        import fusion_parts.fusion_ops as ops
        self.ops = importlib.reload(ops)
        self.root = types.SimpleNamespace(occurrences=Occurrences())
        self.design = types.SimpleNamespace(rootComponent=self.root, designIntent=1,
                                            snapshots=types.SimpleNamespace(hasPendingSnapshot=False))
        importer = MagicMock()
        importer.importToTarget.side_effect = lambda opts, target: target.occurrences.append(
            types.SimpleNamespace(component=Component(), isGroundToParent=True)) or True
        self.app = types.SimpleNamespace(activeProduct=self.design, importManager=importer,
                                         data=MagicMock())
        self.step = self.write("Part.step", STEP)

    def part(self, **extra):
        return {"id": "C1", "name": "Relay", "mpn": "HF46F", "category": "modules", "model_path": str(self.step), **extra}

    def test_insert_local_stamps_and_switches_to_hybrid(self):
        ui = MagicMock()
        res = self.ops.insert(self.app, ui, self.part())
        comp = self.root.occurrences[0].component
        self.assertEqual((comp.name, comp.partNumber, comp.description), ("Relay", "HF46F", "Relay"))
        self.assertEqual(comp.attributes["FusionParts", "id"], "C1")
        self.assertTrue(res["switched_to_hybrid"])
        self.assertEqual(self.design.designIntent, 3)
        ui.commandDefinitions.itemById.assert_called_with("FusionMoveCommand")

    def test_insert_leaves_the_part_movable(self):
        # Fusion grounds the first component of a design; the Move tool then refuses to move it.
        self.ops.insert(self.app, MagicMock(), self.part())
        self.app.data.findFileById.return_value = types.SimpleNamespace(name="Relay v1")
        self.ops.insert(self.app, None, self.part(fusion_cloud={"data_file_id": "urn:1"}))
        self.assertEqual([o.isGroundToParent for o in self.root.occurrences], [False, False])

    def test_inserting_an_f3d_removes_the_xref_copy_fusion_writes(self):
        f3d = self.write("lib/Flange/Flange.f3d", b"PK fusion archive")
        xref = f3d.parent / "_XRef_"

        def import_like_fusion(opts, target):  # Fusion copies an imported .f3d into _XRef_ next to it
            xref.mkdir(exist_ok=True)
            (xref / "Flange.f3d").write_bytes(b"copy")
            target.occurrences.append(types.SimpleNamespace(component=Component(), isGroundToParent=True))
            return True
        self.app.importManager.importToTarget.side_effect = import_like_fusion
        self.ops.insert(self.app, None, self.part(model_path=str(f3d)))
        self.assertFalse(xref.exists())
        xref.mkdir()  # an _XRef_ that was there before is the user's: keep it
        self.ops.insert(self.app, None, self.part(model_path=str(f3d)))
        self.assertTrue(xref.exists())

    def test_insert_prefers_cloud_and_falls_back(self):
        self.app.data.findFileById.return_value = types.SimpleNamespace(name="Relay v1")
        res = self.ops.insert(self.app, None, self.part(fusion_cloud={"data_file_id": "urn:1"}))
        self.assertTrue(res["from_cloud"])
        self.app.data.findFileById.side_effect = RuntimeError("offline")
        res = self.ops.insert(self.app, None, self.part(fusion_cloud={"data_file_id": "urn:1"}))
        self.assertFalse(res["from_cloud"])
        self.assertEqual(len(self.root.occurrences), 2)

    def _hub(self, *names):
        def folder(name):
            f = types.SimpleNamespace(name=name, children=[])
            f.dataFolders = Items(f)
            return f
        projects = [types.SimpleNamespace(name=n, rootFolder=folder("root")) for n in names]
        self.app.data = types.SimpleNamespace(activeHub=types.SimpleNamespace(dataProjects=Items(projects)))
        return projects

    def test_cloud_folder_uses_an_existing_project_and_never_creates_one(self):
        robot, _ = self._hub("Robot Arm", "Drone")
        project, folder = self.ops._folder(self.app, "robot arm", "connectors")
        self.assertIs(project, robot)
        self.assertEqual(folder.name, "connectors")
        with self.assertRaisesRegex(ValueError, "no Fusion project called .Robto Arm."):
            self.ops._folder(self.app, "Robto Arm", "connectors")
        self.assertEqual(self.ops.cloud_projects(self.app), ["Drone", "Robot Arm"])

    def test_cloud_folder_defaults_to_the_current_designs_project(self):
        robot, _ = self._hub("Robot Arm", "Drone")
        self.app.activeDocument = types.SimpleNamespace(isSaved=True, dataFile=types.SimpleNamespace(parentProject=robot))
        project, folder = self.ops._folder(self.app, "", "connectors")
        self.assertIs(project, robot)
        self.assertEqual([robot.rootFolder.children[0].name, folder.name], ["Parts Library", "connectors"])
        self.app.activeDocument = types.SimpleNamespace(isSaved=False, dataFile=None)
        with self.assertRaisesRegex(ValueError, "Save this design to a Fusion project first"):
            self.ops._folder(self.app, "", "connectors")

    def test_mesh_size_is_in_millimetres(self):
        cube_cm = ([0, 0, 0, 3.2, 1.45, 3.2], [0, 1, 0], (1, 1, 1))  # Fusion meshes are in cm
        self.assertEqual(self.ops.mesh_size_mm([cube_cm]), [32.0, 14.5, 32.0])
        self.assertIsNone(self.ops.mesh_size_mm([]))

    def test_insert_stamps_where_the_part_came_from(self):
        part = self.part(supplier="TraceParts", supplier_url="https://www.traceparts.com/en/product/x",
                         source="https://www.traceparts.com/en/product/x?PartNumber=P70", datasheet="https://ds/x.pdf",
                         manufacturer="HARWIN", folder="/lib/connectors/Relay")
        self.ops.insert(self.app, None, part)
        attrs = self.root.occurrences[0].component.attributes
        for key, value in (("supplier", "TraceParts"), ("supplier_url", "https://www.traceparts.com/en/product/x"),
                           ("source", "https://www.traceparts.com/en/product/x?PartNumber=P70"),
                           ("datasheet", "https://ds/x.pdf"), ("manufacturer", "HARWIN"), ("name", "Relay"),
                           ("library", "/lib"), ("id", "C1"), ("mpn", "HF46F")):
            self.assertEqual(attrs["FusionParts", key], value, key)

    def test_design_bom_counts_parts_and_keeps_provenance(self):
        def comp(label, bodies=0, children=(), **attrs):
            c = Component(label)
            c.id = "comp-" + label
            c.bRepBodies = Items([object()] * bodies)
            c.children = list(children)
            for k, v in attrs.items():
                c.attributes.add("FusionParts", k, v)
            return c

        def occ(component):
            return types.SimpleNamespace(component=component, childOccurrences=Items(
                [occ(child) for child in component.children]))
        # A library part made of two STEP sub-bodies, used twice; a McMaster screw; an assembly holding a
        # third copy of the library part and a bracket of your own.
        pin = comp("Pogo pin", children=[comp("body", 1), comp("tip", 1)], id="P70", supplier="TraceParts",
                   supplier_url="https://tp/x", mpn="P70-2200045", name="P70-2200045")
        screw = comp("91290A115", 1)
        sub = comp("Sub assembly", children=[pin, comp("Bracket", 1)])
        self.root.occurrences = Items([occ(pin), occ(pin), occ(screw), occ(sub)])
        bom = self.ops.design_bom(self.app)
        rows = {r["component"]: r for r in bom["rows"]}
        self.assertEqual(set(rows), {"Pogo pin", "91290A115", "Bracket"}, "library internals and empty assemblies are not lines")
        self.assertEqual(rows["Pogo pin"]["quantity"], 3)
        self.assertEqual((rows["Pogo pin"]["supplier"], rows["Pogo pin"]["supplier_url"], rows["Pogo pin"]["from_library"]),
                         ("TraceParts", "https://tp/x", True))
        self.assertEqual((rows["91290A115"]["quantity"], rows["91290A115"]["from_library"]), (1, False))
        # A library part opened as its own design is the root component: one line too.
        self.root.attributes = Attributes()
        self.root.attributes.add("FusionParts", "id", "C2040")
        self.root.name, self.root.partNumber, self.root.description = "RP2040", "RP2040", "RP2040"
        rows = {r["component"]: r for r in self.ops.design_bom(self.app)["rows"]}
        self.assertEqual((rows["RP2040"]["quantity"], rows["RP2040"]["id"]), (1, "C2040"))

    def test_insert_errors(self):
        with self.assertRaisesRegex(FileNotFoundError, "missing"):
            self.ops.insert(self.app, None, self.part(model_path=str(self.tmp / "gone.step")))
        self.app.activeProduct = None
        with self.assertRaisesRegex(ValueError, "Open or create"):
            self.ops.insert(self.app, None, self.part())
        with self.assertRaisesRegex(ValueError, "cannot import .obj"):
            self.ops._options(self.app, "/x/model.obj")


class AddinTests(TempHome):
    """Load the add-in with a fake Fusion, then drive it through the palette and the HTTP bridge."""

    def setUp(self):
        super().setUp()
        adsk = fake_adsk()
        self.fired = []
        app = MagicMock()
        self.app = app
        app.fireCustomEvent.side_effect = lambda *a: self.fired.append(a) or self.pump()
        adsk.core.Application = types.SimpleNamespace(get=lambda: app)
        p = patch.dict(sys.modules, {"adsk": adsk, "adsk.core": adsk.core, "adsk.fusion": adsk.fusion})
        p.start()
        self.addCleanup(p.stop)
        spec = importlib.util.spec_from_file_location(
            "parts_addin_under_test", ROOT / "addins/FusionPartsLibrary/FusionPartsLibrary.py")
        self.addin = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = self.addin
        self.addCleanup(sys.modules.pop, spec.name, None)
        spec.loader.exec_module(self.addin)
        self.addin.PORT = 0  # any free port
        self.addin.run({})
        self.addCleanup(self.addin.stop, {})
        self.event_handler = app.registerCustomEvent.return_value.add.call_args.args[0]

    def pump(self):
        # The most recently registered handler owns the custom event, as in Fusion.
        self.app.registerCustomEvent.return_value.add.call_args.args[0].notify(None)

    def test_second_copy_replaces_the_first(self):
        # Fusion can run the add-in twice (its own folder and the AddIns symlink). The second copy must
        # stop the first, or the first's bridge waits forever on a main-thread event it no longer owns.
        link = self.tmp / "AddIns" / "FusionPartsLibrary"
        link.parent.mkdir()
        link.symlink_to(ROOT / "addins/FusionPartsLibrary")
        spec = importlib.util.spec_from_file_location("parts_addin_second_copy", link / "FusionPartsLibrary.py")
        second = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = second
        self.addCleanup(sys.modules.pop, spec.name, None)
        spec.loader.exec_module(second)
        second.PORT = 0
        second.run({})
        self.addCleanup(second.stop, {})
        self.assertIsNone(self.addin._server)
        port = second._server.server_address[1]
        req = urllib.request.Request(f"http://127.0.0.1:{port}/", data=json.dumps({"action": "list"}).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            self.assertTrue(json.loads(r.read())["ok"])

    def test_follows_the_active_designs_project(self):
        project = types.SimpleNamespace(id="urn:project:robot", name="Robot Arm")
        self.app.activeDocument = types.SimpleNamespace(isSaved=True, dataFile=types.SimpleNamespace(parentProject=project))
        self.assertEqual(self.addin._Host().active_project(), {"id": "urn:project:robot", "name": "Robot Arm"})
        # Switching designs fires documentActivated; the handler re-reads the project.
        activated = self.app.documentActivated.add.call_args.args[0]
        activated.notify(None)
        self.assertEqual(self.addin._service.project["name"], "Robot Arm")
        self.app.activeDocument = types.SimpleNamespace(isSaved=False, dataFile=None)
        activated.notify(None)
        self.assertIsNone(self.addin._service.project)
        self.addin.stop({})
        self.app.documentActivated.remove.assert_called_once_with(activated)

    def test_palette_and_bridge(self):
        from fusion_parts import config
        from fusion_parts.catalog import Library
        # run() reloads fusion_parts.config; the library must still be inside the temp folder.
        self.assertTrue(Path(config.load()["library_path"]).is_relative_to(self.tmp))
        Library().add_file(self.write("Fan.step", STEP))
        args = types.SimpleNamespace(action="state", data="{}", returnData=None)
        handler = self.addin._PaletteHandler()
        handler.notify(args)
        state = json.loads(args.returnData)
        self.assertEqual([p["id"] for p in state["parts"]], ["FAN"])
        args = types.SimpleNamespace(action="nonsense", data="{}", returnData=None)
        handler.notify(args)
        self.assertFalse(json.loads(args.returnData)["ok"])

        port = self.addin._server.server_address[1]
        req = urllib.request.Request(f"http://127.0.0.1:{port}/", data=json.dumps({"action": "list"}).encode(),
                                     headers={"Content-Type": "application/json"})
        # The bridge thread blocks until the main-thread event runs; our fake fires it synchronously.
        with urllib.request.urlopen(req, timeout=5) as r:
            self.assertEqual(json.loads(r.read())["parts"][0]["id"], "FAN")
        bad = urllib.request.Request(f"http://127.0.0.1:{port}/", data=b'{"action":"remove"}',
                                     headers={"Origin": "https://evil.example"})
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(bad, timeout=5)
        self.assertIn("Browser requests", json.loads(ctx.exception.read())["error"])

    def set_theme(self, value):
        self.app.preferences.generalPreferences.activeUserInterfaceTheme = value

    def test_theme_changes_reach_the_open_panel(self):
        themes = sys.modules["adsk.core"].UserInterfaceThemes
        palette = self.app.userInterface.palettes.itemById.return_value
        palette.isVisible = True
        terminated = self.app.userInterface.commandTerminated.add.call_args.args[0]
        self.set_theme(themes.DarkBlueUserInterfaceTheme)
        terminated.notify(None)  # e.g. the Preferences dialog closed
        palette.sendInfoToHTML.assert_called_once_with("theme", "darkblue")
        terminated.notify(None)  # unchanged: nothing sent
        palette.sendInfoToHTML.assert_called_once()
        self.set_theme(themes.LightGrayUserInterfaceTheme)
        terminated.notify(None)
        palette.sendInfoToHTML.assert_called_with("theme", "light")
        self.set_theme(themes.DarkGrayUserInterfaceTheme)
        self.assertEqual(self.addin._ui_theme(), "dark")
        self.set_theme(themes.ClassicUserInterfaceTheme)
        self.assertEqual(self.addin._ui_theme(), "light")
        self.addin.stop({})
        self.app.userInterface.commandTerminated.remove.assert_called_once_with(terminated)

    def test_background_check_runs_only_while_the_panel_is_open(self):
        themes = sys.modules["adsk.core"].UserInterfaceThemes
        palette = self.app.userInterface.palettes.itemById.return_value
        self.addin.THEME_CHECK_S = 0.01
        stop_event = threading.Event()
        self.addCleanup(stop_event.set)
        palette.isVisible = False
        self.addin._sync_theme()
        self.assertFalse(self.addin._panel_open)
        threading.Thread(target=self.addin._theme_loop, args=(stop_event,), daemon=True).start()
        time.sleep(0.1)
        palette.sendInfoToHTML.assert_not_called()  # closed panel: the loop does nothing
        palette.isVisible = True
        self.addin._panel_open = True  # what opening the panel does
        self.set_theme(themes.DarkBlueUserInterfaceTheme)  # e.g. macOS switched to dark
        for _ in range(100):
            if palette.sendInfoToHTML.called:
                break
            time.sleep(0.01)
        palette.sendInfoToHTML.assert_called_with("theme", "darkblue")

    def test_bridge_reports_the_theme(self):
        themes = sys.modules["adsk.core"].UserInterfaceThemes
        self.set_theme(themes.DarkBlueUserInterfaceTheme)
        self.app.userInterface.palettes.itemById.return_value.isVisible = False
        port = self.addin._server.server_address[1]
        req = urllib.request.Request(f"http://127.0.0.1:{port}/", data=b'{"action":"theme"}',
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            self.assertEqual(json.loads(r.read()), {"ok": True, "theme": "darkblue", "panel_open": False})


if __name__ == "__main__":
    unittest.main()
