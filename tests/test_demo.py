"""Static checks for the Slice C demo (no browser needed).

The demo is an honestly labelled in-browser simulation with zero
external resources; these tests pin that contract down.
"""

import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
WEB = ROOT / "web"


def read(name):
    return (WEB / name).read_text(encoding="utf-8")


class DemoFilesTest(unittest.TestCase):
    def test_demo_files_exist(self):
        for name in ("index.html", "resonance.js", "style.css"):
            self.assertTrue((WEB / name).is_file(), f"web/{name} missing")

    def test_root_redirects_to_web(self):
        root_index = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn("web/", root_index)

    def test_page_loads_only_local_assets(self):
        html = read("index.html")
        self.assertIn('href="style.css"', html)
        self.assertIn('src="resonance.js"', html)


class NoExternalResourcesTest(unittest.TestCase):
    def test_no_external_urls_anywhere_in_web(self):
        for name in ("index.html", "resonance.js", "style.css"):
            text = read(name)
            self.assertNotIn("http://", text, name)
            self.assertNotIn("https://", text, name)
            # Protocol-relative or absolute src/href/@import targets.
            self.assertIsNone(
                re.search(r'(?:src|href)\s*=\s*["\']//', text), name
            )
            self.assertIsNone(re.search(r"@import", text), name)
            self.assertIsNone(re.search(r"url\(\s*['\"]?//", text), name)

    def test_no_network_calls_in_script(self):
        js = read("resonance.js")
        for token in ("fetch(", "XMLHttpRequest", "WebSocket", "sendBeacon"):
            self.assertNotIn(token, js)


class HonestLabellingTest(unittest.TestCase):
    def test_simulation_label_present(self):
        html = read("index.html").lower()
        self.assertIn("in-browser simulation", html)
        self.assertIn("no network requests", html)
        self.assertIn("metaphor", html)

    def test_cancellation_safety_caveat_present(self):
        html = read("index.html")
        self.assertIn("subscribe/unsubscribe", html)
        self.assertIn("GET against a DELETE", html)

    def test_loading_state_first(self):
        html = read("index.html")
        self.assertIn('id="loading"', html)
        self.assertIn("Loading the Resonance Protocol demo", html)
        # App starts hidden; script reveals it after wiring up.
        self.assertIn('<main id="app" hidden>', html)


class WaveControlsTest(unittest.TestCase):
    def test_phase_controls_present(self):
        html = read("index.html")
        self.assertIn('id="phase-slider"', html)
        self.assertIn('type="range"', html)
        self.assertIn('id="preset-in-phase"', html)
        self.assertIn('id="preset-anti-phase"', html)
        self.assertIn("In phase", html)
        self.assertIn("Anti-phase", html)

    def test_canvas_and_summed_readout_present(self):
        html = read("index.html")
        self.assertIn('id="wave-canvas"', html)
        self.assertIn('id="summed-amplitude"', html)
        self.assertIn('id="interference-status"', html)

    def test_summed_amplitude_math_in_script(self):
        js = read("resonance.js")
        # 2*cos(phi/2): 2.00 in phase, 0.00 anti-phase.
        self.assertIn("2 * Math.cos", js)
        self.assertIn("constructive interference", js)
        self.assertIn("destructive interference", js)


class RequestStreamTest(unittest.TestCase):
    def test_stream_controls_and_counters_present(self):
        html = read("index.html")
        for element_id in (
            "send-burst",
            "send-opposing",
            "send-unique",
            "toggle-periodic",
            "step-tick",
            "toggle-auto",
            "flush-pending",
            "reset-sim",
            "counter-upstream",
            "counter-naive",
            "counter-cancelled",
            "counter-coalesced",
            "counter-cache-hits",
            "standing-list",
            "event-log",
        ):
            self.assertIn(f'id="{element_id}"', html, element_id)

    def test_core_rules_mirrored_in_script(self):
        js = read("resonance.js")
        self.assertIn("COHERENCE_WINDOW = 3", js)
        self.assertIn("THRESHOLD = 4", js)
        self.assertIn("BASE_TTL = 10", js)
        self.assertIn("MAX_TTL = 60", js)
        self.assertIn("standing wave", js.lower())


class AccessibilityTest(unittest.TestCase):
    def test_status_in_words_not_colour_alone(self):
        html = read("index.html")
        self.assertIn('role="status"', html)
        self.assertIn("solid thin line", html)
        self.assertIn("dashed thin line", html)
        self.assertIn("thick line", html)

    def test_reduced_motion_and_keyboard_support(self):
        js = read("resonance.js")
        css = read("style.css")
        html = read("index.html")
        self.assertIn("prefers-reduced-motion", js)
        self.assertIn("prefers-reduced-motion", css)
        self.assertIn("ArrowRight", js)
        self.assertIn("ArrowLeft", js)
        self.assertIn('tabindex="0"', html)  # canvas keyboard focus


if __name__ == "__main__":
    unittest.main()
