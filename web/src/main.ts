interface TelemetryPoint {
  tick: number;
  vibration: number | null;
  temp_c: number | null;
  cusum: number;
  ewma: number;
  sensor_ok: boolean;
}

interface ReplayResponse {
  scenario: string;
  state: string;
  onset_tick: number;
  peak_cusum: number;
  peak_temp_c: number;
  sensor_dropouts: number;
  auto_actuated: boolean;
  threshold: number;
  series: TelemetryPoint[];
}

interface DecisionEntry {
  id: number;
  scenario: string;
  operator_id: string;
  decision: string;
  reason: string;
}

let currentScenario = "bearing_drift";
const localDecisions: DecisionEntry[] = [];

function localReplay(scenario: string): ReplayResponse {
  const mu0 = 2.2;
  const k = 0.35;
  const h = 4.5;
  let sPos = 0;
  let ewma = mu0;
  let onset = -1;
  let dropouts = 0;
  const series: TelemetryPoint[] = [];

  for (let t = 0; t < 40; t++) {
    let vib = 2.15 + 0.12 * Math.sin(t * 0.5);
    let tmp = 54.0 + 0.8 * Math.cos(t * 0.3);
    let ok = true;
    if (scenario === "bearing_drift" && t >= 18) {
      vib += (t - 17) * 0.19;
      tmp += (t - 17) * 0.9;
    } else if (scenario === "thermal_spike" && t >= 22) {
      tmp += (t - 21) * 3.8;
      vib += 0.3;
    } else if (scenario === "sensor_dropout" && t >= 15 && t <= 19) {
      ok = false;
    }
    if (!ok) {
      dropouts++;
    } else {
      ewma = 0.25 * vib + 0.75 * ewma;
      sPos = Math.max(0, sPos + (vib - mu0 - k));
      if (onset === -1 && (sPos >= h || tmp >= 88.0)) onset = t;
    }
    series.push({
      tick: t,
      vibration: ok ? Math.round(vib * 100) / 100 : null,
      temp_c: ok ? Math.round(tmp * 10) / 10 : null,
      cusum: Math.round(sPos * 100) / 100,
      ewma: Math.round(ewma * 100) / 100,
      sensor_ok: ok,
    });
  }

  let state = "RUN_NOMINAL";
  if (dropouts >= 3) state = "SENSOR_FAULT_HOLD";
  else if (onset !== -1) state = "PENDING_OPERATOR_HALT";

  return {
    scenario,
    state,
    onset_tick: onset,
    peak_cusum: Math.max(...series.map((p) => p.cusum)),
    peak_temp_c: Math.max(...series.map((p) => p.temp_c ?? 0)),
    sensor_dropouts: dropouts,
    auto_actuated: false,
    threshold: h,
    series,
  };
}

function renderScope(res: ReplayResponse): void {
  const svg = document.getElementById("cusum-svg");
  if (!svg) return;
  const maxC = Math.max(12, res.peak_cusum * 1.15);
  const px = (t: number) => 48 + (t / 39) * 575;
  const pyC = (v: number) => 255 - (v / maxC) * 215;
  const pyV = (v: number) => 255 - (Math.min(8, v) / 8) * 215;

  const threshY = pyC(res.threshold);
  const cusumPts = res.series.map((p) => `${px(p.tick)},${pyC(p.cusum)}`).join(" ");
  const vibPts = res.series
    .filter((p) => p.sensor_ok && p.vibration !== null)
    .map((p) => `${px(p.tick)},${pyV(p.vibration!)}`)
    .join(" ");

  let dropoutRects = "";
  for (const p of res.series) {
    if (!p.sensor_ok) {
      dropoutRects += `<rect x="${px(p.tick) - 5}" y="35" width="10" height="220" fill="#fee2e2" opacity="0.85" />`;
    }
  }

  let onsetLine = "";
  if (res.onset_tick >= 0) {
    const ox = px(res.onset_tick);
    onsetLine = `
      <line x1="${ox}" y1="35" x2="${ox}" y2="255" stroke="#c81e1e" stroke-width="2" stroke-dasharray="4,4" />
      <rect x="${ox - 46}" y="22" width="92" height="20" rx="4" fill="#c81e1e" />
      <text x="${ox}" y="36" text-anchor="middle" font-family="JetBrains Mono" font-size="10.5" font-weight="700" fill="#fff">ONSET t=${res.onset_tick}</text>
    `;
  }

  svg.innerHTML = `
    ${dropoutRects}
    <line x1="48" y1="${threshY}" x2="623" y2="${threshY}" stroke="#c81e1e" stroke-width="2" stroke-dasharray="7,5" />
    <text x="620" y="${threshY - 6}" text-anchor="end" font-family="JetBrains Mono" font-size="10.5" font-weight="700" fill="#c81e1e">HALT ADVISORY h=${res.threshold}</text>
    <polyline points="${vibPts}" fill="none" stroke="#0f766e" stroke-width="2.5" opacity="0.8" />
    <polyline points="${cusumPts}" fill="none" stroke="#d97706" stroke-width="3.5" stroke-linejoin="round" />
    ${onsetLine}
    <line x1="48" y1="255" x2="623" y2="255" stroke="#141414" stroke-width="2" />
    <text x="48" y="278" font-family="JetBrains Mono" font-size="11" fill="#4b4a45">t=0s</text>
    <text x="330" y="278" text-anchor="middle" font-family="JetBrains Mono" font-size="11" fill="#4b4a45">t=20s (Spindle Telemetry Window)</text>
    <text x="623" y="278" text-anchor="end" font-family="JetBrains Mono" font-size="11" fill="#4b4a45">t=39s</text>
  `;
}

function renderReplay(res: ReplayResponse): void {
  const kState = document.getElementById("k-state");
  const kCusum = document.getElementById("k-cusum");
  const onsetTag = document.getElementById("onset-tag");
  const ilBox = document.getElementById("interlock-status-box");

  if (kState) {
    kState.textContent = res.state;
    kState.className = res.state === "RUN_NOMINAL" ? "kval ok" : "kval danger";
  }
  if (kCusum) kCusum.textContent = res.peak_cusum.toFixed(2);
  if (onsetTag) onsetTag.textContent = res.onset_tick >= 0 ? `ONSET: t=${res.onset_tick}s` : "ONSET: NONE";

  if (ilBox) {
    if (res.state === "PENDING_OPERATOR_HALT") {
      ilBox.className = "interlock-box alert";
      ilBox.textContent = `INTERLOCK ARMED: Anomaly onset at t=${res.onset_tick}s (CUSUM=${res.peak_cusum.toFixed(2)}, Temp=${res.peak_temp_c}°C). Spindle NOT auto-stopped — awaiting human operator sign-off.`;
    } else if (res.state === "SENSOR_FAULT_HOLD") {
      ilBox.className = "interlock-box alert";
      ilBox.textContent = `SENSOR FAULT HOLD: ${res.sensor_dropouts} consecutive telemetry dropouts detected. Refusing to hallucinate interpolated vibration — operator inspection required.`;
    } else {
      ilBox.className = "interlock-box ok";
      ilBox.textContent = `RUN NOMINAL: 0 false alarms across 40 samples (Peak CUSUM ${res.peak_cusum.toFixed(2)} < ${res.threshold}).`;
    }
  }
  renderScope(res);
}

function renderHistory(entries: DecisionEntry[]): void {
  const el = document.getElementById("decision-log");
  if (!el) return;
  if (entries.length === 0) {
    el.innerHTML = `<div class="dlog-item">No operator sign-offs recorded yet. Click Confirm Controlled Halt or Override to sign.</div>`;
    return;
  }
  el.innerHTML = entries
    .slice(0, 4)
    .map(
      (e) => `<div class="dlog-item"><strong>#${e.id} [${e.operator_id}]</strong> ${e.decision} · ${e.scenario}</div>`
    )
    .join("");
}

async function runReplay(): Promise<void> {
  try {
    const r = await fetch("/api/replay", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ scenario: currentScenario }),
    });
    if (!r.ok) throw new Error("offline");
    renderReplay((await r.json()) as ReplayResponse);
  } catch {
    renderReplay(localReplay(currentScenario));
  }
}

async function sendDecision(decision: string): Promise<void> {
  const payload = {
    scenario: currentScenario,
    operator_id: "OP-SHIFT-A",
    decision,
    reason: `Operator signed ${decision} for ${currentScenario}`,
  };
  try {
    const r = await fetch("/api/confirm", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!r.ok) throw new Error("offline");
    const data = (await r.json()) as { history: DecisionEntry[] };
    renderHistory(data.history);
  } catch {
    localDecisions.unshift({ id: localDecisions.length + 1, ...payload });
    renderHistory(localDecisions);
  }
}

document.querySelectorAll<HTMLButtonElement>("[data-sc]").forEach((btn) => {
  btn.addEventListener("click", () => {
    currentScenario = btn.dataset.sc || "bearing_drift";
    document.querySelectorAll("[data-sc]").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    void runReplay();
  });
});

document.getElementById("btn-confirm-halt")?.addEventListener("click", () => void sendDecision("CONFIRM_CONTROLLED_HALT"));
document.getElementById("btn-override")?.addEventListener("click", () => void sendDecision("OVERRIDE_CONTINUE_MONITOR"));

renderHistory(localDecisions);
void runReplay();
