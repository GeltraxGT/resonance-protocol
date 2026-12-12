"use strict";
/*
 * Resonance Protocol demo.
 *
 * Honestly labelled in-browser simulation mirroring the core rules:
 * coherence window 3 ticks, resonance threshold 4, base TTL 10,
 * max TTL 60, standing refresh with halving strength. No network,
 * no external resources. The wave model is a metaphor, not physics.
 */

var COHERENCE_WINDOW = 3;
var THRESHOLD = 4;
var BASE_TTL = 10;
var MAX_TTL = 60;

function $(id) { return document.getElementById(id); }

/* ------------------------------------------------------------------ */
/* Part 1: wave interference                                          */
/* ------------------------------------------------------------------ */

var reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
var phaseDeg = 0;
var waveTime = 0;
var animating = !reducedMotion;
var rafId = null;

function summedAmplitude(deg) {
  // Two unit waves with phase difference phi sum to 2*cos(phi/2).
  return Math.abs(2 * Math.cos((deg * Math.PI / 180) / 2));
}

function interferenceWords(deg, amp) {
  var d = Math.min(deg, 360 - deg);
  if (d <= 30) {
    return "Status: constructive interference — the waves are in phase and amplify each other (summed amplitude " + amp.toFixed(2) + " of a possible 2.00).";
  }
  if (Math.abs(deg - 180) <= 30) {
    return "Status: destructive interference — the waves are anti-phase and cancel each other (summed amplitude " + amp.toFixed(2) + ", near zero).";
  }
  return "Status: partial interference — the waves partly amplify and partly cancel (summed amplitude " + amp.toFixed(2) + " of a possible 2.00).";
}

function cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

function drawWaves() {
  var canvas = $("wave-canvas");
  var ctx = canvas.getContext("2d");
  if (!ctx) { return; }
  var dpr = window.devicePixelRatio || 1;
  var cssWidth = canvas.clientWidth || 880;
  var cssHeight = Math.round(cssWidth * 300 / 880);
  if (canvas.width !== Math.round(cssWidth * dpr)) {
    canvas.width = Math.round(cssWidth * dpr);
    canvas.height = Math.round(cssHeight * dpr);
  }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  var w = cssWidth, h = cssHeight;
  var midY = h / 2;
  var unit = h * 0.20; // one unit of amplitude; summed max 2 fits with headroom
  ctx.clearRect(0, 0, w, h);

  // Zero axis, labelled in words so meaning is not colour alone.
  ctx.strokeStyle = cssVar("--muted");
  ctx.lineWidth = 1;
  ctx.setLineDash([2, 4]);
  ctx.beginPath();
  ctx.moveTo(0, midY);
  ctx.lineTo(w, midY);
  ctx.stroke();
  ctx.setLineDash([]);
  ctx.fillStyle = cssVar("--muted");
  ctx.font = "12px system-ui, sans-serif";
  ctx.fillText("zero line", 8, midY - 6);
  ctx.fillText("+2", 8, midY - 2 * unit + 4);
  ctx.fillText("-2", 8, midY + 2 * unit + 4);

  var phi = phaseDeg * Math.PI / 180;
  var waves = [
    { phase: 0, color: cssVar("--wave-a"), width: 2, dash: [], label: "A" },
    { phase: phi, color: cssVar("--wave-b"), width: 2, dash: [7, 5], label: "B" },
    { phase: null, color: cssVar("--wave-sum"), width: 4.5, dash: [], label: "sum" }
  ];
  waves.forEach(function (wave) {
    ctx.strokeStyle = wave.color;
    ctx.lineWidth = wave.width;
    ctx.setLineDash(wave.dash);
    ctx.beginPath();
    for (var x = 0; x <= w; x += 2) {
      var angle = (x / w) * Math.PI * 4 - waveTime;
      var y;
      if (wave.phase === null) {
        y = Math.sin(angle) + Math.sin(angle + phi);
      } else {
        y = Math.sin(angle + wave.phase);
      }
      var py = midY - y * unit;
      if (x === 0) { ctx.moveTo(x, py); } else { ctx.lineTo(x, py); }
    }
    ctx.stroke();
    ctx.setLineDash([]);
    // End label so each line is identified by a word, not colour alone.
    var endAngle = Math.PI * 4 - waveTime;
    var endY = wave.phase === null
      ? Math.sin(endAngle) + Math.sin(endAngle + phi)
      : Math.sin(endAngle + wave.phase);
    ctx.fillStyle = wave.color;
    ctx.font = "bold 13px system-ui, sans-serif";
    ctx.fillText(wave.label, w - 34, midY - endY * unit - 6);
  });
}

function setPhase(deg, fromSlider) {
  phaseDeg = ((Math.round(deg) % 360) + 360) % 360;
  var amp = summedAmplitude(phaseDeg);
  if (!fromSlider) { $("phase-slider").value = String(phaseDeg); }
  $("phase-value").textContent = phaseDeg + " degrees";
  var ampEl = $("summed-amplitude");
  ampEl.textContent = amp.toFixed(2);
  ampEl.setAttribute("data-value", amp.toFixed(2));
  $("interference-status").textContent = interferenceWords(phaseDeg, amp);
  drawWaves();
}

function animationLoop() {
  if (!animating) { rafId = null; return; }
  waveTime += 0.045;
  drawWaves();
  rafId = window.requestAnimationFrame(animationLoop);
}

function setAnimating(on) {
  animating = on;
  var btn = $("toggle-animation");
  btn.setAttribute("aria-pressed", on ? "false" : "true");
  btn.textContent = on ? "Pause wave animation" : "Play wave animation";
  if (on && rafId === null) {
    rafId = window.requestAnimationFrame(animationLoop);
  }
  if (!on) { drawWaves(); }
}

/* ------------------------------------------------------------------ */
/* Part 2: request-stream simulation (mirrors the core rules)         */
/* ------------------------------------------------------------------ */

var sim;
var autoTimer = null;
var periodicOn = false;
var uniqueCounter = 0;

function freshSim() {
  return {
    tick: 0,
    requests: 0,
    upstream: 0,
    served: 0,
    cancelled: 0,
    coalesced: 0,
    cacheHits: 0,
    pending: new Map(),   // key -> {pos, neg, firstTick}
    standing: new Map()   // key -> {strength, created, expires}
  };
}

function logEvent(message) {
  var log = $("event-log");
  var li = document.createElement("li");
  li.textContent = "tick " + sim.tick + ": " + message;
  log.appendChild(li);
  while (log.children.length > 60) { log.removeChild(log.firstChild); }
  log.scrollTop = log.scrollHeight;
}

function pendingCount() {
  var n = 0;
  sim.pending.forEach(function (p) { n += p.pos + p.neg; });
  return n;
}

function flushKey(key, reason) {
  var p = sim.pending.get(key);
  if (!p) { return; }
  sim.pending.delete(key);
  var pairs = Math.min(p.pos, p.neg);
  if (pairs > 0) {
    sim.cancelled += pairs * 2;
    logEvent(pairs + " opposing pair(s) for \"" + key + "\" cancelled by destructive interference — never went upstream (" + reason + ").");
  }
  var net = p.pos - p.neg;
  if (net === 0) {
    logEvent("Net amplitude for \"" + key + "\" is zero — zero upstream calls.");
    return;
  }
  sim.upstream += 1;
  var servedHere = Math.abs(net);
  sim.served += servedHere;
  sim.coalesced += servedHere - 1;
  logEvent("Net amplitude " + (net > 0 ? "+" : "") + net + " for \"" + key + "\" went upstream as 1 call serving " + servedHere + " request(s)" + (servedHere > 1 ? " (" + (servedHere - 1) + " coalesced)" : "") + " (" + reason + ").");
  if (net >= THRESHOLD) {
    var ttl = Math.min(MAX_TTL, BASE_TTL * Math.ceil(net / THRESHOLD));
    sim.standing.set(key, { strength: net, created: sim.tick, expires: sim.tick + ttl });
    logEvent("Amplitude " + net + " reached the resonance threshold " + THRESHOLD + " — a standing wave formed for \"" + key + "\" (cache entry, TTL " + ttl + " ticks).");
  }
}

function sendRequest(key, polarity) {
  sim.requests += 1;
  var entry = sim.standing.get(key);
  if (entry && sim.tick < entry.expires) {
    if (polarity > 0) {
      sim.cacheHits += 1;
      sim.served += 1;
      entry.strength += 1;
      entry.expires = Math.min(entry.created + MAX_TTL, entry.expires + 1);
      logEvent("+1 for \"" + key + "\" served by the standing wave (cache hit, no upstream call).");
    } else {
      sim.cancelled += 1;
      entry.strength -= 1;
      logEvent("-1 for \"" + key + "\" cancelled against the standing wave (strength now " + entry.strength + ", no upstream call).");
      if (entry.strength < THRESHOLD) {
        sim.standing.delete(key);
        logEvent("Standing wave for \"" + key + "\" collapsed: strength fell below the threshold " + THRESHOLD + ".");
      }
    }
    renderSim();
    return;
  }
  var p = sim.pending.get(key);
  if (!p) {
    p = { pos: 0, neg: 0, firstTick: sim.tick };
    sim.pending.set(key, p);
  }
  if (polarity > 0) { p.pos += 1; } else { p.neg += 1; }
  logEvent((polarity > 0 ? "+1" : "-1") + " request for \"" + key + "\" entered the coherence window (pending +" + p.pos + " / -" + p.neg + ").");
  if (Math.abs(p.pos - p.neg) >= THRESHOLD) {
    flushKey(key, "early flush at threshold amplitude");
  }
  renderSim();
}

function stepTick() {
  sim.tick += 1;
  if (periodicOn) {
    sendRequest("hot-key", 1);
  }
  // Standing-wave expiry / self-refresh with halving strength.
  Array.from(sim.standing.keys()).sort().forEach(function (key) {
    var entry = sim.standing.get(key);
    if (entry && sim.tick >= entry.expires) {
      if (entry.strength >= THRESHOLD) {
        sim.upstream += 1;
        entry.strength = entry.strength / 2;
        entry.created = sim.tick;
        entry.expires = sim.tick + BASE_TTL;
        logEvent("Standing wave for \"" + key + "\" expired while still strong — 1 upstream refresh renewed it for " + BASE_TTL + " ticks; strength decayed by half to " + entry.strength + ".");
      } else {
        sim.standing.delete(key);
        logEvent("Standing wave for \"" + key + "\" expired weak and vanished. The next request goes upstream as usual.");
      }
    }
  });
  // Coherence-window flushes.
  Array.from(sim.pending.keys()).sort().forEach(function (key) {
    var p = sim.pending.get(key);
    if (p && sim.tick - p.firstTick >= COHERENCE_WINDOW) {
      flushKey(key, "coherence window elapsed");
    }
  });
  renderSim();
}

function renderSim() {
  $("counter-tick").textContent = String(sim.tick);
  $("counter-requests").textContent = String(sim.requests);
  $("counter-upstream").textContent = String(sim.upstream);
  $("counter-naive").textContent = String(sim.requests); // naive: every request upstream
  $("counter-saved").textContent = String(sim.requests - sim.upstream);
  $("counter-served").textContent = String(sim.served);
  $("counter-cancelled").textContent = String(sim.cancelled);
  $("counter-coalesced").textContent = String(sim.coalesced);
  $("counter-cache-hits").textContent = String(sim.cacheHits);
  $("counter-pending").textContent = String(pendingCount());

  var clockWords = autoTimer !== null ? "clock running automatically" : "clock paused";
  var periodicWords = periodicOn ? "; periodic hot key on (1 request per tick)" : "";
  var saved = sim.requests - sim.upstream;
  $("sim-status").textContent =
    "Status: " + clockWords + " at tick " + sim.tick + periodicWords + ". " +
    sim.requests + " request(s) received; resonance used " + sim.upstream +
    " upstream call(s) versus " + sim.requests + " for naive — " + saved + " saved so far. " +
    pendingCount() + " request(s) still pending in the coherence window.";

  var standingList = $("standing-list");
  standingList.innerHTML = "";
  var standingKeys = Array.from(sim.standing.keys()).sort();
  $("standing-status").textContent = standingKeys.length === 0
    ? "None. Send an identical burst to form one."
    : standingKeys.length + " live standing wave(s): " + standingKeys.join(", ") + ".";
  standingKeys.forEach(function (key) {
    var e = sim.standing.get(key);
    var li = document.createElement("li");
    li.textContent = "\"" + key + "\" — strength " + e.strength + ", expires at tick " + e.expires +
      " (" + Math.max(0, e.expires - sim.tick) + " tick(s) left; hits extend it, capped at created + " + MAX_TTL + ").";
    standingList.appendChild(li);
  });

  var pendingList = $("pending-list");
  pendingList.innerHTML = "";
  var pendingKeys = Array.from(sim.pending.keys()).sort();
  $("pending-status").textContent = pendingKeys.length === 0
    ? "Nothing pending."
    : pendingKeys.length + " key(s) waiting; they flush when the " + COHERENCE_WINDOW +
      "-tick coherence window elapses, at threshold amplitude, or on Flush.";
  pendingKeys.forEach(function (key) {
    var p = sim.pending.get(key);
    var li = document.createElement("li");
    li.textContent = "\"" + key + "\" — pending +" + p.pos + " / -" + p.neg +
      " since tick " + p.firstTick + " (net amplitude " + (p.pos - p.neg) + ").";
    pendingList.appendChild(li);
  });
}

function setAuto(on) {
  var btn = $("toggle-auto");
  btn.setAttribute("aria-pressed", on ? "true" : "false");
  btn.textContent = on ? "Pause automatic clock" : "Run clock automatically";
  if (on && autoTimer === null) {
    autoTimer = window.setInterval(stepTick, 700);
  }
  if (!on && autoTimer !== null) {
    window.clearInterval(autoTimer);
    autoTimer = null;
  }
  renderSim();
}

function resetSim() {
  setAuto(false);
  periodicOn = false;
  var pBtn = $("toggle-periodic");
  pBtn.setAttribute("aria-pressed", "false");
  pBtn.textContent = "Start periodic hot key (1 × +1 per tick)";
  uniqueCounter = 0;
  sim = freshSim();
  $("event-log").innerHTML = "";
  logEvent("Simulation reset. No requests yet — try an identical burst, then an opposing pair.");
  renderSim();
}

/* ------------------------------------------------------------------ */
/* Wiring + loading state                                             */
/* ------------------------------------------------------------------ */

function init() {
  sim = freshSim();

  $("phase-slider").addEventListener("input", function (event) {
    setPhase(Number(event.target.value), true);
  });
  $("preset-in-phase").addEventListener("click", function () { setPhase(0, false); });
  $("preset-quarter").addEventListener("click", function () { setPhase(90, false); });
  $("preset-anti-phase").addEventListener("click", function () { setPhase(180, false); });
  $("toggle-animation").addEventListener("click", function () { setAnimating(!animating); });
  $("wave-canvas").addEventListener("keydown", function (event) {
    if (event.key === "ArrowRight") { event.preventDefault(); setPhase(phaseDeg + 5, false); }
    if (event.key === "ArrowLeft") { event.preventDefault(); setPhase(phaseDeg - 5, false); }
    if (event.key === "Home") { event.preventDefault(); setPhase(0, false); }
    if (event.key === "End") { event.preventDefault(); setPhase(180, false); }
  });
  window.addEventListener("resize", drawWaves);
  if (window.matchMedia) {
    var scheme = window.matchMedia("(prefers-color-scheme: dark)");
    if (scheme.addEventListener) { scheme.addEventListener("change", drawWaves); }
  }

  $("send-burst").addEventListener("click", function () {
    for (var i = 0; i < 6; i += 1) { sendRequest("hot-key", 1); }
  });
  $("send-opposing").addEventListener("click", function () {
    sendRequest("churn-key", 1);
    sendRequest("churn-key", -1);
    logEvent("Opposing pair is pending: step the clock " + COHERENCE_WINDOW + " ticks (or Flush) to watch it cancel with zero upstream calls.");
    renderSim();
  });
  $("send-unique").addEventListener("click", function () {
    for (var i = 0; i < 4; i += 1) {
      uniqueCounter += 1;
      sendRequest("unique-" + uniqueCounter, 1);
    }
    logEvent("Unique keys cannot coalesce or cancel — each will go upstream after the window. That waiting cost with no benefit is the honest loss case.");
    renderSim();
  });
  $("toggle-periodic").addEventListener("click", function () {
    periodicOn = !periodicOn;
    var btn = $("toggle-periodic");
    btn.setAttribute("aria-pressed", periodicOn ? "true" : "false");
    btn.textContent = periodicOn
      ? "Stop periodic hot key"
      : "Start periodic hot key (1 × +1 per tick)";
    logEvent(periodicOn
      ? "Periodic hot key started: one +1 for \"hot-key\" per tick. Run or step the clock — amplitude should form a standing wave, then hits sustain it."
      : "Periodic hot key stopped. Demand gone, the standing wave will decay at refresh and eventually die.");
    renderSim();
  });
  $("step-tick").addEventListener("click", stepTick);
  $("toggle-auto").addEventListener("click", function () { setAuto(autoTimer === null); });
  $("flush-pending").addEventListener("click", function () {
    if (sim.pending.size === 0) {
      logEvent("Flush requested, but nothing is pending.");
    }
    Array.from(sim.pending.keys()).sort().forEach(function (key) {
      flushKey(key, "manual flush");
    });
    renderSim();
  });
  $("reset-sim").addEventListener("click", resetSim);

  if (reducedMotion) { $("motion-note").hidden = false; }
  setPhase(0, false);
  setAnimating(animating);
  logEvent("Simulation ready. No requests yet — try an identical burst, then an opposing pair.");
  renderSim();

  // Small read-only handle for automated checks; not a public API.
  window.__resonanceDemo = {
    phaseDeg: function () { return phaseDeg; },
    summedAmplitude: function () { return summedAmplitude(phaseDeg); },
    stats: function () {
      return {
        tick: sim.tick, requests: sim.requests, upstream: sim.upstream,
        naiveUpstream: sim.requests, served: sim.served,
        cancelled: sim.cancelled, coalesced: sim.coalesced,
        cacheHits: sim.cacheHits, pending: pendingCount(),
        standingKeys: Array.from(sim.standing.keys()).sort()
      };
    }
  };

  // Loading state first, then reveal once everything is wired and drawn.
  window.requestAnimationFrame(function () {
    $("loading").hidden = true;
    $("app").hidden = false;
    drawWaves();
  });
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", init);
} else {
  init();
}
