"""Core interference engine for the Resonance Protocol.

Requests are modelled as waves. Identical requests arriving in phase
(within a coherence window) amplify: they coalesce into one upstream
call, and enough amplitude forms a standing-wave cache entry that keeps
serving -- and refreshes itself -- while demand stays periodic.
Opposing requests arriving within the window cancel by destructive
interference: only the net amplitude goes upstream.

This is a research example / simulation. The wave model is a metaphor
with precise rules, not physics, and cancellation is only safe for
genuinely opposing, nettable intents (subscribe/unsubscribe,
prefetch/cancel-prefetch, increment/decrement). It is NOT a licence to
cancel a GET against a DELETE in a real system.

Semantics worth pinning down (see CONTRACT.md for the binding rules):

* Requests submitted in one ``process_tick`` call arrive
  simultaneously: interference is computed on the tick's aggregate
  amplitudes, so the order of requests within a tick does not change
  upstream counts. (It can change *which* individual waiters are
  counted cancelled when amplitudes differ; cancellation consumes
  waiters FIFO by arrival.)
* A pending entry flushes at the first processed tick ``t`` with
  ``t - first_tick >= coherence_window``; a request arriving exactly
  at ``first_tick + coherence_window`` therefore starts a fresh entry
  rather than joining the flushing one. Entries also flush early at
  the end of a tick in which they reach the resonance threshold, and
  on ``flush()``.
* A standing entry created at tick ``c`` with TTL ``L`` is live for
  ticks ``c <= t < c + L``. Expiry/refresh is processed at the start
  of ``process_tick``/``flush`` for that tick, before new requests are
  handled, so a request arriving at the expiry tick sees the refreshed
  (or vanished) entry, never the stale one. If engine time jumps past
  several expiries, each refresh that would have happened is applied
  in turn (one upstream call and one halving of strength each), so a
  long silence still lets the standing wave die.
* Standing interactions within one tick are netted: positive requests
  are cache hits (strength grows, expiry extends one tick per hit up
  to ``created + max_ttl``), negative requests are cancelled against
  the entry (strength falls); if the net strength ends the tick below
  the threshold the entry collapses.
* Latency is resolved-tick minus arrival-tick for served *and*
  cancelled requests; cache hits, standing cancellations and naive
  mode resolve immediately, so their latency is 0. The waiting cost of
  the coherence window is measured, not hidden.

Deterministic: identical input sequences produce identical results;
iteration over keys is sorted wherever order could leak into output.
Python standard library only.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

__all__ = ["WaveRequest", "TickResult", "EngineStats", "ResonanceEngine"]

_EPS = 1e-9
_MODES = ("resonance", "coalesce", "naive")


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: object) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


@dataclass(frozen=True)
class WaveRequest:
    """One request as a wave.

    ``polarity`` is exactly ``+1`` (fetch/subscribe) or ``-1``
    (cancel/unsubscribe); ``tick`` is the non-negative arrival tick;
    ``amplitude`` is a positive weight (demand magnitude).
    """

    key: str
    polarity: int
    tick: int
    amplitude: float = 1.0

    def __post_init__(self) -> None:
        if not isinstance(self.key, str) or not self.key:
            raise ValueError("key must be a non-empty str")
        if not _is_int(self.polarity) or self.polarity not in (1, -1):
            raise ValueError("polarity must be exactly +1 or -1")
        if not _is_int(self.tick) or self.tick < 0:
            raise ValueError("tick must be an int >= 0")
        if not _is_number(self.amplitude) or self.amplitude <= 0:
            raise ValueError("amplitude must be a finite number > 0")
        object.__setattr__(self, "amplitude", float(self.amplitude))


@dataclass(frozen=True)
class TickResult:
    """Counts resolved during one tick, plus live standing keys."""

    tick: int
    upstream: int
    served: int
    cancelled: int
    cache_hits: int
    coalesced: int
    standing_keys: tuple


@dataclass(frozen=True)
class EngineStats:
    """Cumulative engine counters.

    Invariant after ``flush``: ``served + cancelled == requests``.
    """

    requests: int
    upstream: int
    served: int
    cancelled: int
    cache_hits: int
    coalesced: int
    total_latency_ticks: int
    max_latency_ticks: int

    @property
    def mean_latency_ticks(self) -> float:
        resolved = self.served + self.cancelled
        if resolved == 0:
            return 0.0
        return self.total_latency_ticks / resolved


@dataclass
class _Waiter:
    tick: int
    amplitude: float
    seq: int


@dataclass
class _Pending:
    """Pending (not yet flushed) demand.

    In resonance mode there is one entry per key holding both
    polarities; in coalesce mode one entry per (key, polarity), stored
    in whichever list matches its polarity.
    """

    first_tick: int
    pos: list = field(default_factory=list)
    neg: list = field(default_factory=list)

    @property
    def pos_amplitude(self) -> float:
        return sum(w.amplitude for w in self.pos)

    @property
    def neg_amplitude(self) -> float:
        return sum(w.amplitude for w in self.neg)

    @property
    def count(self) -> int:
        return len(self.pos) + len(self.neg)


@dataclass
class _Standing:
    strength: float
    created: int
    expiry: int  # exclusive: live for created <= tick < expiry


class _TickTally:
    """Mutable counters for the tick currently being processed."""

    def __init__(self) -> None:
        self.upstream = 0
        self.served = 0
        self.cancelled = 0
        self.cache_hits = 0
        self.coalesced = 0
        self.total_latency = 0
        self.max_latency = 0

    def resolve(self, waiter: _Waiter, tick: int, served: bool) -> None:
        latency = tick - waiter.tick
        self.total_latency += latency
        if latency > self.max_latency:
            self.max_latency = latency
        if served:
            self.served += 1
        else:
            self.cancelled += 1


class ResonanceEngine:
    """Wave-interference request engine. See module docstring."""

    def __init__(self, mode: str = "resonance", coherence_window: int = 3,
                 resonance_threshold: float = 4.0, base_ttl: int = 10,
                 max_ttl: int = 60) -> None:
        if mode not in _MODES:
            raise ValueError(f"mode must be one of {_MODES}")
        if not _is_int(coherence_window) or coherence_window < 0:
            raise ValueError("coherence_window must be an int >= 0")
        if not _is_number(resonance_threshold) or resonance_threshold <= 0:
            raise ValueError("resonance_threshold must be a finite number > 0")
        if not _is_int(base_ttl) or not _is_int(max_ttl) \
                or not (0 < base_ttl <= max_ttl):
            raise ValueError("require int TTLs with 0 < base_ttl <= max_ttl")
        self.mode = mode
        self.coherence_window = coherence_window
        self.resonance_threshold = float(resonance_threshold)
        self.base_ttl = base_ttl
        self.max_ttl = max_ttl

        self._last_tick = None
        self._seq = 0
        # resonance: key -> _Pending ; coalesce: (key, polarity) -> _Pending
        self._pending: dict = {}
        self._standing: dict = {}  # key -> _Standing (resonance only)
        self._requests = 0
        self._upstream = 0
        self._served = 0
        self._cancelled = 0
        self._cache_hits = 0
        self._coalesced = 0
        self._total_latency = 0
        self._max_latency = 0

    # -- public API -----------------------------------------------------

    @property
    def stats(self) -> EngineStats:
        return EngineStats(
            requests=self._requests,
            upstream=self._upstream,
            served=self._served,
            cancelled=self._cancelled,
            cache_hits=self._cache_hits,
            coalesced=self._coalesced,
            total_latency_ticks=self._total_latency,
            max_latency_ticks=self._max_latency,
        )

    def standing_keys(self, tick: int) -> tuple:
        """Sorted keys with a live standing entry at ``tick``.

        Pure query: it does not process refreshes or mutate state, so
        an entry past its expiry is simply not reported live even if a
        later ``process_tick`` would refresh it.
        """
        self._validate_tick(tick)
        return tuple(sorted(
            key for key, entry in self._standing.items()
            if entry.created <= tick < entry.expiry
        ))

    def process_tick(self, tick: int, requests) -> TickResult:
        """Process one tick's requests; also runs due flushes/refreshes."""
        self._validate_tick(tick)
        if self._last_tick is not None and tick < self._last_tick:
            raise ValueError("ticks must be non-decreasing across calls")
        batch = list(requests)
        for req in batch:
            if not isinstance(req, WaveRequest):
                raise TypeError("requests must be WaveRequest instances")
            if req.tick != tick:
                raise ValueError("every request's tick must equal the call tick")
        # Validation complete; only now mutate state.
        self._last_tick = tick
        tally = _TickTally()
        self._process_standing_expiry(tick, tally)
        self._flush_due_pending(tick, tally)
        self._requests += len(batch)
        if self.mode == "naive":
            for req in batch:
                tally.upstream += 1
                tally.resolve(_Waiter(req.tick, req.amplitude, 0), tick,
                              served=True)
        elif self.mode == "coalesce":
            self._add_coalesce(batch)
            self._flush_early_coalesce(tick, tally)
        else:
            self._add_resonance(batch, tick, tally)
            self._flush_early_resonance(tick, tally)
        return self._finish_tick(tick, tally)

    def flush(self, tick: int) -> TickResult:
        """Resolve all pending immediately at ``tick``.

        Standing entries are not collapsed by a flush; due
        expiry/refresh processing for ``tick`` still runs.
        """
        self._validate_tick(tick)
        if self._last_tick is not None and tick < self._last_tick:
            raise ValueError("ticks must be non-decreasing across calls")
        self._last_tick = tick
        tally = _TickTally()
        self._process_standing_expiry(tick, tally)
        for key in sorted(self._pending, key=repr):
            self._flush_pending(key, tick, tally)
        self._pending.clear()
        return self._finish_tick(tick, tally)

    # -- validation -----------------------------------------------------

    @staticmethod
    def _validate_tick(tick: int) -> None:
        if not _is_int(tick) or tick < 0:
            raise ValueError("tick must be an int >= 0")

    # -- tick bookkeeping -----------------------------------------------

    def _finish_tick(self, tick: int, tally: _TickTally) -> TickResult:
        self._upstream += tally.upstream
        self._served += tally.served
        self._cancelled += tally.cancelled
        self._cache_hits += tally.cache_hits
        self._coalesced += tally.coalesced
        self._total_latency += tally.total_latency
        self._max_latency = max(self._max_latency, tally.max_latency)
        return TickResult(
            tick=tick,
            upstream=tally.upstream,
            served=tally.served,
            cancelled=tally.cancelled,
            cache_hits=tally.cache_hits,
            coalesced=tally.coalesced,
            standing_keys=self.standing_keys(tick),
        )

    def _next_waiter(self, req: WaveRequest) -> _Waiter:
        self._seq += 1
        return _Waiter(req.tick, req.amplitude, self._seq)

    # -- standing-wave cache --------------------------------------------

    def _process_standing_expiry(self, tick: int, tally: _TickTally) -> None:
        for key in sorted(self._standing):
            entry = self._standing[key]
            while entry.expiry <= tick \
                    and entry.strength >= self.resonance_threshold - _EPS:
                # The standing wave sustains itself: one upstream
                # refresh renews it for another base_ttl, strength
                # decays by half so stopped demand eventually kills it.
                tally.upstream += 1
                entry.strength /= 2.0
                entry.created = entry.expiry
                entry.expiry = entry.created + self.base_ttl
            if entry.expiry <= tick:
                del self._standing[key]  # expired and weak: vanishes

    def _form_standing(self, key: str, net_amplitude: float, tick: int) -> None:
        ttl = min(self.max_ttl,
                  self.base_ttl * math.ceil(
                      net_amplitude / self.resonance_threshold - _EPS))
        self._standing[key] = _Standing(
            strength=net_amplitude, created=tick, expiry=tick + ttl)

    # -- pending entries --------------------------------------------------

    def _flush_due_pending(self, tick: int, tally: _TickTally) -> None:
        due = [key for key, entry in self._pending.items()
               if tick - entry.first_tick >= self.coherence_window]
        for key in sorted(due, key=repr):
            self._flush_pending(key, tick, tally)
            del self._pending[key]

    def _flush_pending(self, key, tick: int, tally: _TickTally) -> None:
        entry = self._pending[key]
        if self.mode == "coalesce":
            waiters = entry.pos + entry.neg  # only one side is populated
            tally.upstream += 1
            tally.coalesced += len(waiters) - 1
            for waiter in waiters:
                tally.resolve(waiter, tick, served=True)
            return
        # Resonance: destructive interference cancels min(pos, neg)
        # amplitude pairs; only the net amplitude goes upstream.
        pos_amp = entry.pos_amplitude
        neg_amp = entry.neg_amplitude
        cancel_amp = min(pos_amp, neg_amp)
        net = pos_amp - neg_amp
        served = 0
        for waiters in (entry.pos, entry.neg):
            budget = cancel_amp
            for waiter in waiters:
                if budget > _EPS and waiter.amplitude <= budget + _EPS:
                    budget -= waiter.amplitude
                    tally.resolve(waiter, tick, served=False)
                else:
                    # Fully or partially surviving the interference:
                    # a waiter whose amplitude is only partly cancelled
                    # is still served by the net upstream call.
                    budget = 0.0
                    served += 1
                    tally.resolve(waiter, tick, served=True)
        if abs(net) > _EPS:
            tally.upstream += 1
            tally.coalesced += served - 1
            if net >= self.resonance_threshold - _EPS:
                self._form_standing(key, net, tick)

    # -- coalesce mode ----------------------------------------------------

    def _add_coalesce(self, batch) -> None:
        for req in batch:
            ident = (req.key, req.polarity)
            entry = self._pending.get(ident)
            if entry is None:
                entry = _Pending(first_tick=req.tick)
                self._pending[ident] = entry
            waiter = self._next_waiter(req)
            if req.polarity > 0:
                entry.pos.append(waiter)
            else:
                entry.neg.append(waiter)

    def _flush_early_coalesce(self, tick: int, tally: _TickTally) -> None:
        ready = [ident for ident, entry in self._pending.items()
                 if entry.count >= self.resonance_threshold
                 or tick - entry.first_tick >= self.coherence_window]
        for ident in sorted(ready, key=repr):
            self._flush_pending(ident, tick, tally)
            del self._pending[ident]

    # -- resonance mode ---------------------------------------------------

    def _add_resonance(self, batch, tick: int, tally: _TickTally) -> None:
        # Standing interactions first, netted per key for the tick;
        # everything else goes pending.
        by_key: dict = {}
        for req in batch:
            by_key.setdefault(req.key, []).append(req)
        for key in sorted(by_key):
            reqs = by_key[key]
            entry = self._standing.get(key)
            if entry is not None and entry.created <= tick < entry.expiry:
                for req in reqs:
                    waiter = self._next_waiter(req)
                    if req.polarity > 0:
                        tally.cache_hits += 1
                        entry.strength += req.amplitude
                        entry.expiry = min(entry.expiry + 1,
                                           entry.created + self.max_ttl)
                        tally.resolve(waiter, tick, served=True)
                    else:
                        entry.strength -= req.amplitude
                        tally.resolve(waiter, tick, served=False)
                if entry.strength < self.resonance_threshold - _EPS:
                    del self._standing[key]  # collapsed by opposition
            else:
                pending = self._pending.get(key)
                if pending is None:
                    pending = _Pending(first_tick=tick)
                    self._pending[key] = pending
                for req in reqs:
                    waiter = self._next_waiter(req)
                    if req.polarity > 0:
                        pending.pos.append(waiter)
                    else:
                        pending.neg.append(waiter)

    def _flush_early_resonance(self, tick: int, tally: _TickTally) -> None:
        ready = []
        for key, entry in self._pending.items():
            net = entry.pos_amplitude - entry.neg_amplitude
            if abs(net) >= self.resonance_threshold - _EPS \
                    or tick - entry.first_tick >= self.coherence_window:
                ready.append(key)
        for key in sorted(ready):
            self._flush_pending(key, tick, tally)
            del self._pending[key]
