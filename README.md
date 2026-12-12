# Resonance Protocol

Requests as waves. Identical requests arriving in phase **amplify**:
they coalesce into one upstream call, and enough amplitude forms a
**standing-wave cache** entry that keeps serving — and refreshes
itself — while demand stays periodic. Opposing requests arriving
within a coherence window **cancel by destructive interference**:
only the net amplitude goes upstream.

**Live demo:** https://geltraxgt.github.io/resonance-protocol/
**Spec:** [SPEC.md](SPEC.md) (RFC-style, explicitly not an IETF document)

![Demo](docs/screenshots/demo.png)
![Phase sweep: amplify, cancel, amplify](docs/screenshots/interference.gif)

## The model

Every request is a wave: a key, a polarity (`+1` fetch/subscribe,
`-1` cancel/unsubscribe), an amplitude, and an arrival tick. Phase is
arrival alignment within the coherence window (default 3 ticks);
frequency is request rate per key; amplitude is aggregated demand.

Three interference rules, implemented exactly in `resonance/core.py`:

- **Constructive** — identical `(key, polarity)` requests inside the
  window share one upstream call. A burst reaching the resonance
  threshold (default amplitude 4) flushes early, so hot keys are not
  delayed for the full window.
- **Destructive** — `min(positive, negative)` amplitude pairs cancel
  and never go upstream. Net zero means zero upstream calls; a
  partial remainder is served by one call.
- **Standing wave** — a positive flush at or above threshold forms a
  cache entry (TTL scales with amplitude, capped). Hits serve
  immediately and extend expiry, capped at `created + max_ttl`. At
  expiry, a still-strong entry spends one upstream refresh and its
  strength halves, so demand that stops lets it die. Negative
  requests cancel against the entry and can collapse it.

Latency is counted for served *and* cancelled requests: waiting for
interference is a real cost, and the benchmark charges for it.

## Benchmark (real run, seed 20261212)

`./bin/resonance bench` — identical seeded traces through three
modes: naive (every request upstream), coalesce (identical-only
coalescing, no cancellation, no cache), resonance (full model).
Full data in [bench/results.json](bench/results.json).

| pattern | requests | naive upstream | coalesce upstream | resonance upstream | resonance cancelled | cache hits | resonance mean latency |
|---|---:|---:|---:|---:|---:|---:|---:|
| identical burst | 64 | 64 | 1 | **1** | 0 | 0 | 0.00 ticks |
| opposing pairs (in phase) | 64 | 64 | 64 | **0** | 64 | 0 | 3.00 ticks |
| periodic hot key | 68 | 68 | 31 | **8** | 0 | 60 | 0.00 ticks |
| random unique keys | 300 | 300 | 300 | 300 | 0 | 0 | 3.00 ticks |
| mixed Zipf + 15% opposing | 2400 | 2400 | 1374 | **911** | 349 | 867 | 1.47 ticks |
| phase-misaligned opposing | 48 | 48 | 48 | 48 | 0 | 0 | 3.00 ticks |

Honest reading:

- Identical bursts are a tie with plain coalescing — resonance adds
  nothing there; the standing wave only pays under *periodic*
  demand (8 upstream vs coalescing's 31, 60 cache hits).
- Opposing pairs are where destructive interference is the whole
  game: 0 upstream vs 64 — but every cancelled request waited the
  full 3-tick window to learn it was cancelled. Cancellation is not
  free; it trades latency for upstream load.
- **Random unique keys lose outright**: no interference is possible,
  upstream is identical to naive, and every request pays 3 ticks of
  coherence-window latency for nothing. If your traffic has no
  repetition and no opposing intents, do not use this.
- **Phase-misaligned opposing pairs do not cancel** (pairs 5 ticks
  apart, window 3): 48 upstream, same as naive, plus latency. The
  window is a hard boundary, not a suggestion — widening it buys
  cancellation at direct latency cost.
- Mixed Zipf: resonance cuts upstream to 911 vs coalescing's 1374
  and naive's 2400, with lower mean latency than coalescing (1.47 vs
  2.10 ticks) because cache hits resolve instantly.

## Safety: what may cancel, what must never

Cancellation is only safe for genuinely opposing, nettable intents
within one principal/trust domain: subscribe/unsubscribe,
prefetch/cancel-prefetch, increment/decrement. It must **never**
cancel a GET against a DELETE, auth-bearing requests, anything
non-idempotent or order-sensitive, or one principal's request
against another's — an attacker who can inject anti-phase requests
can cancel victims' work. SPEC.md has the full matrix and the
adversarial analysis. The wave model is a metaphor with precise
rules, not physics.

## Run it

```sh
./bin/resonance demo    # scripted trace, engine's own numbers
./bin/resonance bench   # six patterns, writes bench/results.json
python3 -m unittest discover -s tests -v
```

Python stdlib only. Exit codes: 0 success, 2 missing core, 1 usage.

## Honest limits

- Simulation: discrete ticks, synthetic seeded traces, one process.
  Numbers measure the mechanism, not a real network or workload.
- The coherence window is fixed, not adaptive; optimal width depends
  on arrival statistics this toy does not model.
- Standing-wave refresh spends upstream calls speculatively; the
  periodic pattern's silence phase shows the decay cost, but a
  workload that stops abruptly wastes more.
- No transport, auth, persistence, or multi-node coherence — SPEC.md
  sketches the messages a deployment would need; none are shipped.
- Amplitude is trusted as declared; a client inflating amplitude
  can force early flushes and standing entries (caps discussed in
  SPEC.md, not implemented).

## Future work

Adaptive coherence window from observed phase statistics; per-key
frequency estimation to schedule refreshes just before predicted
demand; amplitude caps and per-principal netting enforcement;
second implementation against SPEC.md.

MIT licensed. Part of the GeltraxGT crazy-concepts series: spec,
working implementation, honest benchmark, losses included.
