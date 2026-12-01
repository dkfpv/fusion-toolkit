import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

STEP = """ISO-10303-21;
HEADER;
FILE_DESCRIPTION(('Test Block'),'2;1');
FILE_NAME('block.step','2026-10-29T12:00:00',(''),(''),'','Fusion','');
FILE_SCHEMA(('AUTOMOTIVE_DESIGN'));
ENDSEC;
DATA;
#1 = PRODUCT('BLK-1','Test Block','',(#2));
#9 = CARTESIAN_POINT('axis',(500.0,0.0,0.0));
#10 = CARTESIAN_POINT('',(0.0,0.0,0.0));
#11 = CARTESIAN_POINT('',(20.0,
  10.0,5.0));
#20 = VERTEX_POINT('',#10);
#21 = VERTEX_POINT('',#11);
#30 = MANIFOLD_SOLID_BREP('',#40);
ENDSEC;
END-ISO-10303-21;
"""


def binary_stl(triangles):
    data = bytearray(80) + struct.pack("<I", len(triangles))
    for tri in triangles:
        data += struct.pack("<12fH", 0, 0, 0, *[c for v in tri for c in v], 0)
    return bytes(data)


class TempHome(unittest.TestCase):
    """Isolate config and library in a temp folder for every test."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.home = self.tmp / "home"
        self.home.mkdir()
        from fusion_parts import config
        p = patch.multiple(config, CONFIG_DIR=self.home / ".fusion-toolkit",
                           CONFIG_FILE=self.home / ".fusion-toolkit" / "config.json",
                           DEFAULTS=dict(config.DEFAULTS, library_path=str(self.tmp / "library")))
        p.start()
        self.addCleanup(p.stop)
        # The add-in reloads fusion_parts.config, which drops the patches above; point HOME and
        # FUSION_TOOLKIT_HOME at the temp folder too so a reloaded config never sees the real home.
        env = patch.dict(os.environ, {"HOME": str(self.home),
                                      "FUSION_TOOLKIT_HOME": str(self.home / ".fusion-toolkit")}, clear=False)
        env.start()
        os.environ.pop("FUSION_PARTS_LIBRARY", None)
        self.addCleanup(env.stop)
        self.library_root = self.tmp / "library"

    def write(self, name, content):
        path = self.tmp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode() if isinstance(content, str) else content)
        return path
