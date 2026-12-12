"""Tests for Slice B: benchmark, CLI, SPEC presence.

Skip cleanly if the core ``resonance`` package is absent (it merges in
Slice A). No fabricated numbers are asserted anywhere: qualitative
claims only where CONTRACT.md guarantees them, plus accounting
invariants, plus a check that results.json values match a fresh run
of the real engine.
"""

import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _load_benchmark():
    path = ROOT / "bench" / "benchmark.py"
    spec = importlib.util.spec_from_file_location("resonance_benchmark", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bench = _load_benchmark()
CORE = bench.CORE_AVAILABLE

EXPECTED_PATTERNS = {
    "identical_burst",
    "opposing_pairs",
    "periodic_hot_key",
    "random_unique_keys",
    "mixed_zipf",
    "phase_misaligned_opposing",
}


class SpecAndCliShapeTest(unittest.TestCase):
    """Checks that hold whether or not the core package has merged."""

    def test_spec_exists_and_is_honest_about_scope(self):
        spec = (ROOT / "SPEC.md").read_text()
        self.assertIn("not an IETF document", spec)
        # The plain-language safety line CONTRACT.md requires.
        self.assertIn("GET against DELETE", spec)
        self.assertIn("phase manipulation", spec.lower())

    def test_cli_is_executable(self):
        cli = ROOT / "bin" / "resonance"
        self.assertTrue(cli.is_file())
        self.assertTrue(os.access(cli, os.X_OK), "bin/resonance must be executable")

    def test_cli_usage_errors_exit_1(self):
        cli = str(ROOT / "bin" / "resonance")
        for args in ([], ["bogus"], ["demo", "extra"]):
            proc = subprocess.run(
                [sys.executable, cli] + args, capture_output=True, text=True
            )
            self.assertEqual(proc.returncode, 1, args)
            self.assertIn("usage", proc.stderr.lower())

    def test_missing_core_exits_2_and_writes_nothing(self):
        # Copy bench/ + bin/ into a bare tree with no resonance package:
        # both entry points must exit 2 and create no results file,
        # regardless of whether the core exists in this repo yet.
        with tempfile.TemporaryDirectory() as tmp:
            tmp = pathlib.Path(tmp)
            (tmp / "bench").mkdir()
            (tmp / "bin").mkdir()
            shutil.copy(ROOT / "bench" / "benchmark.py", tmp / "bench" / "benchmark.py")
            shutil.copy(ROOT / "bin" / "resonance", tmp / "bin" / "resonance")
            for argv in (
                [sys.executable, str(tmp / "bench" / "benchmark.py")],
                [sys.executable, str(tmp / "bin" / "resonance"), "bench"],
                [sys.executable, str(tmp / "bin" / "resonance"), "demo"],
            ):
                proc = subprocess.run(argv, capture_output=True, text=True, cwd=tmp)
                self.assertEqual(proc.returncode, 2, argv)
                self.assertIn("resonance", proc.stderr)
            self.assertFalse((tmp / "bench" / "results.json").exists())
            self.assertEqual(
                sorted(
                    p.name
                    for p in (tmp / "bench").iterdir()
                    if p.name != "__pycache__"
                ),
                ["benchmark.py"],
            )


@unittest.skipUnless(CORE, "core resonance package absent (Slice A not merged)")
class BenchmarkTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.results = bench.run_benchmark()
        cls.patterns = cls.results["patterns"]

    def modes(self, pattern):
        return self.patterns[pattern]["modes"]

    def test_six_contract_patterns_present(self):
        self.assertEqual(set(self.patterns), EXPECTED_PATTERNS)
        for pattern in self.patterns.values():
            self.assertEqual(set(pattern["modes"]), {"naive", "coalesce", "resonance"})

    def test_traces_are_deterministic_and_seeded(self):
        first = [(t.name, t.requests, t.horizon) for t in bench.build_traces(7)]
        second = [(t.name, t.requests, t.horizon) for t in bench.build_traces(7)]
        self.assertEqual(first, second)
        other_seed = [(t.name, t.requests) for t in bench.build_traces(8)]
        self.assertNotEqual(
            [req for _, req, _ in first], [req for _, req in other_seed]
        )

    def test_results_are_deterministic(self):
        self.assertEqual(bench.run_benchmark(), self.results)

    def test_accounting_invariant_everywhere(self):
        for name, pattern in self.patterns.items():
            for mode, m in pattern["modes"].items():
                with self.subTest(pattern=name, mode=mode):
                    self.assertEqual(m["requests"], pattern["requests"])
                    self.assertEqual(m["served"] + m["cancelled"], m["requests"])
                    self.assertLessEqual(m["cache_hits"], m["served"])
                    self.assertGreaterEqual(m["mean_latency_ticks"], 0.0)
                    self.assertGreaterEqual(m["max_latency_ticks"], 0)

    def test_naive_baseline_is_exact(self):
        for name, pattern in self.patterns.items():
            with self.subTest(pattern=name):
                naive = pattern["modes"]["naive"]
                self.assertEqual(naive["upstream"], naive["requests"])
                self.assertEqual(naive["served"], naive["requests"])
                self.assertEqual(naive["cancelled"], 0)
                self.assertEqual(naive["cache_hits"], 0)
                self.assertEqual(naive["mean_latency_ticks"], 0.0)
                self.assertEqual(naive["max_latency_ticks"], 0)

    def test_identical_burst_amplifies(self):
        modes = self.modes("identical_burst")
        self.assertLess(modes["coalesce"]["upstream"], modes["naive"]["upstream"])
        self.assertLess(modes["resonance"]["upstream"], modes["naive"]["upstream"])
        self.assertEqual(modes["resonance"]["served"], modes["resonance"]["requests"])
        self.assertEqual(modes["resonance"]["cancelled"], 0)

    def test_opposing_pairs_cancel_fully_in_resonance_only(self):
        modes = self.modes("opposing_pairs")
        # Balanced in-phase pairs: net zero, zero upstream (CONTRACT).
        self.assertEqual(modes["resonance"]["upstream"], 0)
        self.assertEqual(
            modes["resonance"]["cancelled"], modes["resonance"]["requests"]
        )
        # Coalesce never lets polarities interact.
        self.assertEqual(modes["coalesce"]["cancelled"], 0)
        self.assertEqual(modes["coalesce"]["upstream"], modes["coalesce"]["requests"])

    def test_periodic_hot_key_forms_standing_wave(self):
        modes = self.modes("periodic_hot_key")
        self.assertGreater(modes["resonance"]["cache_hits"], 0)
        self.assertLess(modes["resonance"]["upstream"], modes["coalesce"]["upstream"])
        self.assertEqual(modes["coalesce"]["cache_hits"], 0)

    def test_random_unique_keys_no_benefit_latency_cost(self):
        # The published loss: nothing to coalesce/cancel/cache, and the
        # coherence window shows up as latency naive does not pay.
        modes = self.modes("random_unique_keys")
        for mode in ("coalesce", "resonance"):
            self.assertEqual(modes[mode]["upstream"], modes[mode]["requests"])
            self.assertEqual(modes[mode]["cancelled"], 0)
            self.assertEqual(modes[mode]["cache_hits"], 0)
            self.assertGreater(
                modes[mode]["mean_latency_ticks"], modes["naive"]["mean_latency_ticks"]
            )

    def test_phase_misaligned_opposing_never_cancels(self):
        # The published boundary: outside the window, no cancellation
        # in any mode, every request goes upstream.
        modes = self.modes("phase_misaligned_opposing")
        for mode, m in modes.items():
            with self.subTest(mode=mode):
                self.assertEqual(m["cancelled"], 0)
                self.assertEqual(m["upstream"], m["requests"])
        self.assertGreater(
            modes["resonance"]["mean_latency_ticks"],
            modes["naive"]["mean_latency_ticks"],
        )

    def test_mixed_zipf_invariants_only(self):
        # No ordering claim asserted here: refresh traffic could in
        # principle outweigh savings, and the benchmark publishes
        # whatever the engine actually does.
        modes = self.modes("mixed_zipf")
        self.assertEqual(modes["naive"]["cancelled"], 0)
        self.assertGreaterEqual(modes["resonance"]["cancelled"], 0)

    def test_main_writes_results_matching_fresh_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp) / "results.json"
            self.assertEqual(bench.main(["--out", str(out)]), 0)
            written = json.loads(out.read_text())
        self.assertEqual(written, bench.run_benchmark())
        self.assertEqual(written["seed"], bench.DEFAULT_SEED)
        self.assertEqual(written["engine_params"], bench.ENGINE_PARAMS)

    def test_table_lists_every_pattern_and_mode(self):
        table = bench.format_table(self.results)
        for name in EXPECTED_PATTERNS:
            self.assertIn(name, table)
        for mode in ("naive", "coalesce", "resonance"):
            self.assertIn(mode, table)

    def test_cli_demo_and_bench_exit_0(self):
        cli = str(ROOT / "bin" / "resonance")
        demo = subprocess.run([cli, "demo"], capture_output=True, text=True)
        self.assertEqual(demo.returncode, 0, demo.stderr)
        self.assertIn("upstream", demo.stdout)
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp) / "results.json"
            proc = subprocess.run(
                [cli, "bench", "--out", str(out)], capture_output=True, text=True
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(out.is_file())
            self.assertIn("identical_burst", proc.stdout)


if __name__ == "__main__":
    unittest.main()
