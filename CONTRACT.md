# Resonance Protocol — binding contract

Requests as waves. Identical requests arriving in phase amplify:
they coalesce, and enough amplitude forms a standing-wave cache entry
that keeps serving (and refreshes itself) while demand stays periodic.
Opposing requests arriving within a coherence window cancel by
destructive interference: only the net amplitude goes upstream.
Python stdlib only. Deterministic. Research example / simulation —
the wave model is a metaphor with precise rules below, not physics,
and cancellation is only safe for genuinely opposing, nettable
intents (subscribe/unsubscribe, prefetch/cancel-prefetch,
increment/decrement). It is NOT a licence to cancel a GET against a
DELETE in a real system; SPEC.md must say so plainly.

Identity for commits: GeltraxGT <88043201+GeltraxGT@users.noreply.github.com>.
Push branches via `~/workspace/ci-healer-tools/api_push.py <clone> <branch>
resonance-protocol` (plain git push cannot work for GeltraxGT).
Never read/print/commit credentials. No backdating. Real PRs/issues only.
PRs merge only after green CI (Python 3.10 + 3.12, unittest discover).
Each worker works ONLY in its own clone and its own slice's files.

## Core API (`resonance/` package, Slice A)

- `WaveRequest(key, polarity, tick, amplitude=1.0)` frozen dataclass.
  `key` non-empty str; `polarity` exactly `+1` (fetch/subscribe) or
  `-1` (cancel/unsubscribe); `tick >= 0` int; `amplitude > 0`.
  Violations raise `ValueError`.
- `TickResult(tick, upstream, served, cancelled, cache_hits,
  coalesced, standing_keys)` frozen dataclass: counts for that tick,
  `standing_keys` a sorted tuple of keys with a live standing entry.
- `EngineStats(requests, upstream, served, cancelled, cache_hits,
  coalesced, total_latency_ticks, max_latency_ticks)` frozen dataclass
  with `mean_latency_ticks` property (0.0 when nothing resolved).
  Invariant after `flush`: `served + cancelled == requests`.
- `ResonanceEngine(mode="resonance", coherence_window=3,
  resonance_threshold=4.0, base_ttl=10, max_ttl=60)`:
  `mode` in {"resonance", "coalesce", "naive"}; window >= 0,
  threshold > 0, 0 < base_ttl <= max_ttl, else `ValueError`.
  - `process_tick(tick, requests) -> TickResult`: ticks must be
    non-decreasing across calls (`ValueError` otherwise); every
    request's `tick` must equal the call tick. Also performs any
    due flushes/refreshes for that tick (see below) and reports the
    tick's totals.
  - `flush(tick) -> TickResult`: resolves all pending immediately.
  - `stats -> EngineStats` property, cumulative.
  - `standing_keys(tick) -> tuple[str, ...]` sorted live entries.
- Semantics by mode, same accounting in all three:
  - **naive**: every request goes upstream immediately, served,
    latency 0. No coalescing, no cancellation, no cache.
  - **coalesce**: requests with identical `(key, polarity)` arriving
    while an entry for that pair is pending (within
    `coherence_window` ticks of the first) share ONE upstream call;
    opposing polarities never interact (each polarity its own
    upstream). No cache. A pending entry flushes when
    `tick - first_tick >= coherence_window`, on `flush()`, or when
    its count reaches `resonance_threshold` (early flush, so a hot
    burst is not delayed for the full window).
  - **resonance**: pending state per key tracks positive amplitude,
    negative amplitude, waiter counts and arrival ticks.
    - Destructive interference: `min(pos, neg)` amplitude pairs
      cancel — those waiters are `cancelled`, never upstream.
      Partial cancellation leaves the net amplitude's waiters served
      by ONE upstream call. Net zero => zero upstream.
    - Constructive amplification: identical requests coalesce as in
      coalesce mode; when a positive flush's amplitude reaches
      `resonance_threshold`, a standing-wave cache entry forms with
      TTL `min(max_ttl, base_ttl * ceil(amplitude / threshold))`.
    - Standing cache: a positive request for a live standing key is
      a `cache_hit`, served immediately (latency 0), adds its
      amplitude to the entry strength, and extends expiry by 1 tick
      per hit but never beyond `created + max_ttl`. A negative
      request for a standing key cancels against the entry: it
      reduces strength and, if strength falls below threshold,
      collapses the entry (no upstream); count it `cancelled`.
    - Standing refresh: when a standing entry expires while its
      strength is still >= threshold, ONE upstream refresh renews it
      for another `base_ttl` (the standing wave sustains itself);
      strength decays by half at each refresh, so demand that stops
      eventually lets it die. Expired-and-weak entries simply vanish;
      the next request goes pending/upstream as usual.
    - Flush timing as coalesce mode (window, early at threshold
      net amplitude magnitude, or `flush()`).
  - Latency: resolved tick minus arrival tick, for served AND
    cancelled requests; cache hits and naive are 0. This is the
    honest cost of waiting for interference — measure it.
  - `coalesced` counts served requests that did not themselves cause
    an upstream call (shared one, or cache hit does NOT count as
    coalesced — it counts as cache_hit).
- Deterministic: same input sequence => identical results; iteration
  over keys sorted wherever order could leak into output.
- `resonance/__init__.py` exports all of the above.
- `tests/test_core.py`: unit tests for validation, all three modes,
  full/partial cancellation, amplification + standing formation,
  cache hits + expiry cap, refresh + decay death, negative collapse,
  latency accounting, accounting invariant, determinism.

## SPEC + benchmark + CLI (Slice B)

- `SPEC.md`: RFC-style (explicitly not an IETF document): wave model
  (phase = arrival alignment within the coherence window, frequency
  = request rate per key, amplitude = aggregated demand), the three
  interference rules, standing-wave lifecycle, protocol messages a
  real deployment would need, safety: which intent pairs may net and
  which must never (GET vs DELETE, auth-bearing requests, anything
  non-idempotent or order-sensitive), starvation/latency cost of the
  coherence window, adversarial phase manipulation (an attacker
  cancelling victims' requests — mitigation: cancellation only
  within one principal/trust domain), honest limits.
- `bench/benchmark.py`: deterministic seeded simulation comparing
  naive vs coalesce vs resonance on identical traces:
  - identical burst (many same-key same-tick);
  - opposing pairs (subscribe/unsubscribe churn in phase);
  - periodic hot key (standing wave should form and sustain);
  - random unique keys (expect NO benefit and a latency cost —
    publish the loss);
  - mixed Zipf popularity with some opposing traffic;
  - phase-misaligned opposing (pairs arrive outside the window —
    cancellation must NOT happen; publish that boundary).
  Report per pattern/mode: upstream calls, served, cancelled,
  cache hits, mean/max latency ticks. Writes `bench/results.json`,
  prints a table. If the core package is absent: exit 2, clear
  message, write nothing — never fabricate results.
- `bin/resonance` CLI: `demo|bench`, exit 0 success / 2 missing core
  / 1 usage. Executable bit must survive (mode-only API fix if the
  API push drops it).
- `tests/test_bench.py`: skip cleanly if core absent; no fabricated
  numbers asserted.

## Demo (Slice C)

- `web/index.html`, `web/resonance.js`, `web/style.css`; root
  `index.html` redirects/links to `web/`. Zero external resources.
- Wave interference visualisation: two waves with phase slider
  (in-phase amplify, anti-phase cancel, summed wave drawn), plus a
  request-stream simulation: identical requests coalescing into a
  standing wave, opposing pairs cancelling, upstream counter vs
  naive counter. Controls in words, status in words not colour alone.
- Honestly labelled in-browser simulation mirroring the core rules;
  loading state first; reduced-motion and keyboard support.
- `tests/test_demo.py`: static checks (files exist, simulation label
  present, no external URLs, phase controls present).
