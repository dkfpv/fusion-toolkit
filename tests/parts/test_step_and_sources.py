import json
import unittest
from pathlib import Path
from unittest.mock import patch

from fusion_parts import sources, step_info
from tests.parts.helpers import STEP, TempHome, binary_stl

EASYEDA = {
    "success": True,
    "result": {
        "title": "USB-C 16P receptacle",
        "description": "Type-C connector",
        "dataStr": {"head": {"c_para": {"Manufacturer": "Korean Hroparts Elec", "Manufacturer Part": "TYPE-C-31-M-12",
                                        "package": "USB-C-SMD_TYPE-C-31-M-12", "link": "https://example.com/ds.pdf"}}},
        "lcsc": {"number": "C165948", "url": "https://www.lcsc.com/product-detail/C165948.html"},
        "packageDetail": {"title": "USB-C-SMD", "dataStr": {"shape": [
            "TRACK~1~2", 'SVGNODE~{"attrs":{"uuid":"abc123","title":"TYPE-C-31-M-12"}}']}},
    },
}


class StepInfoTests(TempHome):
    def test_step_size_uses_vertices_and_multiline_points(self):
        info = step_info.inspect(self.write("b.step", STEP))
        self.assertEqual(info["size_mm"], [20.0, 10.0, 5.0])
        self.assertEqual(info["products"], ["Test Block"])
        self.assertEqual(info["bodies"], 1)

    def test_step_inch_units(self):
        text = STEP.replace("DATA;", "DATA;\n#5 = ( CONVERSION_BASED_UNIT('INCH',#6) );")
        self.assertEqual(step_info.inspect(self.write("i.step", text))["size_mm"], [508.0, 254.0, 127.0])

    def test_binary_and_ascii_stl(self):
        tri = [((0, 0, 0), (4, 0, 0), (0, 3, 2))]
        self.assertEqual(step_info.inspect(self.write("m.stl", binary_stl(tri)))["size_mm"], [4.0, 3.0, 2.0])
        ascii_stl = "solid t\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 1 0 0\nvertex 0 2 0\nendloop\nendfacet\nendsolid"
        self.assertEqual(step_info.inspect(self.write("a.stl", ascii_stl))["size_mm"], [1.0, 2.0, 0.0])

    def test_not_a_step(self):
        with self.assertRaises(ValueError):
            step_info.inspect(self.write("x.step", "hello"))


class SourceTests(TempHome):
    def test_classify(self):
        cases = {
            "C2040": "lcsc", "c165948": "lcsc", "latest": "latest",
            "https://www.lcsc.com/product-detail/C2040.html": "lcsc",
            "https://jlcpcb.com/partdetail/foo-C165948": "lcsc",
            "https://grabcad.com/library/some-part-1": "portal",
            "https://www.traceparts.com/en/product/abc": "portal",
            "https://example.com/model.step": "url",
            "/tmp/part.step": "local", "Connector C2040 notes.step": "local",
        }
        for source, kind in cases.items():
            self.assertEqual(sources.classify(source), kind, source)

    def test_parse_easyeda(self):
        meta = sources.parse_easyeda_component(EASYEDA, "C165948")
        self.assertEqual(meta["mpn"], "TYPE-C-31-M-12")
        self.assertEqual(meta["manufacturer"], "Korean Hroparts Elec")
        self.assertEqual(meta["easyeda_model_uuid"], "abc123")
        self.assertEqual(meta["supplier_url"], "https://www.lcsc.com/product-detail/C165948.html")

    def test_parse_easyeda_without_model(self):
        payload = json.loads(json.dumps(EASYEDA))
        payload["result"]["packageDetail"]["dataStr"]["shape"] = ["TRACK~1"]
        with self.assertRaisesRegex(ValueError, "no 3D model"):
            sources.parse_easyeda_component(payload, "C1")
        with self.assertRaisesRegex(ValueError, "no component"):
            sources.parse_easyeda_component({"success": False}, "C1")

    def test_fetch_lcsc_downloads_step(self):
        responses = [(json.dumps(EASYEDA).encode(), "application/json"), (STEP.encode(), "application/octet-stream")]
        with patch.object(sources, "_get", side_effect=lambda *a, **k: responses.pop(0)) as get:
            got = sources.fetch("https://www.lcsc.com/product-detail/C165948.html", self.tmp)
        self.assertIn("C165948", get.call_args_list[0].args[0])
        self.assertTrue(get.call_args_list[1].args[0].endswith("/abc123"))
        self.assertEqual(got.path.name, "C165948.step")
        self.assertEqual(got.meta["lcsc"], "C165948")

    def test_fetch_lcsc_rejects_non_step(self):
        responses = [(json.dumps(EASYEDA).encode(), "application/json"), (b"<html>", "text/html")]
        with patch.object(sources, "_get", side_effect=lambda *a, **k: responses.pop(0)):
            with self.assertRaisesRegex(ValueError, "did not return a STEP"):
                sources.fetch("C165948", self.tmp)

    def test_html_url_goes_to_browser(self):
        with patch.object(sources, "_get", return_value=(b"<html>", "text/html; charset=utf-8")), \
                patch.object(sources.browser, "download", return_value=self.tmp / "x.zip") as dl:
            got = sources.fetch("https://example.com/part-page", self.tmp)
        self.assertEqual(got.path.name, "x.zip")
        dl.assert_called_once()

    def test_direct_file_url(self):
        with patch.object(sources, "_get", return_value=(STEP.encode(), "application/step")):
            got = sources.fetch("https://example.com/files/Bracket.step?dl=1", self.tmp)
        self.assertEqual(got.path.name, "Bracket.step")

    def test_local_and_missing(self):
        path = self.write("p.step", STEP)
        self.assertEqual(sources.fetch(f'"{path}"', self.tmp).path, path.resolve())
        with self.assertRaises(FileNotFoundError):
            sources.fetch(str(self.tmp / "nope.step"), self.tmp)


if __name__ == "__main__":
    unittest.main()
