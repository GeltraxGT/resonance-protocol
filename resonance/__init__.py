"""Resonance Protocol core: requests as waves.

Identical requests in phase amplify and coalesce; enough amplitude
forms a standing-wave cache. Opposing requests within a coherence
window cancel by destructive interference. See ``resonance.core`` for
the precise semantics and the safety limits of cancellation.
"""

from .core import EngineStats, ResonanceEngine, TickResult, WaveRequest

__all__ = ["WaveRequest", "TickResult", "EngineStats", "ResonanceEngine"]
