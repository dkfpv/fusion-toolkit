"""Fusion Parts Library add-in: download parts (LCSC/JLC, GrabCAD, TraceParts, files) and insert them.

All Fusion API calls happen on the main thread via a custom event; downloads run in worker threads.
A localhost-only HTTP bridge (127.0.0.1:18768) lets the `fusion-parts` CLI insert parts too.
"""
import json
import os
import queue
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import adsk.core
import adsk.fusion

ROOT = str(Path(__file__).resolve().parents[2])
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

HOST, PORT = "127.0.0.1", 18768
EVENT_ID = "FusionPartsLibrary_MainThread"
PALETTE_ID = "FusionPartsLibrary_Palette"
COMMAND_ID = "FusionPartsLibrary_Open"
_app = _ui = _event = _server = _service = None
_handlers = []
# Fusion has no "theme changed" event: re-check after every command (closing Preferences is one) and, while the
# panel is open, every few seconds (Fusion can follow the Mac's light/dark setting by itself).
THEME_CHECK_S = 2.5
_theme_sent = None    # the theme the panel was last given
_panel_open = False   # the background check only runs while the panel is visible
_theme_stop = threading.Event()
_calls = queue.Queue()
_main_thread = None


def _reload_package():
    """Fusion keeps modules loaded across add-in restarts; reload ours so updates take effect."""
    import importlib
    for name in ("config", "downloads", "step_info", "preview", "browser", "sources", "catalog", "fusion_ops", "service"):
        module = sys.modules.get("fusion_parts." + name)
        if module:
            importlib.reload(module)
    from fusion_parts import fusion_ops, service
    return fusion_ops, service


def run_on_main(fn, timeout=600):
    """Run fn() on Fusion's main thread and return its result (call from worker threads only)."""
    if threading.current_thread() is _main_thread:
        return fn()
    box = queue.Queue()
    _calls.put((fn, box))
    _app.fireCustomEvent(EVENT_ID, "")
    ok, value = box.get(timeout=timeout)
    if not ok:
        raise value
    return value


def _ui_theme():
    """Fusion's colour theme for the panel: "light", "dark" or "darkblue" (the panel CSS has a set for each)."""
    try:
        theme = _app.preferences.generalPreferences.activeUserInterfaceTheme
        themes = adsk.core.UserInterfaceThemes
        return {themes.DarkBlueUserInterfaceTheme: "darkblue", themes.DarkGrayUserInterfaceTheme: "dark"}.get(theme, "light")
    except Exception:
        return "light"


def _sync_theme():
    """Main thread: give the open panel Fusion's theme if it changed. Returns the theme and whether it's open."""
    global _theme_sent, _panel_open
    palette = _ui.palettes.itemById(PALETTE_ID) if _ui else None
    _panel_open = bool(palette and palette.isVisible)
    theme = _ui_theme()
    if _panel_open and theme != _theme_sent:
        _theme_sent = theme
        palette.sendInfoToHTML("theme", theme)
    return {"ok": True, "theme": theme, "panel_open": _panel_open}


def _theme_loop(stop_event):
    while not stop_event.wait(THEME_CHECK_S):
        if _panel_open:
            _calls.put((_sync_theme, None))
            _app.fireCustomEvent(EVENT_ID, "")


class _CommandTerminated(adsk.core.ApplicationCommandEventHandler):
    def notify(self, args):
        try:
            _sync_theme()
        except Exception:
            pass


class _Host:
    def run_on_main(self, fn):
        return run_on_main(fn)

    def publish(self, state):
        def send():
            global _theme_sent
            palette = _ui.palettes.itemById(PALETTE_ID)
            if palette:
                _theme_sent = _ui_theme()
                palette.sendInfoToHTML("state", json.dumps(dict(state, theme=_theme_sent)))
        if threading.current_thread() is _main_thread:
            send()
        else:
            _calls.put((send, None))
            _app.fireCustomEvent(EVENT_ID, "")

    def insert(self, part):
        return _ops.insert(_app, _ui, part)

    def open_part(self, part):
        return _ops.open_part(_app, part)

    def design_bom(self):
        return _ops.design_bom(_app)

    def pick_save_file(self, name):
        dialog = _ui.createFileDialog()
        dialog.title = "Save the bill of materials"
        dialog.filter = "CSV (*.csv)"
        dialog.initialFilename = name
        return dialog.filename if dialog.showSave() == adsk.core.DialogResults.DialogOK else None

    def cloud_projects(self):
        return _ops.cloud_projects(_app)

    def make_preview(self, part):
        return _ops.make_preview(_app, part)

    def save_to_cloud(self, part, project):
        return _ops.save_to_cloud(_app, part, project)

    def pick_files(self):
        dialog = _ui.createFileDialog()
        dialog.title = "Choose 3D models or ZIPs to add to the library (each file becomes a part)"
        dialog.filter = "3D models (*.step;*.stp;*.iges;*.igs;*.sat;*.smt;*.f3d;*.stl;*.zip);;All files (*.*)"
        dialog.isMultiSelectEnabled = True
        if dialog.showOpen() != adsk.core.DialogResults.DialogOK:
            return []
        return list(dialog.filenames)

    def pick_folder(self):
        dialog = _ui.createFolderDialog()
        dialog.title = "Choose where the parts library lives"
        return dialog.folder if dialog.showDialog() == adsk.core.DialogResults.DialogOK else None

    def active_project(self):
        """The active design's Fusion project; None for unsaved designs (they have no data file yet)."""
        doc = _app.activeDocument
        data_file = doc.dataFile if doc and doc.isSaved else None
        project = data_file.parentProject if data_file else None
        return {"id": project.id, "name": project.name} if project else None

    def reveal(self, path):
        if sys.platform == "darwin":
            subprocess.Popen(["open", "-R", path] if os.path.isfile(path) else ["open", path])
        elif sys.platform == "win32":
            subprocess.Popen(["explorer", "/select,", path] if os.path.isfile(path) else ["explorer", path])


_ops = None


class _MainThreadEvent(adsk.core.CustomEventHandler):
    def notify(self, args):
        for _ in range(32):
            try:
                fn, box = _calls.get_nowait()
            except queue.Empty:
                return
            try:
                value = fn()
                if box is not None:
                    box.put((True, value))
            except Exception as exc:
                if box is not None:
                    box.put((False, exc))


class _DocumentChanged(adsk.core.DocumentEventHandler):
    """Another design became active, or a design was saved into a project: follow its library."""
    def notify(self, args):
        try:
            _service.refresh_project()
            palette = _ui.palettes.itemById(PALETTE_ID)
            if palette and palette.isVisible:
                _Host().publish(_service.state())
        except Exception:
            pass


_document_events = []


def _show_palette():
    global _panel_open
    palette = _ui.palettes.itemById(PALETTE_ID)
    if not palette:
        palette = _ui.palettes.add(PALETTE_ID, "Parts Library",
                                   Path(__file__).with_name("panel.html").as_uri() + "?theme=" + _ui_theme(),
                                   True, True, True, 480, 720)
        handler = _PaletteHandler()
        palette.incomingFromHTML.add(handler)
        _handlers.append(handler)
        palette.dockingState = adsk.core.PaletteDockingStates.PaletteDockStateRight
    palette.isVisible = True
    _panel_open = True
    _service.refresh_project()
    _Host().publish(_service.state())


class _PaletteHandler(adsk.core.HTMLEventHandler):
    def notify(self, args):
        if args.action == "response":
            return
        if args.action == "theme":
            args.returnData = _ui_theme()
            return
        try:
            data = json.loads(args.data or "{}")
            result = _service.handle(args.action, data if isinstance(data, dict) else {})
            if args.action == "state" and isinstance(result, dict):
                result = dict(result, theme=_ui_theme())
        except Exception as exc:
            result = {"ok": False, "error": str(exc)}
        args.returnData = json.dumps(result, default=str)


class _CommandCreated(adsk.core.CommandCreatedEventHandler):
    def notify(self, args):
        handler = _CommandExecute()
        args.command.execute.add(handler)
        _handlers.append(handler)


class _CommandExecute(adsk.core.CommandEventHandler):
    def notify(self, args):
        _show_palette()


class _Bridge(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, data, code=200):
        body = json.dumps(data, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        try:
            if self.headers.get("Origin"):
                raise PermissionError("Browser requests are not accepted")
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length < 1 << 20:
                raise ValueError("Invalid request size")
            req = json.loads(self.rfile.read(length))
            action = str(req.get("action") or "status")
            if action == "theme":  # Fusion's theme as the panel sees it (for checks and scripts)
                self._send(run_on_main(_sync_theme, timeout=30))
                return
            if action not in ("status", "list", "get", "insert", "open", "cloud", "preview", "bom"):
                raise ValueError("Action not available over the bridge: " + action)
            self._send(run_on_main(lambda: _service.handle(action, req.get("payload") or {}), timeout=300))
        except Exception as exc:
            self._send({"ok": False, "error": str(exc)}, 400)


def _stop_previous_copies(context):
    """Fusion can run this add-in twice (e.g. from its folder and from the AddIns symlink) or reload it
    without calling stop(). Stop any earlier copy: otherwise it keeps the port while this copy takes the
    main-thread event, and every bridge request waits forever."""
    this_file = Path(__file__).resolve()
    me = sys.modules.get(__name__)
    for module in list(sys.modules.values()):
        filename = getattr(module, "__file__", None)
        if module is me or not filename:
            continue
        try:
            same = Path(filename).resolve() == this_file
        except (OSError, ValueError):
            continue
        if same and callable(getattr(module, "stop", None)):
            try:
                module.stop(context)
            except Exception:
                pass
    # A server whose module was replaced without stop() is still serving on our port.
    for thread in threading.enumerate():
        server = getattr(getattr(thread, "_target", None), "__self__", None)
        if (isinstance(server, ThreadingHTTPServer) and server is not _server
                and server.server_address == (HOST, PORT)):
            server.shutdown()
            server.server_close()


def run(context):
    global _app, _ui, _event, _server, _service, _ops, _main_thread, _theme_stop
    try:
        _app = adsk.core.Application.get()
        _ui = _app.userInterface
        _main_thread = threading.current_thread()
        _stop_previous_copies(context)
        _ops, service = _reload_package()
        _service = service.Service(_Host())
        try:
            _app.unregisterCustomEvent(EVENT_ID)
        except Exception:
            pass
        _event = _app.registerCustomEvent(EVENT_ID)
        handler = _MainThreadEvent()
        _event.add(handler)
        _handlers.append(handler)

        definition = _ui.commandDefinitions.itemById(COMMAND_ID)
        if definition:
            definition.deleteMe()
        definition = _ui.commandDefinitions.addButtonDefinition(
            COMMAND_ID, "Parts Library", "Download parts from LCSC/JLC, GrabCAD, TraceParts or files and insert them.")
        handler = _CommandCreated()
        definition.commandCreated.add(handler)
        _handlers.append(handler)
        panel = _ui.allToolbarPanels.itemById("SolidScriptsAddinsPanel")
        if panel and not panel.controls.itemById(COMMAND_ID):
            panel.controls.addCommand(definition).isPromoted = True

        for event in (_app.documentActivated, _app.documentSaved):
            handler = _DocumentChanged()
            event.add(handler)
            _document_events.append((event, handler))
        handler = _CommandTerminated()
        _ui.commandTerminated.add(handler)
        _document_events.append((_ui.commandTerminated, handler))
        _theme_stop = threading.Event()
        threading.Thread(target=_theme_loop, args=(_theme_stop,), daemon=True).start()

        try:
            _server = ThreadingHTTPServer((HOST, PORT), _Bridge)
            _server.daemon_threads = True
            threading.Thread(target=_server.serve_forever, daemon=True).start()
        except OSError:
            _server = None  # port busy (another copy running): the panel still works
    except Exception as exc:
        if _ui:
            _ui.messageBox("Parts Library could not start: " + str(exc))


def stop(context):
    global _server
    for event, handler in _document_events:
        try:
            event.remove(handler)
        except Exception:
            pass
    _document_events.clear()
    _theme_stop.set()
    if _server:
        _server.shutdown()
        _server.server_close()
        _server = None
    try:
        _app.unregisterCustomEvent(EVENT_ID)
    except Exception:
        pass
    if _ui:
        panel = _ui.allToolbarPanels.itemById("SolidScriptsAddinsPanel")
        control = panel.controls.itemById(COMMAND_ID) if panel else None
        if control:
            control.deleteMe()
        definition = _ui.commandDefinitions.itemById(COMMAND_ID)
        if definition:
            definition.deleteMe()
        palette = _ui.palettes.itemById(PALETTE_ID)
        if palette:
            palette.deleteMe()
    _handlers.clear()
