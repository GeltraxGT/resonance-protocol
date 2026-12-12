#!/usr/bin/env python3
"""Deterministic benchmark for the Resonance Protocol.

Compares naive vs coalesce vs resonance on identical seeded traces
(the six patterns from CONTRACT.md) and reports, per pattern and mode:
upstream calls, served, cancelled, cache hits, coalesced, and
mean/max latency in ticks. Writes bench/results.json and prints a
table.

Honesty rules, per CONTRACT.md:
- If the core ``resonance`` package is absent, exit 2 with a clear
  message and write nothing. Results are never fabricated; every
  number here comes from running the real engine on the trace.
- Patterns where resonance loses (random unique keys, phase-misaligned
  opposing traffic) are published alongside the wins.

Usage: python3 bench/benchmark.py [--seed N] [--out PATH]
Exit codes: 0 success, 2 missing core package, 1 usage error.
"""

import argparse
import json
import pathlib
import random
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from resonance import ResonanceEngine, WaveRequest

    CORE_AVAILABLE = True
    CORE_IMPORT_ERROR = None
except ImportError as exc:  # core package not merged yet (Slice A)
    ResonanceEngine = None
    WaveRequest = None
    CORE_AVAILABLE = False
    CORE_IMPORT_ERROR = exc

MODES = ("naive", "coalesce", "resonance")

# Engine parameters used for every run; recorded in results.json so a
# reader can reproduce the numbers exactly. These are the CONTRACT.md
# defaults.
ENGINE_PARAMS = {
    "coherence_window": 3,
    "resonance_threshold": 4.0,
    "base_ttl": 10,
    "max_ttl": 60,
}

DEFAULT_SEED = 20261212


class Trace:
    """One benchmark pattern: (tick, key, polarity) requests + horizon.

    The runner calls process_tick for every tick from 0 to ``horizon``
    inclusive (empty ticks included, so window flushes and standing
    refreshes happen on schedule), then flush(horizon).
    """

    def __init__(self, name, description, requests, horizon):
        self.name = name
        self.description = description
        # Sorted by tick; generation order within a tick is preserved.
        self.requests = sorted(requests, key=lambda r: r[0])
        self.horizon = horizon


def _identical_burst(rng):
    # 64 identical requests, same key, same tick: pure constructive
    # interference. Coalesce/resonance should share ~one upstream call.
    return Trace(
        "identical_burst",
        "64 identical same-key requests in one tick",
        [(0, "hot-key", +1)] * 64,
        horizon=10,
    )


def _opposing_pairs(rng):
    # 32 balanced subscribe/unsubscribe pairs, each pair in phase
    # (same tick, same key). Resonance: net zero, zero upstream.
    # Coalesce: polarities never interact, two upstream calls per pair.
    requests = []
    for i in range(32):
        requests.append((i, "sub-%d" % i, +1))
        requests.append((i, "sub-%d" % i, -1))
    return Trace(
        "opposing_pairs",
        "32 balanced subscribe/unsubscribe pairs, in phase",
        requests,
        horizon=40,
    )


def _periodic_hot_key(rng):
    # An opening burst forms a standing wave; periodic demand then
    # rides cache hits. The long empty tail (demand stops at tick 120,
    # horizon 200) exposes the refresh-and-decay cost of a standing
    # wave whose demand has died.
    requests = [(0, "periodic-key", +1)] * 8
    for tick in range(4, 121, 4):
        requests.extend([(tick, "periodic-key", +1)] * 2)
    return Trace(
        "periodic_hot_key",
        "burst of 8, then 2 every 4 ticks to tick 120, then silence to 200",
        requests,
        horizon=200,
    )


def _random_unique_keys(rng):
    # 300 unique keys, 3 per tick, all positive. Nothing can coalesce,
    # cancel, or cache: expect NO benefit and a latency cost. Published
    # as the loss it is.
    keys = ["unique-%d" % i for i in range(300)]
    rng.shuffle(keys)
    requests = [(i // 3, key, +1) for i, key in enumerate(keys)]
    return Trace(
        "random_unique_keys",
        "300 unique keys, 3 per tick (expect no benefit, latency cost)",
        requests,
        horizon=110,
    )


def _mixed_zipf(rng):
    # 2400 requests over 240 ticks, 50 keys with Zipf popularity,
    # 15% opposing polarity: the closest pattern to plausible traffic.
    keys = ["zipf-%d" % rank for rank in range(50)]
    weights = [1.0 / (rank + 1) for rank in range(50)]
    requests = []
    for tick in range(240):
        for _ in range(10):
            key = rng.choices(keys, weights=weights, k=1)[0]
            polarity = -1 if rng.random() < 0.15 else +1
            requests.append((tick, key, polarity))
    return Trace(
        "mixed_zipf",
        "2400 requests, 50 Zipf keys, 15% opposing polarity",
        requests,
        horizon=250,
    )


def _phase_misaligned_opposing(rng):
    # Opposing pairs arriving OUTSIDE the coherence window: +1 at tick
    # t, -1 at t+5 with window 3, so the positive has already flushed
    # before its counterpart arrives. Cancellation must NOT happen;
    # this publishes the boundary of destructive interference.
    requests = []
    for i in range(24):
        requests.append((10 * i, "misaligned-%d" % i, +1))
        requests.append((10 * i + 5, "misaligned-%d" % i, -1))
    return Trace(
        "phase_misaligned_opposing",
        "24 opposing pairs 5 ticks apart (window 3: no cancellation)",
        requests,
        horizon=245,
    )


_PATTERN_BUILDERS = (
    _identical_burst,
    _opposing_pairs,
    _periodic_hot_key,
    _random_unique_keys,
    _mixed_zipf,
    _phase_misaligned_opposing,
)


def build_traces(seed=DEFAULT_SEED):
    """Build the six CONTRACT patterns deterministically from ``seed``.

    Each pattern gets its own RNG stream (seed + index) so adding or
    reordering a pattern does not silently change the others' traces
    beyond its own index shift. Same seed => identical traces.
    """
    traces = []
    for index, builder in enumerate(_PATTERN_BUILDERS):
        traces.append(builder(random.Random(seed + index)))
    return traces


def run_trace(trace, mode):
    """Run one trace through one engine mode; return a metrics dict.

    Every number comes from the engine's own cumulative stats after a
    final flush. Raises RuntimeError if the core package is absent —
    callers must not substitute invented numbers.
    """
    if not CORE_AVAILABLE:
        raise RuntimeError(
            "core resonance package is absent; refusing to fabricate results"
        )
    engine = ResonanceEngine(mode=mode, **ENGINE_PARAMS)
    by_tick = {}
    for tick, key, polarity in trace.requests:
        by_tick.setdefault(tick, []).append(
            WaveRequest(key=key, polarity=polarity, tick=tick)
        )
    for tick in range(trace.horizon + 1):
        engine.process_tick(tick, by_tick.get(tick, []))
    engine.flush(trace.horizon)
    stats = engine.stats
    return {
        "requests": stats.requests,
        "upstream": stats.upstream,
        "served": stats.served,
        "cancelled": stats.cancelled,
        "cache_hits": stats.cache_hits,
        "coalesced": stats.coalesced,
        "mean_latency_ticks": round(stats.mean_latency_ticks, 4),
        "max_latency_ticks": stats.max_latency_ticks,
    }


def run_benchmark(seed=DEFAULT_SEED):
    """Run all patterns x all modes; return the results dict."""
    if not CORE_AVAILABLE:
        raise RuntimeError(
            "core resonance package is absent; refusing to fabricate results"
        )
    patterns = {}
    for trace in build_traces(seed):
        patterns[trace.name] = {
            "description": trace.description,
            "requests": len(trace.requests),
            "horizon_ticks": trace.horizon,
            "modes": {mode: run_trace(trace, mode) for mode in MODES},
        }
    return {
        "seed": seed,
        "engine_params": dict(ENGINE_PARAMS),
        "patterns": patterns,
    }


def format_table(results):
    """Render results as a plain-text table (one row per pattern/mode)."""
    header = (
        "%-26s %-10s %8s %8s %8s %9s %9s %10s %9s"
        % (
            "pattern",
            "mode",
            "requests",
            "upstream",
            "served",
            "cancelled",
            "cache_hit",
            "mean_lat",
            "max_lat",
        )
    )
    lines = [header, "-" * len(header)]
    for name, pattern in results["patterns"].items():
        for mode in MODES:
            m = pattern["modes"][mode]
            lines.append(
                "%-26s %-10s %8d %8d %8d %9d %9d %10.4f %9d"
                % (
                    name,
                    mode,
                    m["requests"],
                    m["upstream"],
                    m["served"],
                    m["cancelled"],
                    m["cache_hits"],
                    m["mean_latency_ticks"],
                    m["max_latency_ticks"],
                )
            )
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="benchmark.py",
        description="Resonance Protocol benchmark (naive vs coalesce vs resonance).",
    )
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument(
        "--out",
        type=pathlib.Path,
        default=ROOT / "bench" / "results.json",
        help="where to write results JSON (default: bench/results.json)",
    )
    args = parser.parse_args(argv)

    if not CORE_AVAILABLE:
        print(
            "error: core 'resonance' package not found (%s); "
            "benchmark not run, nothing written. "
            "Results are generated only from the real engine — "
            "never fabricated." % CORE_IMPORT_ERROR,
            file=sys.stderr,
        )
        return 2

    results = run_benchmark(seed=args.seed)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(results, indent=2) + "\n")
    print(format_table(results))
    print("\nwrote %s (seed %d)" % (args.out, args.seed))
    return 0


if __name__ == "__main__":
    sys.exit(main())
