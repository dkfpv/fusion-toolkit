import struct
import unittest
import zlib

from fusion_parts import preview
from tests.parts.helpers import TempHome, binary_stl

# A unit cube: 8 corners, 12 triangles.
CUBE_XYZ = [0, 0, 0, 1, 0, 0, 1, 1, 0, 0, 1, 0, 0, 0, 1, 1, 0, 1, 1, 1, 1, 0, 1, 1]
CUBE_TRIS = [0, 1, 2, 0, 2, 3, 4, 6, 5, 4, 7, 6, 0, 4, 5, 0, 5, 1,
             1, 5, 6, 1, 6, 2, 2, 6, 7, 2, 7, 3, 3, 7, 4, 3, 4, 0]


def decode(png):
    """RGBA pixels of a PNG written by preview._png (filter 0, 8-bit RGBA)."""
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = struct.unpack(">II", png[16:24])
    pos, idat = 8, b""
    while pos < len(png):
        n = struct.unpack(">I", png[pos:pos + 4])[0]
        if png[pos + 4:pos + 8] == b"IDAT":
            idat += png[pos + 8:pos + 8 + n]
        pos += 12 + n
    raw = zlib.decompress(idat)
    stride = width * 4 + 1
    return width, height, [raw[y * stride + 1:(y + 1) * stride] for y in range(height)]


def pixel(rows, x, y):
    return tuple(rows[y][x * 4:x * 4 + 4])


class PreviewTests(TempHome):
    def test_cube_is_drawn_centred_with_shaded_faces(self):
        w, h, rows = decode(preview.render([(CUBE_XYZ, CUBE_TRIS, (200, 150, 60))], size=96))
        self.assertEqual((w, h), (96, 96))
        self.assertEqual(pixel(rows, 0, 0)[3], 0, "background is transparent")
        self.assertEqual(pixel(rows, 48, 48)[3], 255, "the part fills the middle")
        shades = {pixel(rows, x, y)[:3] for y in range(0, 96, 3) for x in range(0, 96, 3) if pixel(rows, x, y)[3]}
        self.assertGreaterEqual(len(shades), 3, "the three visible faces get different shades")
        self.assertTrue(all(r >= g >= b for r, g, b in shades), "the body colour is kept")

    def test_stl_files_and_empty_meshes(self):
        tri = [((0, 0, 0), (10, 0, 0), (0, 10, 0)), ((0, 0, 0), (0, 10, 0), (0, 0, 10))]
        meshes = preview.stl_mesh(self.write("p.stl", binary_stl(tri)))
        self.assertEqual(len(meshes[0][1]), 6)
        self.assertEqual(decode(preview.render(meshes, size=32))[0], 32)
        with self.assertRaises(ValueError):
            preview.render([([], [], (0, 0, 0))])


if __name__ == "__main__":
    unittest.main()
