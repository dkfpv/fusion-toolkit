import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PANELS = [REPO / "addins/FusionPartsLibrary/panel.html", REPO / "addins/KiCadFusionSync/sync-panel.html"]
ADDINS = [REPO / "addins/FusionPartsLibrary/FusionPartsLibrary.py", REPO / "addins/KiCadFusionSync/KiCadFusionSync.py"]


def parts(path):
    html = path.read_text()
    css = html[html.index("<style>") + 7:html.index("</style>")]
    start = css.index("/* Colours follow Fusion's theme")
    end = css.index("}", css.rindex(":root[data-theme=")) + 1  # the last theme rule closes the block
    theme_css, rest = css[start:end], css[:start] + css[end:]
    theme_js = re.search(r"<script>\s*/\* Follow Fusion's light/dark theme.*?</script>", html, re.S).group(0)
    return theme_css, rest, theme_js


class PanelThemeTests(unittest.TestCase):
    def test_both_panels_share_the_same_theme(self):
        (css_a, _, js_a), (css_b, _, js_b) = (parts(p) for p in PANELS)
        self.assertEqual(css_a, css_b, "keep the theme colours identical in both panels")
        self.assertEqual(js_a, js_b, "keep the theme script identical in both panels")

    def test_every_theme_defines_the_same_colours(self):
        css, _, _ = parts(PANELS[0])
        light = set(re.findall(r"(--[\w-]+):", css.split("}")[0]))
        dark = set()
        for block in re.findall(r":root\[data-theme=[^{]*\{([^}]*)\}", css):
            dark |= set(re.findall(r"(--[\w-]+):", block))
        self.assertEqual(light, dark, "a colour missing from the dark sets would stay light in dark mode")

    def test_no_hard_coded_colours_outside_the_theme(self):
        for panel in PANELS:
            _, rest, _ = parts(panel)
            self.assertEqual(re.findall(r"#[0-9a-fA-F]{3,6}\b|\bwhite\b(?!-space)|rgb\(", rest), [], panel.name)
            for var in set(re.findall(r"var\((--[\w-]+)\)", rest)):
                self.assertIn(var + ":", parts(panel)[0], f"{panel.name} uses undefined {var}")

    def test_addins_send_fusions_theme(self):
        for addin in ADDINS:
            source = addin.read_text()
            self.assertIn("activeUserInterfaceTheme", source, addin.name)
            self.assertIn("?theme=", source, addin.name)
            self.assertRegex(source, r"theme=_ui_theme\(\)", addin.name)
            self.assertRegex(source, r"action ?== ?['\"]theme['\"]", addin.name)


if __name__ == "__main__":
    unittest.main()
