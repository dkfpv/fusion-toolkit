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

    def test_step_size_includes_round_edges(self):
        # A pin: two circular edges (r = 0.9) 10 mm apart, each with a single vertex on it, plus an
        # arc of a big circle between existing vertices, which must not count as a whole circle.
        pin = STEP.split("DATA;")[0] + """DATA;
#1 = CARTESIAN_POINT('',(0.0,0.0,0.0));
#2 = CARTESIAN_POINT('',(0.0,0.0,10.0));
#3 = CARTESIAN_POINT('',(0.9,0.0,0.0));
#4 = CARTESIAN_POINT('',(0.9,0.0,10.0));
#5 = DIRECTION('',(0.0,0.0,1.0));
#6 = DIRECTION('',(1.0,0.0,0.0));
#7 = AXIS2_PLACEMENT_3D('',#1,#5,#6);
#8 = AXIS2_PLACEMENT_3D('',#2,#5,#6);
#9 = CIRCLE('',#7,0.9);
#10 = CIRCLE('',#8,0.9);
#11 = VERTEX_POINT('',#3);
#12 = VERTEX_POINT('',#4);
#13 = EDGE_CURVE('',#11,#11,#9,.T.);
#14 = EDGE_CURVE('',#12,#12,#10,.T.);
#15 = CARTESIAN_POINT('',(0.0,0.0,5.0));
#16 = AXIS2_PLACEMENT_3D('',#15,#5,#6);
#17 = CIRCLE('',#16,50.0);
#18 = EDGE_CURVE('',#11,#12,#17,.T.);
ENDSEC;
END-ISO-10303-21;
"""
        self.assertEqual(step_info.inspect(self.write("pin.step", pin))["size_mm"], [1.8, 1.8, 10.0])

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

    def test_portal_parts_are_named_after_their_page(self):
        meta = sources.portal_meta("https://grabcad.com/library/mecanum-1", "grabcad", "  Mecanum wheel\n shaft ")
        self.assertEqual((meta["name"], meta["supplier"]), ("Mecanum wheel shaft", "GrabCAD"))
        meta = sources.portal_meta("https://www.traceparts.com/en/product/x?CatalogPath=A&PartNumber=P70-2200045",
                                   "traceparts", "Individual Spring Loaded Contact / Pogo Pin, SMT")
        self.assertEqual((meta["name"], meta["mpn"], meta["supplier"]), ("P70-2200045", "P70-2200045", "TraceParts"))
        self.assertEqual(meta["description"], "Individual Spring Loaded Contact / Pogo Pin, SMT")
        self.assertNotIn("name", sources.portal_meta("https://grabcad.com/library/x", "grabcad", None))

    def test_lcsc_code_takes_the_part_number_at_the_end_of_a_link(self):
        url = "https://www.lcsc.com/product-detail/Capacitors_Samsung-CL05B104KO5NNNC-C0402_C1525.html"
        self.assertEqual(sources.lcsc_code(url), "C1525")
        self.assertEqual(sources.lcsc_code("c2040"), "C2040")

    def test_manufacturer_drops_easyeda_chinese_suffix(self):
        data = json.loads(json.dumps(EASYEDA))
        data["result"]["dataStr"]["head"]["c_para"]["Manufacturer"] = "SAMSUNG(三星)"
        self.assertEqual(sources.parse_easyeda_component(data, "C1")["manufacturer"], "SAMSUNG")
        data["result"]["dataStr"]["head"]["c_para"]["Manufacturer"] = "Raspberry Pi(树莓派)"
        self.assertEqual(sources.parse_easyeda_component(data, "C1")["manufacturer"], "Raspberry Pi")
        data["result"]["dataStr"]["head"]["c_para"]["Manufacturer"] = "TE Connectivity (AMP)"
        self.assertEqual(sources.parse_easyeda_component(data, "C1")["manufacturer"], "TE Connectivity (AMP)")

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


class FakePage:
    """A download-browser tab: a scripted URL per step and a click that may drop a file."""

    def __init__(self, test, urls, on_click):
        self.test, self.urls, self.on_click = test, list(urls), on_click
        self.url, self.navigated, self.clicks = self.urls[0], [], 0

    def evaluate(self, expr):
        if "sign ?in|log ?in" in expr:
            return getattr(self, "signed_out", False)
        if "querySelector('h1')" in expr:
            self.titles = getattr(self, "titles", 0) + 1
            return "Pogo pin"
        if expr == "location.href":
            if self.urls:
                self.url = self.urls.pop(0)
            return self.url
        self.clicks += 1
        return self.on_click(self)

    def call(self, method, params=None):
        if method == "Page.navigate":
            self.navigated.append(params["url"])
            self.url = params["url"]
            if params["url"] == DriveDownloadTests.URL:
                self.signed_out = False
        return {}


class DriveDownloadTests(TempHome):
    URL = "https://www.traceparts.com/en/product/pogo?CatalogPath=X&Product=1"
    SIGN_IN = "https://www.traceparts.com/en/sign-in"

    def run_drive(self, page, timeout=60, sign_in=None):
        from fusion_parts import browser, downloads
        dest = self.tmp / "dl"
        dest.mkdir()
        self.dest = dest
        now = [0.0]
        messages = []

        def sleep(s):
            now[0] += s
        self.info = {}
        found = browser.drive_download(page, self.URL, downloads.snapshot([dest]), timeout, messages.append, info=self.info,
                                       sleep=sleep, clock=lambda: now[0], poll_s=1, retry_s=2,
                                       sign_in=sign_in)
        return found, messages

    def drop(self, page):
        (self.dest / "pogo.stp").write_text(STEP)
        return {"clicked": True}

    def test_selects_step_then_clicks(self):
        steps = iter([{"clicked": False, "selected": "STEP AP214"}])
        page = FakePage(self, [self.URL], lambda p: next(steps, None) or self.drop(p))
        found, messages = self.run_drive(page)
        self.assertEqual(found.name, "pogo.stp")
        self.assertEqual(page.clicks, 2)
        self.assertEqual(page.titles, 1, "the page title is read once, before the first click")
        self.assertIn("Chose STEP AP214…", messages)

    def test_traceparts_request_then_waits_for_the_prepared_file(self):
        # Request once, wait while TraceParts prepares the file, then click its "My activity" link.
        steps = iter([{"clicked": False, "requested": True}, {"clicked": False, "waiting": "preparing"},
                      {"clicked": False, "waiting": "preparing"}, {"clicked": False, "waiting": "preparing"},
                      {"clicked": False, "waiting": "preparing"}])
        page = FakePage(self, [self.URL], lambda p: next(steps, None) or self.drop(p))
        found, messages = self.run_drive(page)
        self.assertEqual(found.name, "pogo.stp")
        self.assertIn("TraceParts is preparing the file…", messages)
        self.assertFalse(any("Couldn't find" in m for m in messages), "waiting is not a missing button")

    def test_captcha_brings_the_window_forward_and_waits_for_the_user(self):
        steps = iter([{"clicked": False, "captcha": True}] * 5 + [{"clicked": False, "requested": True}])
        page = FakePage(self, [self.URL], lambda p: next(steps, None) or self.drop(p))
        calls = []
        page_call = page.call
        page.call = lambda method, params=None: calls.append(method) or page_call(method, params)
        found, messages = self.run_drive(page, timeout=20)
        self.assertEqual(found.name, "pogo.stp")
        self.assertEqual(sum("captcha" in m for m in messages), 1, "asked once while the captcha is up")
        self.assertTrue(messages[0].startswith("TraceParts is asking for a captcha. Solve it in the download window"))
        self.assertIn("Page.bringToFront", calls)
        self.assertFalse(any("Couldn't find" in m for m in messages))

    def test_locked_format_stops_at_once_instead_of_waiting(self):
        page = FakePage(self, [self.URL], lambda p: {"clicked": False, "locked": "STEP AP214",
                                                     "why": "CAD format available in the PRO plan"})
        with self.assertRaisesRegex(PermissionError, r"only available on a paid TraceParts plan.*locked for your account "
                                                     r"\(.CAD format available in the PRO plan.\)"):
            self.run_drive(page, timeout=600)
        self.assertEqual(page.clicks, 1)

    def test_used_up_download_limit_stops_at_once(self):
        text = "6 / 6 CAD downloads from limited catalogs 0 remaining Download limit renews every 24 hours"
        page = FakePage(self, [self.URL], lambda p: {"clicked": False, "limit": text})
        with self.assertRaisesRegex(PermissionError, r"used up your free TraceParts downloads for now \(.6 / 6 CAD downloads.*renews"):
            self.run_drive(page, timeout=600)

    def test_unsolved_captcha_times_out_with_its_own_message(self):
        page = FakePage(self, [self.URL], lambda p: {"clicked": False, "captcha": True})
        with self.assertRaisesRegex(TimeoutError, r"captcha was not solved \(waited 30\d s\)"):
            self.run_drive(page, timeout=60)

    def test_sign_in_pauses_then_returns_to_the_part_and_clicks(self):
        sign_in = "https://www.traceparts.com/en/sign-in?ReturnUrl=x"
        # Clicking while signed out lands on the sign-in page; after signing in the site shows its home page.
        page = FakePage(self, [self.URL, sign_in, sign_in, "https://www.traceparts.com/en"],
                        lambda p: self.drop(p) if p.navigated else {"clicked": True})
        found, messages = self.run_drive(page, timeout=600)
        self.assertEqual(found.name, "pogo.stp")
        self.assertEqual(page.navigated, [self.URL])
        self.assertTrue(any("Sign in to TraceParts" in m for m in messages))
        self.assertEqual(sum("Sign in to" in m for m in messages), 1, "the sign-in hint is shown once")

    def test_signed_in_user_downloads_without_seeing_a_sign_in_page(self):
        page = FakePage(self, [self.URL], lambda p: self.drop(p))
        found, messages = self.run_drive(page, sign_in=self.SIGN_IN)
        self.assertEqual(page.navigated, [])
        self.assertFalse(any("Sign in" in m for m in messages))
        self.assertEqual(found.name, "pogo.stp")

    def test_signed_out_user_is_sent_to_sign_in_before_the_download(self):
        page = FakePage(self, [self.URL, self.SIGN_IN, self.SIGN_IN, "https://www.traceparts.com/en"],
                        lambda p: self.drop(p))
        page.signed_out = True  # the part page shows a "Sign in" button
        found, messages = self.run_drive(page, sign_in=self.SIGN_IN, timeout=600)
        self.assertEqual(page.navigated, [self.SIGN_IN, self.URL])
        self.assertTrue(messages[0].startswith("Sign in to TraceParts"))
        self.assertIn("Signed in. Opening the part page…", messages)
        self.assertEqual(page.clicks, 1, "nothing is clicked while signed out")
        self.assertEqual(found.name, "pogo.stp")

    def test_login_url_returns_to_the_part_where_supported(self):
        from fusion_parts import browser
        self.assertEqual(browser.login_url("https://grabcad.com/library/x-1"), "https://grabcad.com/login")
        self.assertEqual(browser.login_url("https://www.traceparts.com/en/product/x?A=1"),
                         "https://www.traceparts.com/en/sign-in?ReturnUrl=https%3A%2F%2Fwww.traceparts.com%2Fen%2Fproduct%2Fx%3FA%3D1")
        self.assertIsNone(browser.login_url("https://example.com/a.step"))

    def test_times_out_with_advice(self):
        page = FakePage(self, [self.URL], lambda p: {"clicked": False})
        with self.assertRaisesRegex(TimeoutError, "Finish the download"):
            self.run_drive(page, timeout=20)
        self.assertGreater(page.clicks, 3)

    def test_timeout_on_the_sign_in_page_says_so(self):
        page = FakePage(self, ["https://www.traceparts.com/en/sign-in"], lambda p: {"clicked": False})
        with self.assertRaisesRegex(TimeoutError, r"not signed in to TraceParts yet \(waited 30\d s\)"):
            self.run_drive(page, timeout=180, sign_in=self.SIGN_IN)
        self.assertEqual(page.clicks, 0)

    def test_closed_download_tab_is_explained(self):
        from fusion_parts import browser

        class Closing(FakePage):
            def evaluate(self, expr):
                raise ConnectionError("DevTools connection closed")
        page = Closing(self, [self.URL], lambda p: None)
        with patch.object(browser, "ensure_browser"), patch.object(browser, "_open_tab", return_value="ws://x"), \
                patch.object(browser, "_CDP", return_value=page), patch.object(browser, "find_chrome", return_value="/chrome"):
            page.close = lambda: None
            with self.assertRaisesRegex(RuntimeError, "download window or its tab was closed"):
                browser.download(self.URL, self.tmp / "dl", mode="auto", timeout_s=30)

    def test_sign_in_detection(self):
        from fusion_parts import browser
        for url in ("https://grabcad.com/login", "https://www.traceparts.com/en/sign-in?ReturnUrl=a",
                    "https://www.snapeda.com/account/login/"):
            self.assertTrue(browser.is_sign_in_page(url), url)
        for url in (self.URL, "https://grabcad.com/library/login-panel-1", "https://grabcad.com/library"):
            self.assertFalse(browser.is_sign_in_page(url), url)
