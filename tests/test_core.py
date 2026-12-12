import dataclasses
import random
import unittest

import resonance
from resonance import EngineStats, ResonanceEngine, TickResult, WaveRequest


def req(key="k", polarity=1, tick=0, amplitude=1.0):
    return WaveRequest(key, polarity, tick, amplitude)


def burst(key, polarity, tick, n, amplitude=1.0):
    return [req(key, polarity, tick, amplitude) for _ in range(n)]


class ValidationTest(unittest.TestCase):
    def test_wave_request_defaults_and_frozen(self):
        r = WaveRequest("k", 1, 0)
        self.assertEqual(r.amplitude, 1.0)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            r.key = "other"

    def test_wave_request_violations(self):
        bad = [
            ("", 1, 0, 1.0), (None, 1, 0, 1.0), (7, 1, 0, 1.0),
            ("k", 0, 0, 1.0), ("k", 2, 0, 1.0), ("k", -2, 0, 1.0),
            ("k", 1.0, 0, 1.0), ("k", True, 0, 1.0),
            ("k", 1, -1, 1.0), ("k", 1, 0.5, 1.0), ("k", 1, True, 1.0),
            ("k", 1, 0, 0.0), ("k", 1, 0, -1.0),
            ("k", 1, 0, float("nan")), ("k", 1, 0, float("inf")),
            ("k", 1, 0, "big"), ("k", 1, 0, True),
        ]
        for args in bad:
            with self.subTest(args=args):
                with self.assertRaises(ValueError):
                    WaveRequest(*args)

    def test_engine_param_violations(self):
        bad = [
            {"mode": "quantum"}, {"mode": ""}, {"mode": None},
            {"coherence_window": -1}, {"coherence_window": 1.5},
            {"coherence_window": True},
            {"resonance_threshold": 0}, {"resonance_threshold": -1},
            {"resonance_threshold": float("inf")},
            {"base_ttl": 0}, {"base_ttl": -5}, {"base_ttl": 10, "max_ttl": 9},
            {"base_ttl": 1.5}, {"max_ttl": "60"},
        ]
        for kwargs in bad:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    ResonanceEngine(**kwargs)

    def test_engine_param_boundaries_ok(self):
        ResonanceEngine(mode="naive", coherence_window=0,
                        resonance_threshold=0.5, base_ttl=1, max_ttl=1)
        ResonanceEngine(mode="coalesce")
        ResonanceEngine(mode="resonance")

    def test_exports(self):
        self.assertEqual(sorted(resonance.__all__),
                         ["EngineStats", "ResonanceEngine", "TickResult",
                          "WaveRequest"])

    def test_tick_monotonic_and_request_tick_match(self):
        e = ResonanceEngine(mode="naive")
        e.process_tick(2, [req(tick=2)])
        e.process_tick(2, [])  # equal is fine
        with self.assertRaises(ValueError):
            e.process_tick(1, [])
        with self.assertRaises(ValueError):
            e.flush(1)
        with self.assertRaises(ValueError):
            e.process_tick(3, [req(tick=2)])
        with self.assertRaises(ValueError):
            e.process_tick(-1, [])
        with self.assertRaises(TypeError):
            e.process_tick(3, ["not-a-request"])

    def test_failed_process_tick_does_not_mutate(self):
        e = ResonanceEngine()
        e.process_tick(0, [req(tick=0)])
        before = e.stats
        with self.assertRaises(ValueError):
            e.process_tick(5, [req(tick=4)])
        self.assertEqual(e.stats, before)
        # last tick was not advanced by the failed call
        result = e.process_tick(3, [])
        self.assertEqual(result.served, 1)  # pending flushed at window


class NaiveTest(unittest.TestCase):
    def test_everything_upstream_immediately(self):
        e = ResonanceEngine(mode="naive")
        r = e.process_tick(0, burst("k", 1, 0, 3) + burst("k", -1, 0, 2))
        self.assertEqual((r.upstream, r.served, r.cancelled), (5, 5, 0))
        self.assertEqual((r.cache_hits, r.coalesced), (0, 0))
        self.assertEqual(r.standing_keys, ())
        s = e.stats
        self.assertEqual((s.requests, s.upstream, s.served), (5, 5, 5))
        self.assertEqual(s.total_latency_ticks, 0)
        self.assertEqual(s.max_latency_ticks, 0)
        self.assertEqual(s.mean_latency_ticks, 0.0)

    def test_naive_flush_is_empty(self):
        e = ResonanceEngine(mode="naive")
        e.process_tick(0, [req()])
        r = e.flush(4)
        self.assertEqual((r.upstream, r.served, r.cancelled), (0, 0, 0))


class CoalesceTest(unittest.TestCase):
    def test_window_coalescing_and_boundary_arrival(self):
        e = ResonanceEngine(mode="coalesce", coherence_window=3,
                            resonance_threshold=100)
        self.assertEqual(e.process_tick(0, burst("k", 1, 0, 2)).upstream, 0)
        e.process_tick(1, [req(tick=1)])
        self.assertEqual(e.process_tick(2, []).served, 0)
        # tick 3: entry from tick 0 is due (3-0>=3) and flushes before
        # the new arrival, which starts a fresh entry.
        r = e.process_tick(3, [req(tick=3)])
        self.assertEqual((r.upstream, r.served, r.coalesced), (1, 3, 2))
        r = e.flush(3)
        self.assertEqual((r.upstream, r.served, r.coalesced), (1, 1, 0))
        s = e.stats
        self.assertEqual((s.requests, s.served, s.cancelled), (4, 4, 0))
        self.assertEqual(s.total_latency_ticks, 3 + 3 + 2)
        self.assertEqual(s.max_latency_ticks, 3)

    def test_early_flush_at_threshold_count(self):
        e = ResonanceEngine(mode="coalesce", coherence_window=10,
                            resonance_threshold=4)
        r = e.process_tick(0, burst("k", 1, 0, 4))
        self.assertEqual((r.upstream, r.served, r.coalesced), (1, 4, 3))
        r = e.process_tick(1, burst("k", 1, 1, 3))
        self.assertEqual((r.upstream, r.served), (0, 0))
        r = e.flush(1)
        self.assertEqual((r.upstream, r.served, r.coalesced), (1, 3, 2))

    def test_early_flush_counts_requests_not_amplitude(self):
        # Contract: coalesce early-flushes when the *count* reaches the
        # threshold (resonance mode uses net amplitude magnitude).
        e = ResonanceEngine(mode="coalesce", coherence_window=10,
                            resonance_threshold=4)
        r = e.process_tick(0, burst("k", 1, 0, 2, amplitude=10.0))
        self.assertEqual(r.upstream, 0)
        self.assertEqual(e.flush(0).upstream, 1)

    def test_opposing_polarities_never_interact(self):
        e = ResonanceEngine(mode="coalesce", coherence_window=2,
                            resonance_threshold=100)
        e.process_tick(0, burst("k", 1, 0, 2) + burst("k", -1, 0, 2))
        r = e.process_tick(2, [])
        self.assertEqual((r.upstream, r.served, r.cancelled), (2, 4, 0))
        self.assertEqual(r.coalesced, 2)

    def test_different_keys_do_not_coalesce(self):
        e = ResonanceEngine(mode="coalesce", coherence_window=0)
        r = e.process_tick(0, [req("a"), req("b"), req("a")])
        self.assertEqual((r.upstream, r.served, r.coalesced), (2, 3, 1))

    def test_no_cache_in_coalesce_mode(self):
        e = ResonanceEngine(mode="coalesce", resonance_threshold=2)
        e.process_tick(0, burst("k", 1, 0, 5))
        r = e.process_tick(1, [req(tick=1)])
        self.assertEqual(r.cache_hits, 0)
        self.assertEqual(r.standing_keys, ())
        self.assertEqual(e.standing_keys(1), ())


class CancellationTest(unittest.TestCase):
    def test_full_cancellation_net_zero_no_upstream(self):
        e = ResonanceEngine(coherence_window=3, resonance_threshold=100)
        e.process_tick(0, burst("k", 1, 0, 3) + burst("k", -1, 0, 3))
        self.assertEqual(e.process_tick(1, []).cancelled, 0)
        r = e.process_tick(3, [])
        self.assertEqual((r.upstream, r.served, r.cancelled), (0, 0, 6))
        self.assertEqual(r.coalesced, 0)
        s = e.stats
        self.assertEqual(s.total_latency_ticks, 18)
        self.assertEqual(s.max_latency_ticks, 3)
        self.assertEqual(s.mean_latency_ticks, 3.0)

    def test_partial_cancellation_net_goes_upstream_once(self):
        e = ResonanceEngine(coherence_window=2, resonance_threshold=100)
        e.process_tick(0, burst("k", 1, 0, 5) + burst("k", -1, 0, 2))
        r = e.process_tick(2, [])
        self.assertEqual((r.upstream, r.served, r.cancelled), (1, 3, 4))
        self.assertEqual(r.coalesced, 2)  # 3 served shared 1 upstream
        self.assertEqual(e.stats.total_latency_ticks, 14)

    def test_net_negative_serves_negative_waiters(self):
        e = ResonanceEngine()
        e.process_tick(0, burst("k", 1, 0, 1) + burst("k", -1, 0, 3))
        r = e.flush(0)
        self.assertEqual((r.upstream, r.served, r.cancelled), (1, 2, 2))
        self.assertEqual(r.coalesced, 1)
        self.assertEqual(r.standing_keys, ())

    def test_partially_cancelled_waiter_is_served(self):
        e = ResonanceEngine()
        e.process_tick(0, [req("k", 1, 0, 3.0)] + burst("k", -1, 0, 2))
        r = e.flush(0)
        self.assertEqual((r.upstream, r.served, r.cancelled), (1, 1, 2))
        self.assertEqual(r.coalesced, 0)

    def test_fractional_amplitudes_cancel_exactly(self):
        e = ResonanceEngine()
        e.process_tick(0, burst("k", 1, 0, 2, amplitude=0.5)
                       + [req("k", -1, 0, 1.0)])
        r = e.flush(0)
        self.assertEqual((r.upstream, r.served, r.cancelled), (0, 0, 3))

    def test_opposing_within_window_across_ticks_cancels(self):
        e = ResonanceEngine(coherence_window=3, resonance_threshold=100)
        e.process_tick(0, burst("k", 1, 0, 2))
        e.process_tick(2, burst("k", -1, 2, 2))
        r = e.process_tick(3, [])
        self.assertEqual((r.upstream, r.served, r.cancelled), (0, 0, 4))
        self.assertEqual(e.stats.total_latency_ticks, 3 + 3 + 1 + 1)

    def test_phase_misaligned_opposing_does_not_cancel(self):
        e = ResonanceEngine(coherence_window=2, resonance_threshold=100)
        e.process_tick(0, [req("k", 1, 0)])
        r = e.process_tick(2, [req("k", -1, 2)])
        self.assertEqual((r.upstream, r.served, r.cancelled), (1, 1, 0))
        r = e.process_tick(4, [])
        self.assertEqual((r.upstream, r.served, r.cancelled), (1, 1, 0))
        s = e.stats
        self.assertEqual((s.upstream, s.cancelled), (2, 0))
        self.assertEqual(s.total_latency_ticks, 4)

    def test_zero_window_resolves_same_tick(self):
        e = ResonanceEngine(coherence_window=0)
        r = e.process_tick(0, [req("k", 1, 0), req("k", -1, 0)])
        self.assertEqual((r.upstream, r.served, r.cancelled), (0, 0, 2))
        r = e.process_tick(1, burst("k", 1, 1, 2))
        self.assertEqual((r.upstream, r.served, r.coalesced), (1, 2, 1))


class StandingWaveTest(unittest.TestCase):
    def test_amplification_forms_standing_entry(self):
        e = ResonanceEngine()  # threshold 4, base_ttl 10
        r = e.process_tick(0, burst("hot", 1, 0, 4))
        self.assertEqual((r.upstream, r.served, r.coalesced), (1, 4, 3))
        self.assertEqual(r.standing_keys, ("hot",))
        self.assertEqual(e.standing_keys(9), ("hot",))
        self.assertEqual(e.standing_keys(10), ())  # expiry is exclusive

    def test_below_threshold_no_standing(self):
        e = ResonanceEngine()
        e.process_tick(0, burst("k", 1, 0, 3))
        r = e.flush(0)
        self.assertEqual(r.standing_keys, ())
        self.assertEqual(r.upstream, 1)

    def test_amplitude_not_count_forms_standing(self):
        e = ResonanceEngine()
        r = e.process_tick(0, burst("k", 1, 0, 2, amplitude=2.0))
        self.assertEqual(r.standing_keys, ("k",))

    def test_ttl_scales_with_amplitude_and_caps_at_max(self):
        e = ResonanceEngine(base_ttl=10, max_ttl=60)
        e.process_tick(0, burst("k", 1, 0, 8))  # ceil(8/4)=2 -> ttl 20
        self.assertEqual(e.standing_keys(19), ("k",))
        self.assertEqual(e.standing_keys(20), ())
        e2 = ResonanceEngine(base_ttl=10, max_ttl=25)
        e2.process_tick(0, burst("k", 1, 0, 9))  # 10*ceil(9/4)=30 -> cap 25
        self.assertEqual(e2.standing_keys(24), ("k",))
        self.assertEqual(e2.standing_keys(25), ())

    def test_net_amplitude_decides_formation(self):
        e = ResonanceEngine()
        r = e.process_tick(0, burst("k", 1, 0, 6) + burst("k", -1, 0, 2))
        self.assertEqual((r.upstream, r.served, r.cancelled), (1, 4, 4))
        self.assertEqual(r.standing_keys, ("k",))  # net 4 reaches threshold
        e2 = ResonanceEngine()
        e2.process_tick(0, burst("k", 1, 0, 6) + burst("k", -1, 0, 3))
        r = e2.flush(0)  # net 3: gross 6 is not enough
        self.assertEqual((r.served, r.cancelled), (3, 6))
        self.assertEqual(r.standing_keys, ())

    def test_cache_hit_served_immediately_not_coalesced(self):
        e = ResonanceEngine()
        e.process_tick(0, burst("hot", 1, 0, 4))
        r = e.process_tick(1, [req("hot", 1, 1)])
        self.assertEqual((r.upstream, r.served, r.cache_hits), (0, 1, 1))
        self.assertEqual(r.coalesced, 0)
        self.assertEqual(e.stats.total_latency_ticks, 0)
        # hit extended expiry 10 -> 11
        self.assertEqual(e.standing_keys(10), ("hot",))
        self.assertEqual(e.standing_keys(11), ())

    def test_hit_extension_capped_at_created_plus_max_ttl(self):
        e = ResonanceEngine(resonance_threshold=2, base_ttl=5, max_ttl=7)
        e.process_tick(0, burst("k", 1, 0, 2))  # expiry 5, cap 7
        e.process_tick(1, [req("k", 1, 1)])     # expiry 6
        e.process_tick(2, [req("k", 1, 2)])     # expiry 7
        e.process_tick(3, [req("k", 1, 3)])     # capped: stays 7
        self.assertEqual(e.standing_keys(6), ("k",))
        self.assertEqual(e.standing_keys(7), ())

    def test_standing_keys_sorted(self):
        e = ResonanceEngine()
        r = e.process_tick(0, burst("b", 1, 0, 4) + burst("a", 1, 0, 4))
        self.assertEqual(r.standing_keys, ("a", "b"))
        self.assertEqual(e.standing_keys(0), ("a", "b"))


class RefreshTest(unittest.TestCase):
    def test_refresh_at_expiry_then_decay_death(self):
        e = ResonanceEngine()  # threshold 4, base_ttl 10
        e.process_tick(0, burst("hot", 1, 0, 4))  # strength 4, expiry 10
        r = e.process_tick(10, [])
        self.assertEqual(r.upstream, 1)  # one refresh
        self.assertEqual(r.standing_keys, ("hot",))  # renewed to tick 20
        self.assertEqual(e.standing_keys(19), ("hot",))
        r = e.process_tick(15, [req("hot", 1, 15)])
        self.assertEqual(r.cache_hits, 1)  # strength 2+1=3, expiry 21
        r = e.process_tick(21, [])
        self.assertEqual(r.upstream, 0)  # strength 3 < 4: vanishes
        self.assertEqual(r.standing_keys, ())
        r = e.process_tick(22, [req("hot", 1, 22)])
        self.assertEqual(r.cache_hits, 0)  # back to pending/upstream
        self.assertEqual(e.flush(22).upstream, 1)

    def test_request_at_expiry_tick_sees_refreshed_entry(self):
        e = ResonanceEngine()
        e.process_tick(0, burst("hot", 1, 0, 4))
        r = e.process_tick(10, [req("hot", 1, 10)])
        self.assertEqual((r.upstream, r.cache_hits, r.served), (1, 1, 1))

    def test_periodic_demand_sustains_standing_wave(self):
        e = ResonanceEngine()
        e.process_tick(0, burst("hot", 1, 0, 4))
        for tick in range(1, 40):
            r = e.process_tick(tick, [req("hot", 1, tick)])
            self.assertEqual(r.cache_hits, 1)
        # hits kept extending expiry (capped at created+max_ttl=60) and
        # strength only grew, so no refresh was ever needed
        self.assertEqual(e.stats.upstream, 1)
        self.assertEqual(e.standing_keys(39), ("hot",))

    def test_long_silence_applies_each_refresh_and_dies(self):
        e = ResonanceEngine()
        e.process_tick(0, burst("hot", 1, 0, 16))  # strength 16, ttl 40
        r = e.process_tick(100, [])
        # refreshes at 40 (16->8), 50 (8->4), 60 (4->2); weak at 70 dies
        self.assertEqual(r.upstream, 3)
        self.assertEqual(r.standing_keys, ())

    def test_flush_processes_expiry_but_keeps_standing(self):
        e = ResonanceEngine()
        e.process_tick(0, burst("hot", 1, 0, 4))
        r = e.flush(5)
        self.assertEqual((r.upstream, r.served), (0, 0))
        self.assertEqual(r.standing_keys, ("hot",))
        r = e.flush(10)  # refresh due
        self.assertEqual(r.upstream, 1)
        self.assertEqual(r.standing_keys, ("hot",))


class NegativeCollapseTest(unittest.TestCase):
    def test_negative_collapses_weak_entry_no_upstream(self):
        e = ResonanceEngine()
        e.process_tick(0, burst("k", 1, 0, 4))  # strength 4
        r = e.process_tick(1, [req("k", -1, 1)])  # strength 3 < 4
        self.assertEqual((r.upstream, r.cancelled, r.served), (0, 1, 0))
        self.assertEqual(r.standing_keys, ())
        r = e.process_tick(2, [req("k", 1, 2)])
        self.assertEqual(r.cache_hits, 0)
        self.assertEqual(e.flush(2).upstream, 1)

    def test_negative_against_strong_entry_only_weakens(self):
        e = ResonanceEngine()
        e.process_tick(0, burst("k", 1, 0, 8))  # strength 8
        r = e.process_tick(1, burst("k", -1, 1, 2))  # strength 6
        self.assertEqual((r.upstream, r.cancelled), (0, 2))
        self.assertEqual(r.standing_keys, ("k",))
        r = e.process_tick(2, [req("k", 1, 2)])
        self.assertEqual(r.cache_hits, 1)

    def test_excess_negative_amplitude_still_just_cancels(self):
        e = ResonanceEngine()
        e.process_tick(0, burst("k", 1, 0, 4))
        r = e.process_tick(1, [req("k", -1, 1, 10.0)])
        self.assertEqual((r.upstream, r.cancelled), (0, 1))
        self.assertEqual(r.standing_keys, ())

    def test_same_tick_standing_interactions_are_netted(self):
        for order in [(1, -1), (-1, 1)]:
            e = ResonanceEngine()
            e.process_tick(0, burst("k", 1, 0, 4))  # strength 4
            r = e.process_tick(1, [req("k", p, 1) for p in order])
            self.assertEqual((r.cache_hits, r.cancelled), (1, 1))
            self.assertEqual(r.standing_keys, ("k",))  # net strength 4


class AccountingTest(unittest.TestCase):
    def test_stats_mean_zero_when_nothing_resolved(self):
        s = ResonanceEngine().stats
        self.assertEqual(s, EngineStats(0, 0, 0, 0, 0, 0, 0, 0))
        self.assertEqual(s.mean_latency_ticks, 0.0)

    def test_latency_counts_cancelled_too(self):
        e = ResonanceEngine(coherence_window=5, resonance_threshold=100)
        e.process_tick(0, [req("k", 1, 0), req("k", -1, 0)])
        e.flush(5)
        s = e.stats
        self.assertEqual((s.served, s.cancelled), (0, 2))
        self.assertEqual(s.total_latency_ticks, 10)
        self.assertEqual(s.mean_latency_ticks, 5.0)

    def _random_trace(self, seed=1234, ticks=30):
        rng = random.Random(seed)
        trace = []
        for tick in range(ticks):
            batch = []
            for _ in range(rng.randrange(0, 6)):
                batch.append(req(rng.choice(["a", "b", "c", "d"]),
                                 rng.choice([1, 1, 1, -1]), tick,
                                 rng.choice([0.5, 1.0, 1.0, 2.0])))
            trace.append((tick, batch))
        return trace

    def test_invariant_after_flush_all_modes(self):
        trace = self._random_trace()
        total = sum(len(b) for _, b in trace)
        for mode in ("naive", "coalesce", "resonance"):
            with self.subTest(mode=mode):
                e = ResonanceEngine(mode=mode)
                for tick, batch in trace:
                    e.process_tick(tick, batch)
                e.flush(30)
                s = e.stats
                self.assertEqual(s.requests, total)
                self.assertEqual(s.served + s.cancelled, s.requests)
                self.assertLessEqual(s.cache_hits, s.served)
                self.assertLessEqual(s.coalesced, s.served)
                if mode == "naive":
                    self.assertEqual(s.upstream, total)
                    self.assertEqual(s.cancelled, 0)
                if mode == "coalesce":
                    self.assertEqual(s.cancelled, 0)
                    self.assertEqual(s.cache_hits, 0)

    def test_determinism_same_input_same_output(self):
        trace = self._random_trace(seed=99)
        runs = []
        for _ in range(2):
            e = ResonanceEngine()
            results = [e.process_tick(t, b) for t, b in trace]
            results.append(e.flush(30))
            runs.append((results, e.stats))
        self.assertEqual(runs[0], runs[1])

    def test_tick_result_shape(self):
        e = ResonanceEngine(mode="naive")
        r = e.process_tick(0, [req()])
        self.assertIsInstance(r, TickResult)
        self.assertEqual(r, TickResult(0, 1, 1, 0, 0, 0, ()))


if __name__ == "__main__":
    unittest.main()
