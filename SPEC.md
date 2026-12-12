# Resonance Protocol

```
Independent submission — research example
Category: Informational (in spirit only)
```

## Status of This Memo

This document is written in the style of an RFC for readability. It is
**not an IETF document**, has not been reviewed by any standards body,
and defines no interoperable wire protocol. It specifies the behaviour
of a small deterministic simulation (`resonance/` package) and the
conditions under which the ideas behind it could — and could not — be
applied to a real system. Distribution of this memo is unlimited.

## Abstract

The Resonance Protocol models requests as waves. Identical requests
arriving in phase (within a short coherence window) amplify: they
coalesce into one upstream call, and enough aggregated amplitude forms
a *standing wave* — a cache entry that keeps serving, and refreshes
itself, while demand stays periodic. Opposing requests arriving within
the coherence window cancel by destructive interference: only the net
amplitude goes upstream, and a perfectly balanced pair goes nowhere at
all. This memo defines the wave model, the three interference rules,
the standing-wave lifecycle, the messages a real deployment would need,
which intent pairs may safely net against each other and which must
never, the latency and starvation cost of waiting for interference,
adversarial phase manipulation and its mitigation, and the honest
limits of the whole idea.

The wave model is a metaphor with precise rules, not physics. Nothing
here is a licence to cancel a GET against a DELETE in a real system;
Section 7 says so plainly and at length.

## 1. Introduction

Two ordinary request-path optimisations motivate this design:

1. **Request coalescing** (a.k.a. request collapsing / single-flight):
   many concurrent identical requests share one upstream call.
2. **Intent netting**: a subscribe immediately followed by an
   unsubscribe for the same topic, from the same principal, need not
   touch the upstream at all — the net effect is zero.

Both are usually implemented ad hoc, with different windows, counters,
and failure modes. The Resonance Protocol unifies them under one
accounting model — amplitude, phase, interference — and adds a third
behaviour: when coalesced demand is strong and periodic, the result is
retained as a self-refreshing standing-wave cache entry instead of
being discarded after each burst.

The reference implementation is a deterministic, tick-based simulation
in Python (standard library only). Time is measured in integer ticks,
not wall-clock seconds; a tick is whatever quantum a deployment chooses
(milliseconds on a gateway, seconds on a batch scheduler). The
simulation exists to measure the trade-offs honestly — including the
patterns where the protocol loses (Section 10).

## 2. Terminology

The key words "MUST", "MUST NOT", "SHOULD", and "MAY" in this document
are to be interpreted as in RFC 2119, with the caveat from the Status
section: this is a research example, and the requirements bind the
simulation and any would-be deployment alike only where safety is
concerned (Sections 7 and 9 are the parts that matter).

- **Key**: the identity of the thing requested (a resource, topic, or
  counter). Requests interfere only with requests for the same key.
- **Polarity**: `+1` for a fetch/subscribe intent, `-1` for the
  opposing cancel/unsubscribe intent. No other values exist.
- **Amplitude**: the weight of a request; `1.0` unless stated. Pending
  amplitude for a key is the sum of waiter amplitudes per polarity.
- **Phase**: arrival alignment. Two requests are *in phase* if they
  arrive within the coherence window of the first pending request for
  their key; otherwise they are *phase-misaligned* and never interact.
- **Frequency**: request rate per key over time. High, periodic
  frequency is what sustains a standing wave; a single burst is not.
- **Coherence window** (`W`, default 3 ticks): how long a pending entry
  waits for interference before flushing upstream.
- **Resonance threshold** (`T`, default 4.0 amplitude): the aggregated
  amplitude at which a flush happens early and a standing wave forms.
- **Upstream**: the origin service the protocol protects. An upstream
  call is the unit of cost this protocol tries to reduce.
- **Waiter**: a request held in pending state, not yet resolved.
- **Standing wave / standing entry**: a cache entry formed by a strong
  positive flush, with a TTL, a strength, and a refresh rule.
- **Principal**: the authenticated identity on whose behalf a request
  is made. Central to Section 9.

## 3. Wave Model

| Wave concept | Protocol meaning |
|---|---|
| Phase | Arrival alignment within the coherence window |
| Frequency | Request rate per key |
| Amplitude | Aggregated demand (sum of waiter amplitudes) |
| Constructive interference | Identical in-phase requests coalesce; strong amplitude forms a standing wave |
| Destructive interference | Opposing in-phase requests cancel; only net amplitude goes upstream |
| Standing wave | Self-refreshing cache entry sustained by periodic demand |
| Damping | Strength halving at each refresh, so dead demand lets the entry die |

The mapping is deliberately thin. There is no wavelength, no medium,
and no superposition beyond integer/float addition of amplitudes per
key. Where the metaphor and the rules disagree, the rules win.

## 4. Protocol Operation

The engine runs in one of three modes with identical accounting, so
benchmarks compare like with like:

- **naive**: every request goes upstream immediately and is served with
  latency 0. No coalescing, no cancellation, no cache. The baseline.
- **coalesce**: requests with identical `(key, polarity)` arriving
  while an entry for that pair is pending share one upstream call.
  Opposing polarities never interact. No cache.
- **resonance**: coalescing plus destructive interference plus standing
  waves, per Sections 5 and 6.

Pending state is per key (resonance mode) and tracks positive
amplitude, negative amplitude, waiter counts, and arrival ticks. A
pending entry flushes when any of the following holds:

- the coherence window expires (`tick - first_tick >= W`);
- the magnitude of net amplitude reaches the resonance threshold
  (early flush, so a hot burst is not delayed for the full window);
- an explicit `flush()` resolves everything immediately.

Latency is `resolved_tick - arrival_tick` for served **and** cancelled
requests; cache hits and naive requests have latency 0. Waiting for
interference is a real cost and is measured as such.

Accounting invariant, after a flush: `served + cancelled == requests`.
Every request is accounted for exactly once. `coalesced` counts served
requests that did not themselves cause an upstream call; cache hits
count as `cache_hits`, not as coalesced.

The engine is deterministic: the same input sequence produces identical
results, and iteration over keys is sorted wherever order could leak
into output.

## 5. Interference Rules

### 5.1 Constructive interference (amplification)

Identical in-phase requests coalesce: N waiters, one upstream call, N
served. When a positive flush's amplitude reaches the resonance
threshold, a standing-wave entry forms (Section 6). Below threshold, a
flush is just a shared upstream call and leaves no residue.

### 5.2 Destructive interference (cancellation)

For a pending key with positive amplitude `P` and negative amplitude
`N`, `min(P, N)` amplitude pairs cancel. Cancelled waiters are resolved
as `cancelled` and never go upstream. The remainder is the net
amplitude: its waiters are served by exactly one upstream call. Net
zero means zero upstream calls — a balanced subscribe/unsubscribe pair
in phase costs the origin nothing.

Cancellation applies only within the coherence window. Opposing
requests that arrive phase-misaligned (after the first has flushed)
MUST NOT cancel; each goes upstream on its own. The benchmark publishes
this boundary as its own pattern rather than hiding it.

### 5.3 Standing-wave interference

A live standing entry interferes with new arrivals for its key:

- A positive request is a cache hit: served immediately (latency 0),
  its amplitude added to the entry's strength, expiry extended by one
  tick per hit, never beyond `created + max_ttl`.
- A negative request cancels against the entry: it reduces strength
  and is counted `cancelled`, with no upstream call. If strength falls
  below the resonance threshold, the entry collapses.

## 6. Standing-Wave Lifecycle

1. **Formation.** A positive flush with amplitude `A >= T` creates an
   entry with strength `A` and TTL
   `min(max_ttl, base_ttl * ceil(A / T))`
   (defaults: `base_ttl = 10`, `max_ttl = 60` ticks).
2. **Service.** Positive arrivals are cache hits (Section 5.3); each
   hit strengthens the entry and nudges expiry later, capped at
   `created + max_ttl` so a standing wave cannot become immortal by
   popularity alone.
3. **Refresh.** When an entry expires while its strength is still
   `>= T`, exactly one upstream refresh renews it for another
   `base_ttl`. The standing wave sustains itself — this is the point
   of the design, and also its cost: refresh traffic continues for a
   while after demand stops.
4. **Decay.** Strength halves at each refresh. Demand that stops
   therefore lets the entry die after a bounded number of refreshes;
   the refresh overhead of a dead key is finite and measurable.
5. **Collapse.** Negative arrivals that drive strength below `T`
   collapse the entry immediately (Section 5.3).
6. **Death.** An expired entry with strength below `T` simply
   vanishes. The next request for the key goes pending/upstream as
   usual, and may form a new standing wave if demand re-amplifies.

## 7. Safety: Which Intents May Net

This is the most important section in the document. Destructive
interference is only safe for genuinely opposing, nettable intents
from the same principal, where the pair's net effect is provably the
same as doing nothing (or doing only the remainder). The simulation
cannot check this for you; a deployment MUST enforce it by
construction, admitting only allow-listed intent pairs into the
cancellation path.

### 7.1 Pairs that may net

- **subscribe / unsubscribe** for the same topic, same principal,
  where no message delivery is owed in between.
- **prefetch / cancel-prefetch** for the same resource, same
  principal, before the prefetch has started.
- **increment / decrement** of a counter where the operations commute
  and no intermediate value is observed or acted upon.
- **follow / unfollow**, **like / unlike**, and similar toggle pairs
  where the final state is the only observable.
- Identical idempotent reads coalescing with each other (constructive
  only; reads never cancel anything).

### 7.2 Pairs that must never net

- **GET against DELETE.** A read and a destructive write are not
  opposing intents; they are different operations with different
  authorisation, auditing, and side effects. Cancelling them against
  each other would silently drop a deletion (or a read someone is
  waiting on) and corrupt the audit trail. This protocol is NOT a
  licence to do that, in a real system, ever.
- **Anything auth-bearing or credentialed.** Requests carrying
  credentials, tokens, or per-user authorisation MUST NOT coalesce
  across principals and MUST NOT cancel each other; the response (or
  the refusal) is principal-specific.
- **Anything non-idempotent.** Payment against refund, create against
  delete, send against retract: these have distinct external effects,
  ledgers, and legal meanings. A refund is not a negative payment.
- **Anything order-sensitive.** If the intermediate state is observed,
  billed, rate-limited, or triggers downstream work, netting changes
  semantics even when the final state matches.
- **Requests from different principals or tenants** (Section 9).
- **Requests with different parameters** that merely share a key
  string. Key equality must mean semantic identity, including variant,
  locale, and authorisation scope.

When in doubt, an intent pair does not net. The cost of a missed
cancellation is one upstream call; the cost of a wrong cancellation is
a silently dropped user action.

## 8. Latency and Starvation

The coherence window is a deliberate delay. A request that could have
gone upstream immediately instead waits up to `W` ticks hoping for
interference. Consequences a deployment must accept and bound:

- **Latency floor.** In coalesce and resonance modes, an isolated
  request pays the full window (mean latency `W` on unique-key
  traffic; the benchmark publishes this loss). Cache hits and naive
  mode pay 0. Early flush at threshold means hot keys pay less than
  cold keys — an inversion worth noticing: the requests that least
  need protection get the best latency.
- **Starvation bound.** No waiter may be held longer than `W` ticks by
  the window rule, and flush-on-threshold plus explicit flush bound
  the rest. A deployment SHOULD also honour per-request deadlines:
  a request whose deadline is sooner than the window MUST bypass
  pending state and go upstream (or fail) immediately.
- **Fairness.** A key under constant opposing churn can keep its
  waiters perpetually near-flush without resolving if the window is
  implemented as sliding rather than fixed from first arrival. The
  window in this protocol is fixed from the first pending arrival, so
  resolution is guaranteed within `W` ticks regardless of later
  arrivals.
- **Tail behaviour.** Mean latency hides the distribution; the
  benchmark reports max latency alongside mean for this reason.

Choosing `W` is choosing how much latency to spend buying upstream
reduction. `W = 0` degenerates resonance mode to immediate flushing
with standing-wave formation only; large `W` buys more cancellation at
proportionally more delay. There is no universally right value.

## 9. Adversarial Phase Manipulation

Cancellation creates an attack surface that coalescing alone does not:
if an attacker can inject opposing-polarity requests for a victim's key,
timed in phase with the victim's requests, the victim's intents can be
cancelled before they ever reach upstream. Examples: cancelling a
victim's unsubscribe so they keep receiving (and paying for) a feed;
cancelling a cancel-prefetch to force bandwidth spend; driving a
standing entry's strength below threshold with forged negative
requests to collapse a cache the victim relies on (a targeted
cache-busting denial of service). Amplitude makes it worse: one forged
high-amplitude request could cancel many honest waiters.

Mitigations, all of which a real deployment MUST apply:

- **Cancellation only within one principal / trust domain.** Pending
  state is keyed by `(principal, key)`, never by key alone. An
  attacker's negative request can only cancel the attacker's own
  positive requests. This single rule removes the attack class; the
  simulation's single-domain traces assume it implicitly.
- **Authenticated intent.** Polarity is part of the authenticated
  request, not a hint a middlebox may flip.
- **Amplitude caps and per-principal quotas**, so one principal cannot
  dominate a key's pending amplitude or churn standing entries.
- **Auditability.** Cancelled waiters are resolved explicitly and
  logged with the cancelling counterpart's identity; silent drops are
  forbidden.
- **Standing entries are principal-scoped** unless the underlying
  resource is genuinely public and identical for everyone; a shared
  standing entry must not be collapsible by one tenant's negatives.

## 10. Honest Limits

- **Metaphor, not physics.** The wave vocabulary organises three
  mundane mechanisms (coalescing, netting, TTL cache with refresh).
  It predicts nothing beyond the rules in Sections 4–6.
- **Only correlated traffic benefits.** Identical bursts, opposing
  churn, and periodic hot keys win. Random unique-key traffic gains
  nothing and pays the coherence window in latency; phase-misaligned
  opposing traffic does not cancel at all. Both losses are published
  in the benchmark, not footnoted away.
- **Standing waves cost refresh traffic.** A self-sustaining entry
  spends upstream calls after demand stops, until decay kills it. For
  keys whose demand ends abruptly and permanently, that is pure waste,
  bounded by the halving rule but not zero.
- **State is per key and unbounded in this simulation.** A real
  deployment needs eviction, memory caps, and protection against
  key-space flooding; none of that is modelled here.
- **Ticks are not time.** The simulation has no network delay, no
  upstream latency distribution, no failures, no retries, and no
  partial responses. Real coalescing must also handle the upstream
  call failing for all waiters at once.
- **Exactly-once is not provided.** Netting assumes the upstream never
  saw the cancelled intents. If a flush races a cancellation in a real
  distributed deployment, reconciliation is the deployer's problem.
- **The upstream must support the semantics.** Netting is only valid
  where Section 7's conditions hold end-to-end, including downstream
  consumers of the upstream's state.

## 11. Protocol Messages (Hypothetical Deployment)

The simulation is a library, not a wire protocol. A real deployment —
say, an edge gateway in front of an origin — would need at least:

- `INTENT(principal, key, polarity, amplitude, deadline, idempotency_key)`
  — a request entering pending state. `principal` and `polarity` are
  authenticated (Section 9).
- `NETTED(key, cancelled_waiters, net_amplitude)` — destructive
  interference resolved; cancelled waiters are notified explicitly,
  never silently dropped.
- `UPSTREAM(key, polarity, amplitude, waiter_count)` — a flush; one
  call on behalf of all served waiters.
- `SERVED(waiter, source)` where source is `upstream` or
  `standing-cache`; `CANCELLED(waiter, counterpart)` for netted or
  collapsed waiters.
- `STANDING-FORMED(key, ttl, strength)`, `STANDING-REFRESH(key)`,
  `STANDING-COLLAPSED(key, cause)` — lifecycle events for observability
  and for downstream caches that mirror standing entries.

Message formats, transport, and error codes are out of scope; anyone
building this for real should treat Section 7 and Section 9 as the
specification and this section as a sketch.

## 12. Security Considerations

See Section 9 for phase manipulation, the principal-scoping rule that
defeats it, and amplitude/quota controls. Additionally: key strings
must be canonicalised before interference matching (otherwise trivial
encoding variants bypass coalescing or, worse, collide distinct
resources); standing-cache responses must carry the same authorisation
checks as upstream responses; and metrics must not leak one principal's
key activity to another.

## 13. IANA Considerations

None. This document is not an IETF document and requests no registry
actions.

## 14. References

- `CONTRACT.md` — the binding contract this specification implements.
- `bench/benchmark.py` — deterministic benchmark; `bench/results.json`
  is generated from real runs of the core package, never hand-written.
- RFC 2119 — key words for use in RFCs (style reference only).
