(() => {
  let appState = null;
  let selectedTripId = null;
  let activeDemoIdx = 0;
  let autoPollTimer = null;
  const stopsCache = new Map();

  const $ = (id) => document.getElementById(id);
  const KEY_STORAGE = "fog_mode_railradar_key";

  const FRIENDLY_DEMO_STEPS = [
    {
      title: "1. Live NTES ping",
      subtitle: "12003 +20m late -> On track",
    },
    {
      title: "2. Fog corridor (40m gap)",
      subtitle: "Updates stop -> Watch",
    },
    {
      title: "3. 25m left, >45m stale",
      subtitle: "Urgency -> High risk + backups",
    },
    {
      title: "4. Crosses Ghaziabad (+10m)",
      subtitle: "2 checks confirm -> Recovered!",
    },
  ];

  const POPULAR_INDIA_PRESETS = [
    {
      name: "Vande Bharat: Varanasi -> New Delhi -> Katra",
      l1_service: "22435 — New Delhi - Varanasi Vande Bharat Express",
      l1_origin: "Varanasi Jn (BSB)",
      l1_dest: "New Delhi (NDLS)",
      l1_dep: "15:00",
      l1_arr: "23:00",
      l2_service: "22439 — New Delhi - Shri Mata Vaishno Devi Katra Vande Bharat Express",
      l2_dest: "Shri Mata Vaishno Devi Katra (SVDK)",
      l2_dep: "06:00",
      transfer_p90: "20",
      now: "22:30",
      initial_delay: "15",
    },
    {
      name: "Mumbai -> New Delhi -> Chandigarh",
      l1_service: "12951 — Mumbai Central - New Delhi Rajdhani",
      l1_origin: "Mumbai Central (MMCT)",
      l1_dest: "New Delhi (NDLS)",
      l1_dep: "17:00",
      l1_arr: "08:32",
      l2_service: "12005 — New Delhi - Kalka Shatabdi",
      l2_dest: "Chandigarh (CDG)",
      l2_dep: "09:15",
      transfer_p90: "12",
      now: "08:05",
      initial_delay: "22",
    },
    {
      name: "Howrah -> Prayagraj -> New Delhi",
      l1_service: "12301 — Howrah - New Delhi Rajdhani",
      l1_origin: "Howrah Jn (HWH)",
      l1_dest: "Prayagraj Jn (PRYJ)",
      l1_dep: "16:50",
      l1_arr: "04:43",
      l2_service: "22435 — Prayagraj - New Delhi Vande Bharat",
      l2_dest: "New Delhi (NDLS)",
      l2_dep: "16:30",
      transfer_p90: "20",
      now: "04:10",
      initial_delay: "30",
    },
    {
      name: "Chennai -> Bengaluru -> Mysuru (Vande Bharat)",
      l1_service: "20607 — Chennai Central - Mysuru Vande Bharat Express",
      l1_origin: "Puratchi Thalaivar Dr. MGR Chennai Central (MAS)",
      l1_dest: "KSR Bengaluru City Jn (SBC)",
      l1_dep: "05:50",
      l1_arr: "10:20",
      l2_service: "12614 — Tippu Express",
      l2_dest: "Mysuru Jn (MYS)",
      l2_dep: "11:00",
      transfer_p90: "12",
      now: "09:50",
      initial_delay: "25",
    },
  ];

  const CONFIDENCE_COPY = {
    comfortable: "Plenty of time",
    good: "Likely catchable",
    tight: "Tight connection",
  };

  function fmtMin(m) {
    const total = ((Math.round(m) % 1440) + 1440) % 1440;
    const hh = String(Math.floor(total / 60)).padStart(2, "0");
    const mm = String(total % 60).padStart(2, "0");
    return `${hh}:${mm}`;
  }

  async function api(url, opts = {}) {
    const res = await fetch(url, {
      headers: { "Content-Type": "application/json" },
      ...opts,
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || "Request failed");
    }
    return data;
  }

  function extractStationCode(raw) {
    const text = String(raw || "").trim();
    const paren = text.match(/\(([A-Za-z0-9]{1,6})\)\s*$/);
    if (paren) return paren[1].toUpperCase();
    return text.toUpperCase();
  }

  function extractTrainNumber(raw) {
    const text = String(raw || "").trim();
    const m = text.match(/^(\d{4,5})\b/);
    return m ? m[1] : text.split(/\s+/)[0];
  }

  async function fetchTrainStops(trainNum) {
    const clean = extractTrainNumber(trainNum);
    if (!clean) return [];
    if (stopsCache.has(clean)) return stopsCache.get(clean);
    try {
      const res = await api(`/api/india/train/${encodeURIComponent(clean)}/stops`);
      const stops = res.stops || [];
      stopsCache.set(clean, { stops, source: res.source });
      return stopsCache.get(clean);
    } catch {
      return { stops: [], source: "none" };
    }
  }

  async function applyStopTimesForForm(form) {
    const hint = $("modal-hint");
    const l1Num = extractTrainNumber(form.querySelector('input[name="l1_service"]').value);
    const l2Num = extractTrainNumber(form.querySelector('input[name="l2_service"]').value);
    const origCode = extractStationCode(form.querySelector('input[name="l1_origin"]').value);
    const hubCode = extractStationCode(form.querySelector('input[name="l1_dest"]').value);

    const updates = [];
    const l1Info = await fetchTrainStops(l1Num);
    if (l1Info.stops && l1Info.stops.length > 0) {
      const origStop = l1Info.stops.find((s) => s.code === origCode);
      const hubStop = l1Info.stops.find((s) => s.code === hubCode);
      if (origStop && origStop.dep) {
        form.querySelector('input[name="l1_dep"]').value = origStop.dep;
        updates.push(`${l1Num} dep ${origCode} ${origStop.dep}`);
      }
      if (hubStop && (hubStop.arr || hubStop.dep)) {
        form.querySelector('input[name="l1_arr"]').value = hubStop.arr || hubStop.dep;
        updates.push(`${l1Num} arr ${hubCode} ${hubStop.arr || hubStop.dep}`);
      }
    }

    const l2Info = await fetchTrainStops(l2Num);
    if (l2Info.stops && l2Info.stops.length > 0) {
      const hubStop2 = l2Info.stops.find((s) => s.code === hubCode);
      if (hubStop2 && (hubStop2.dep || hubStop2.arr)) {
        form.querySelector('input[name="l2_dep"]').value = hubStop2.dep || hubStop2.arr;
        updates.push(`${l2Num} dep ${hubCode} ${hubStop2.dep || hubStop2.arr}`);
      }
    }

    if (hint) {
      hint.textContent = updates.length
        ? `Auto-filled station timings: ${updates.join(" • ")}`
        : "Tip: you can adjust any departure or arrival time manually to match your ticket.";
    }
  }

  function attachAsyncAutocomplete({ input, fetchItems, renderRow, onSelect }) {
    const wrap = input.closest(".station-field");
    if (!wrap || wrap.querySelector(".station-dropdown")) return;

    const dropdown = document.createElement("div");
    dropdown.className = "station-dropdown hidden";
    wrap.appendChild(dropdown);

    let items = [];
    let activeIdx = -1;
    let timer = null;

    function closeDropdown() {
      dropdown.classList.add("hidden");
      activeIdx = -1;
    }

    function draw() {
      if (items.length === 0) {
        closeDropdown();
        return;
      }
      dropdown.innerHTML = items
        .map(
          (item, i) => `
            <button type="button" class="station-opt ${i === activeIdx ? "active" : ""}" data-idx="${i}">
              ${renderRow(item)}
            </button>`
        )
        .join("");
      dropdown.classList.remove("hidden");

      dropdown.querySelectorAll(".station-opt").forEach((btn) => {
        btn.addEventListener("mousedown", (e) => {
          e.preventDefault();
          onSelect(items[Number(btn.dataset.idx)], input);
          closeDropdown();
        });
      });
    }

    async function runSearch(rawQuery) {
      const cleanQ = rawQuery
        .trim()
        .replace(/\s*\([A-Za-z0-9]+\)$/, "")
        .replace(/\s+—.*$/, "");
      items = await fetchItems(cleanQ);
      draw();
    }

    input.addEventListener("focus", () => runSearch(input.value));
    input.addEventListener("input", () => {
      activeIdx = -1;
      clearTimeout(timer);
      timer = setTimeout(() => runSearch(input.value), 100);
    });
    input.addEventListener("blur", () => setTimeout(closeDropdown, 150));
    input.addEventListener("keydown", (e) => {
      if (dropdown.classList.contains("hidden")) return;
      if (e.key === "ArrowDown") {
        e.preventDefault();
        activeIdx = Math.min(items.length - 1, activeIdx + 1);
        draw();
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        activeIdx = Math.max(0, activeIdx - 1);
        draw();
      } else if (e.key === "Enter" && activeIdx >= 0 && items[activeIdx]) {
        e.preventDefault();
        onSelect(items[activeIdx], input);
        closeDropdown();
      } else if (e.key === "Escape") {
        closeDropdown();
      }
    });
  }

  async function lookupStationLabel(code) {
    if (!code) return "";
    try {
      const res = await api(`/api/india/stations?q=${encodeURIComponent(code)}&limit=1`);
      const st = (res.stations || [])[0];
      return st ? `${st.name} (${st.code})` : code;
    } catch {
      return code;
    }
  }

  function setupStationAutocomplete() {
    const form = $("new-trip-form");

    document.querySelectorAll(".station-input").forEach((input) => {
      attachAsyncAutocomplete({
        input,
        fetchItems: async (q) => {
          const data = await api(`/api/india/stations?q=${encodeURIComponent(q)}&limit=12`);
          return data.stations || [];
        },
        renderRow: (st) => `
          <span>
            <span>${st.name}</span>
            ${st.state ? `<span class="station-opt-meta">${st.state}</span>` : ""}
          </span>
          <span class="station-opt-code">${st.code}</span>`,
        onSelect: async (st, el) => {
          el.value = `${st.name} (${st.code})`;
          if (form) await applyStopTimesForForm(form);
        },
      });
    });

    document.querySelectorAll(".train-input").forEach((input) => {
      attachAsyncAutocomplete({
        input,
        fetchItems: async (q) => {
          const data = await api(`/api/india/trains?q=${encodeURIComponent(q)}&limit=12`);
          return data.trains || [];
        },
        renderRow: (tr) => `
          <span>
            <span>${tr.name}</span>
            <span class="station-opt-meta mono">${tr.from} &rarr; ${tr.to}${tr.dep ? ` &middot; ${tr.dep}–${tr.arr}` : ""}</span>
          </span>
          <span class="station-opt-code">${tr.number}</span>`,
        onSelect: async (tr, el) => {
          el.value = `${tr.number} — ${tr.name}`;
          if (!form) return;
          if (el.dataset.leg === "1") {
            if (tr.from) form.querySelector('input[name="l1_origin"]').value = await lookupStationLabel(tr.from);
            if (tr.to) form.querySelector('input[name="l1_dest"]').value = await lookupStationLabel(tr.to);
            if (tr.dep) form.querySelector('input[name="l1_dep"]').value = tr.dep;
            if (tr.arr) form.querySelector('input[name="l1_arr"]').value = tr.arr;
          } else if (el.dataset.leg === "2") {
            if (tr.to) form.querySelector('input[name="l2_dest"]').value = await lookupStationLabel(tr.to);
            if (tr.dep) form.querySelector('input[name="l2_dep"]').value = tr.dep;
          }
          await applyStopTimesForForm(form);
        },
      });
    });
  }

  function renderPresets() {
    const el = $("preset-routes");
    const form = $("new-trip-form");
    if (!el || !form) return;
    el.innerHTML = POPULAR_INDIA_PRESETS.map(
      (p, idx) => `<button type="button" class="preset-chip" data-idx="${idx}">${p.name}</button>`
    ).join("");
    el.querySelectorAll(".preset-chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        const p = POPULAR_INDIA_PRESETS[Number(btn.dataset.idx)];
        form.querySelector('input[name="l1_service"]').value = p.l1_service;
        form.querySelector('input[name="l1_origin"]').value = p.l1_origin;
        form.querySelector('input[name="l1_dest"]').value = p.l1_dest;
        form.querySelector('input[name="l1_dep"]').value = p.l1_dep;
        form.querySelector('input[name="l1_arr"]').value = p.l1_arr;
        form.querySelector('input[name="l2_service"]').value = p.l2_service;
        form.querySelector('input[name="l2_dest"]').value = p.l2_dest;
        form.querySelector('input[name="l2_dep"]').value = p.l2_dep;
        form.querySelector('select[name="transfer_p90"]').value = p.transfer_p90;
        form.querySelector('input[name="now"]').value = p.now;
        form.querySelector('input[name="initial_delay"]').value = p.initial_delay;
        const hint = $("modal-hint");
        if (hint) hint.textContent = `Loaded preset: ${p.name}`;
      });
    });
  }

  function buildPlainExplanation(ev) {
    const depStr = fmtMin(ev.leg2_dep_min);
    const etaStr = fmtMin(ev.eta_min);
    const walkStr = `${Math.round(ev.transfer_p90_min)} min`;

    if (ev.leg2_cancelled) {
      return `Your connecting train is marked CANCELLED, so this connection is impossible regardless of Train 1's arrival time. Check the backup trains below.`;
    }
    if (ev.ts_missing || ev.delay_known === null) {
      return `No live updates have arrived for your first train yet, so we allow a wide ±${Math.round(ev.sigma_min)} min buffer around its scheduled ${etaStr} arrival.`;
    }
    if (ev.escalated_by_urgency) {
      const minsLeft = Math.max(0, Math.round(ev.leg2_dep_min - ev.now_min));
      return `No update for ${Math.round(ev.age_min)} minutes and your second train leaves in ${minsLeft} minutes (${depStr}). With stale info this close to departure, it's safer to line up a backup.`;
    }
    if (ev.age_min >= 20) {
      return `Your train was last reported ${Math.round(ev.delay_known)} min late (${Math.round(ev.age_min)} min ago). Because updates have gone quiet, your actual arrival could easily swing by ±${Math.round(ev.sigma_min)} min — shrinking your ${walkStr} walk margin before ${depStr}.`;
    }
    if (ev.margin_min >= 0) {
      return `Your first train is expected at ${etaStr} (+${Math.round(ev.projected_delay_min)} min) with fresh updates. After a ${walkStr} station transfer, you still have a ${Math.round(ev.margin_min)}-minute cushion before ${depStr}.`;
    }
    return `Your first train is expected at ${etaStr} (+${Math.round(ev.projected_delay_min)} min). With a ${walkStr} station transfer, you're projected to reach the platform ${Math.abs(Math.round(ev.margin_min))} min after ${depStr}.`;
  }

  function buildActionTip(ev) {
    const topBackup = ev.fallbacks && ev.fallbacks[0];
    const backupStr = topBackup
      ? `Next reachable backup: <strong>${topBackup.service_id}</strong> at <span class="mono">${topBackup.dep}</span> (Platform ${topBackup.platform || "?"}, ${Math.round(topBackup.catch_prob * 100)}% chance).`
      : "Keep an eye on station announcements for unreserved/alternative trains.";

    if (ev.state === "SAFE") {
      return `<strong>What to do:</strong> Nothing to worry about yet. Proceed as planned and check once more 45 min before arrival.`;
    }
    if (ev.state === "WATCH") {
      return `<strong>What to do:</strong> Don't panic yet, just stay ready at the door as you approach the junction. ${backupStr}`;
    }
    return `<strong>What to do:</strong> Prepare a backup now before seats fill up. ${backupStr}`;
  }

  function statusSummaryCopy(ev) {
    if (ev.state === "SAFE") {
      return { badge: "ON TRACK", headline: "You should make your connecting train" };
    }
    if (ev.state === "WATCH") {
      return { badge: "KEEP AN EYE ON IT", headline: "Connection is getting tight" };
    }
    return { badge: "LIKELY TO MISS", headline: "High risk — check a backup train" };
  }

  function renderTimeline(ev) {
    const svg = $("timeline-svg");
    const W = 640;
    const padL = 36;
    const padR = 36;
    const plotW = W - padL - padR;

    const readyMean = ev.eta_min + ev.transfer_p90_min;
    const bandHalf = 1.5 * ev.sigma_min;
    const earlyReady = readyMean - bandHalf;
    const lateReady = readyMean + bandHalf;
    const cutoff = ev.leg2_dep_min;

    const minT = Math.min(ev.eta_min - 10, earlyReady - 8, cutoff - 25);
    const maxT = Math.max(lateReady + 10, cutoff + 18);
    const span = Math.max(30, maxT - minT);
    const toX = (t) => padL + ((t - minT) / span) * plotW;

    const colors = {
      SAFE: { fill: "rgba(20, 108, 67, 0.22)", stroke: "#146c43" },
      WATCH: { fill: "rgba(217, 119, 6, 0.28)", stroke: "#9a5b00" },
      AT_RISK: { fill: "rgba(180, 35, 24, 0.26)", stroke: "#b42318" },
    }[ev.state] || { fill: "rgba(20, 108, 67, 0.22)", stroke: "#146c43" };

    const etaX = toX(ev.eta_min);
    const readyX = toX(readyMean);
    const bandL = Math.max(padL, toX(earlyReady));
    const bandR = Math.min(W - padR, toX(lateReady));
    const cutoffX = toX(cutoff);

    let ticks = "";
    for (let i = 0; i <= 4; i++) {
      const t = minT + (span * i) / 4;
      const x = toX(t);
      ticks += `<line x1="${x.toFixed(1)}" y1="100" x2="${x.toFixed(1)}" y2="105" stroke="#b9b2a5" />`;
      ticks += `<text x="${x.toFixed(1)}" y="121" text-anchor="middle" font-size="11" fill="#5d6269" font-family="ui-monospace, monospace">${fmtMin(t)}</text>`;
    }

    svg.innerHTML = `
      <line x1="${padL}" y1="68" x2="${W - padR}" y2="68" stroke="#d5cfc4" stroke-width="3" stroke-linecap="round" />
      <line x1="${etaX.toFixed(1)}" y1="68" x2="${readyX.toFixed(1)}" y2="68" stroke="#64748b" stroke-width="4" stroke-dasharray="4 3" />
      <rect x="${bandL.toFixed(1)}" y="52" width="${Math.max(6, bandR - bandL).toFixed(1)}" height="32" rx="8" fill="${colors.fill}" stroke="${colors.stroke}" stroke-width="1.5" />
      <circle cx="${etaX.toFixed(1)}" cy="68" r="5.5" fill="#181a1c" />
      <text x="${etaX.toFixed(1)}" y="34" text-anchor="middle" font-size="11" font-weight="600" fill="#181a1c">Train 1 arrives</text>
      <text x="${etaX.toFixed(1)}" y="47" text-anchor="middle" font-size="11" fill="#5d6269" font-family="ui-monospace, monospace">${fmtMin(ev.eta_min)}</text>

      <circle cx="${readyX.toFixed(1)}" cy="68" r="5" fill="${colors.stroke}" />
      <text x="${readyX.toFixed(1)}" y="96" text-anchor="middle" font-size="10.5" fill="${colors.stroke}" font-weight="600">At Platform 2 (~${fmtMin(readyMean)})</text>

      <line x1="${cutoffX.toFixed(1)}" y1="20" x2="${cutoffX.toFixed(1)}" y2="100" stroke="#181a1c" stroke-width="2.2" stroke-dasharray="5 3" />
      <rect x="${(cutoffX - 58).toFixed(1)}" y="6" width="116" height="20" rx="5" fill="#181a1c" />
      <text x="${cutoffX.toFixed(1)}" y="20" text-anchor="middle" font-size="11" font-weight="700" fill="#ffffff">Train 2 leaves ${fmtMin(cutoff)}</text>

      <line x1="${padL}" y1="100" x2="${W - padR}" y2="100" stroke="#d5cfc4" />
      ${ticks}
    `;

    $("timeline-legend").textContent =
      `Shaded band = likely platform arrival (${fmtMin(earlyReady)}–${fmtMin(lateReady)})`;
  }

  function renderDistributionChart(ev) {
    const svg = $("dist-svg");
    const W = 640;
    const H = 185;
    const padL = 32;
    const padR = 24;
    const padT = 22;
    const padB = 32;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const mean = ev.eta_min + ev.transfer_p90_min;
    const sigma = Math.max(1.5, ev.sigma_min);
    const cutoff = ev.leg2_dep_min;

    const minX = Math.min(mean - 3.5 * sigma, cutoff - 15);
    const maxX = Math.max(mean + 3.5 * sigma, cutoff + 15);
    const span = Math.max(20, maxX - minX);

    const toX = (t) => padL + ((t - minX) / span) * plotW;
    const pdf = (t) => {
      const z = (t - mean) / sigma;
      return Math.exp(-0.5 * z * z) / (sigma * Math.sqrt(2 * Math.PI));
    };
    const peak = pdf(mean);
    const toY = (d) => padT + plotH - (d / peak) * (plotH - 12);

    const samples = 110;
    let curvePts = [];
    let missPts = [];
    for (let i = 0; i <= samples; i++) {
      const t = minX + (span * i) / samples;
      const x = toX(t);
      const y = toY(pdf(t));
      curvePts.push(`${x.toFixed(1)},${y.toFixed(1)}`);
      if (t >= cutoff) {
        missPts.push(`${x.toFixed(1)},${y.toFixed(1)}`);
      }
    }

    const baseLineY = padT + plotH;
    const cutoffX = toX(cutoff);
    const meanX = toX(mean);

    const fillColors = {
      SAFE: "rgba(20, 108, 67, 0.22)",
      WATCH: "rgba(217, 119, 6, 0.28)",
      AT_RISK: "rgba(180, 35, 24, 0.30)",
    };
    const strokeColors = {
      SAFE: "#146c43",
      WATCH: "#9a5b00",
      AT_RISK: "#b42318",
    };

    let missArea = "";
    if (missPts.length > 0) {
      const startY = toY(pdf(cutoff));
      const endX = toX(minX + span);
      missArea = `<polygon points="${cutoffX.toFixed(1)},${baseLineY} ${cutoffX.toFixed(1)},${startY.toFixed(1)} ${missPts.join(" ")} ${endX.toFixed(1)},${baseLineY}" fill="${fillColors[ev.state] || fillColors.WATCH}" />`;
    }

    let ticksSvg = "";
    for (let i = 0; i <= 5; i++) {
      const t = minX + (span * i) / 5;
      const x = toX(t);
      ticksSvg += `<line x1="${x}" y1="${baseLineY}" x2="${x}" y2="${baseLineY + 5}" stroke="#b8b2a6" />`;
      ticksSvg += `<text x="${x}" y="${baseLineY + 19}" text-anchor="middle" font-size="11" fill="#61656b" font-family="ui-monospace, monospace">${fmtMin(t)}</text>`;
    }

    svg.innerHTML = `
      <line x1="${padL}" y1="${baseLineY}" x2="${W - padR}" y2="${baseLineY}" stroke="#c9c3b8" stroke-width="1.5" />
      ${missArea}
      <polyline fill="none" stroke="${strokeColors[ev.state] || "#181a1c"}" stroke-width="2.5" points="${curvePts.join(" ")}" />
      <line x1="${meanX.toFixed(1)}" y1="${padT}" x2="${meanX.toFixed(1)}" y2="${baseLineY}" stroke="#6b7280" stroke-dasharray="3 3" />
      <text x="${meanX.toFixed(1)}" y="${padT - 5}" text-anchor="middle" font-size="10.5" fill="#374151">Expected ${fmtMin(mean)}</text>
      <line x1="${cutoffX.toFixed(1)}" y1="${padT}" x2="${cutoffX.toFixed(1)}" y2="${baseLineY}" stroke="#181a1c" stroke-width="2" stroke-dasharray="5 3" />
      <text x="${Math.min(W - 60, Math.max(60, cutoffX)).toFixed(1)}" y="${padT + 12}" text-anchor="${cutoffX > W - 120 ? "end" : "start"}" dx="${cutoffX > W - 120 ? -6 : 6}" font-size="11" font-weight="700" fill="#181a1c">Train 2 ${fmtMin(cutoff)}</text>
      ${ticksSvg}
    `;

    $("chart-caption").textContent = `shaded tail = ${(ev.p_miss * 100).toFixed(1)}% miss risk`;
  }

  function render() {
    if (!appState) return;

    if (appState.catalog_stats) {
      $("catalog-subtitle").textContent =
        `Covers ${appState.catalog_stats.stations.toLocaleString()} stations & ${appState.catalog_stats.trains.toLocaleString()} trains across India — know if you'll make your connection even when updates go quiet`;
    }

    $("clock-readout").textContent = appState.now;
    $("input-now").value = appState.now;

    const stepsEl = $("demo-steps");
    stepsEl.innerHTML = appState.demo_steps
      .map((s, idx) => {
        const copy = FRIENDLY_DEMO_STEPS[idx] || { title: s.title, subtitle: s.now };
        return `
          <button class="demo-step-btn ${idx === activeDemoIdx ? "active" : ""}" data-step="${idx}" type="button">
            <span class="demo-step-title">${copy.title}</span>
            <span class="demo-step-note">${copy.subtitle} &middot; ${s.now}</span>
          </button>`;
      })
      .join("");
    stepsEl.querySelectorAll(".demo-step-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        activeDemoIdx = Number(btn.dataset.step);
        appState = await api(`/api/demo/step/${activeDemoIdx}`, { method: "POST" });
        render();
      });
    });

    const trips = appState.trips || [];
    if (!selectedTripId || !trips.find((t) => t.trip_id === selectedTripId)) {
      selectedTripId = trips[0] ? trips[0].trip_id : null;
    }

    $("trip-tabs").innerHTML = trips.length > 1
      ? trips
          .map((t) => {
            const st = t.evaluation ? t.evaluation.state : t.current_state;
            const shortState = st === "SAFE" ? "On track" : st === "WATCH" ? "Tight" : "At risk";
            return `
              <button class="trip-tab ${t.trip_id === selectedTripId ? "active" : ""}" data-id="${t.trip_id}" type="button">
                <span>${t.label}</span>
                <span class="state-badge state-${st}" style="padding:1px 7px; font-size:0.72rem;">${shortState}</span>
              </button>`;
          })
          .join("")
      : "";
    $("trip-tabs").querySelectorAll(".trip-tab").forEach((btn) => {
      btn.addEventListener("click", () => {
        selectedTripId = btn.dataset.id;
        render();
      });
    });

    const trip = trips.find((t) => t.trip_id === selectedTripId);
    if (!trip) return;
    const ev = trip.evaluation;
    const summary = statusSummaryCopy(ev);

    $("status-banner").className = `status-banner ${ev.state}`;
    const badge = $("state-badge");
    badge.textContent = summary.badge;
    badge.className = `state-badge state-${ev.state}`;
    $("status-headline").textContent = summary.headline;
    $("reason-line").textContent = buildPlainExplanation(ev);

    const tipEl = $("action-tip");
    tipEl.className = `action-tip ${ev.state}`;
    tipEl.innerHTML = buildActionTip(ev);

    const catchPct = Math.max(0, Math.min(100, Math.round((1 - ev.p_miss) * 100)));
    $("catch-chance").textContent = `${catchPct}%`;
    $("header-signal").className = `signal-dot ${ev.state}`;

    $("trip-label").textContent = trip.label;
    $("delete-trip-btn").classList.toggle("hidden", trips.length <= 1);
    $("trip-legs").textContent =
      `Train 1 (${trip.leg1.service_id}) scheduled ${fmtMin(trip.leg1.sched_arr_min)}` +
      `  •  ${Math.round(trip.transfer_p90_min)} min walk` +
      `  •  Train 2 (${trip.leg2.service_id}) leaves ${fmtMin(trip.leg2.sched_dep_min)}`;

    $("m-eta").textContent = ev.eta;
    $("m-delay").textContent =
      ev.delay_known === null
        ? "no live delay yet"
        : `+${Math.round(ev.projected_delay_min)} min late (due ${fmtMin(trip.leg1.sched_arr_min)})`;
    $("m-age").textContent =
      ev.delay_known === null
        ? "Waiting"
        : ev.age_min < 2
          ? "Just now"
          : `${Math.round(ev.age_min)}m ago`;
    $("m-sigma").textContent = `arrival swing ±${Math.round(ev.sigma_min)}m`;
    $("m-transfer").textContent = `${Math.round(trip.transfer_p90_min)} min`;
    $("m-trend").textContent =
      ev.trend_per_min > 0.05
        ? `delay growing (+${ev.trend_per_min.toFixed(1)}m/min)`
        : "safe 90th-percentile walk";
    $("m-margin").textContent =
      ev.margin_min >= 0 ? `+${Math.round(ev.margin_min)} min` : `${Math.round(ev.margin_min)} min`;
    $("m-leg2").textContent = `before ${ev.leg2_dep} Train 2`;

    $("input-delay").value = trip.last_delay !== null ? trip.last_delay : "";
    $("input-leg2-delay").value = trip.leg2.delay_min || 0;
    if ($("input-leg2-cancelled")) {
      $("input-leg2-cancelled").checked = Boolean(trip.leg2.cancelled);
    }

    renderTimeline(ev);
    renderDistributionChart(ev);

    const fbEl = $("fallbacks-list");
    if (ev.state === "SAFE") {
      fbEl.innerHTML = `<div class="muted small">You're on track for your booked Train 2 — backup trains appear automatically if risk rises to Watch or At Risk.</div>`;
    } else if (!ev.fallbacks || ev.fallbacks.length === 0) {
      fbEl.innerHTML = `<div class="muted small">No later departures leave after ${fmtMin(ev.eta_min + ev.transfer_p90_min + ev.sigma_min)} today.</div>`;
    } else {
      fbEl.innerHTML = ev.fallbacks
        .map((fb) => {
          const label = CONFIDENCE_COPY[fb.confidence] || fb.confidence;
          return `
            <div class="fallback-item">
              <div>
                <div style="font-weight:700;">
                  <span class="mono">${fb.dep}</span> &rarr; <span class="mono">${fb.arr}</span>
                  <span class="muted small" style="font-weight:500;">(${fb.service_id})</span>
                </div>
                <div class="small muted">Platform ${fb.platform || "?"} &middot; ${Math.round(fb.slack_min)} min extra cushion</div>
              </div>
              <div style="text-align:right;">
                <span class="conf-pill conf-${fb.confidence}">${label}</span>
                <div class="small mono muted" style="margin-top:3px;">${Math.round(fb.catch_prob * 100)}% chance</div>
              </div>
            </div>`;
        })
        .join("");
    }

    const cancelled = (appState.board || [])
      .filter((b) => b.cancelled)
      .map((b) => `${b.service_id} at ${b.dep}`);
    $("board-summary").textContent = cancelled.length
      ? `Skipped cancelled train: ${cancelled.join(", ")}.`
      : "";

    const provider = appState.live_provider;
    $("live-provider-pill").textContent = provider ? `Live: ${provider}` : "Offline catalog";
    const lf = appState.last_live_feed;
    if (lf) {
      if (lf.raw_ok && lf.delay_min !== null) {
        $("live-feed-feedback").textContent =
          `Train ${lf.train_number}: +${lf.delay_min}m delay` +
          (lf.current_station ? ` • ${lf.current_station}` : "") +
          (lf.status_text ? ` (${lf.status_text})` : "");
      } else {
        $("live-feed-feedback").textContent =
          `Live API returned no delay (${lf.error || "feed quiet"}) — uncertainty stays wide.`;
      }
    } else {
      $("live-feed-feedback").textContent = provider
        ? "Connected — live station search, full train schedules & running status active."
        : "Optional: paste a free RailRadar key (rg_...) to pull live running delays for any train.";
    }

    const alerts = appState.alerts || [];
    $("sns-count").textContent = `${alerts.length} ${alerts.length === 1 ? "alert" : "alerts"}`;
    $("alerts-list").innerHTML =
      alerts.length === 0
        ? `<div class="muted small">No alerts sent yet. You'll only hear from us if your connection becomes risky, slips by 10+ minutes, or recovers.</div>`
        : alerts
            .map((a) => {
              const kindTitle =
                a.Attributes.kind === "RECOVERED"
                  ? "Good news — back on track"
                  : a.Attributes.kind === "SLIP"
                    ? "Further delay warning"
                    : a.Attributes.to_state === "AT_RISK"
                      ? "Likely to miss connection"
                      : "Connection getting tight";
              return `
                <div class="alert-card ${a.Attributes.to_state}">
                  <div class="alert-meta">
                    <span>Sent via AWS SNS</span>
                    <span class="mono">${a.Attributes.sent_at}</span>
                  </div>
                  <div class="alert-title">${kindTitle}</div>
                  <pre class="alert-msg">${a.Message}</pre>
                </div>`;
            })
            .join("");

    const ddbFields = [
      ["current_state", trip.current_state],
      ["last_alerted_state", trip.last_alerted_state ?? "null"],
      ["last_alerted_eta", trip.last_alerted_eta ?? "null"],
      ["last_delay", trip.last_delay !== null ? `${trip.last_delay}m` : "null"],
      ["last_update", trip.last_update ?? "null"],
      ["prev_delay", trip.prev_delay !== null ? `${trip.prev_delay}m` : "null"],
      ["below_count", String(trip.below_count ?? trip.downgrade_streak ?? 0)],
      ["last_p_miss", trip.last_p_miss !== null ? `${(trip.last_p_miss * 100).toFixed(1)}%` : "null"],
      ["trip_id", trip.trip_id],
    ];
    $("ddb-state").innerHTML = ddbFields
      .map(([k, v]) => `<div class="kv-item"><span class="kv-key">${k}</span><span class="kv-val">${v}</span></div>`)
      .join("");

    const hist = appState.history || [];
    $("check-history").innerHTML = hist
      .map(
        (h) => `
        <div class="history-item">
          <div>
            <span class="mono" style="font-weight:600;">${h.now}</span>
            <span>${h.note}</span>
          </div>
          <div class="mono" style="white-space:nowrap;">
            ${(h.p_miss * 100).toFixed(0)}% miss &rarr; ${h.state}
          </div>
        </div>`
      )
      .join("");
  }

  async function init() {
    const savedKey = localStorage.getItem(KEY_STORAGE) || "";
    if (savedKey) {
      $("railradar-key-input").value = savedKey;
      try {
        await api("/api/rail/config", {
          method: "POST",
          body: JSON.stringify({ railradar_key: savedKey }),
        });
      } catch {
        // Ignore if offline
      }
    }

    renderPresets();
    setupStationAutocomplete();
    appState = await api("/api/state");
    render();

    $("reset-demo-btn").addEventListener("click", async () => {
      activeDemoIdx = 0;
      appState = await api("/api/demo/reset", { method: "POST" });
      render();
    });

    $("delete-trip-btn").addEventListener("click", async () => {
      if (!selectedTripId) return;
      await api(`/api/trips/${selectedTripId}`, { method: "DELETE" });
      selectedTripId = null;
      appState = await api("/api/state");
      render();
    });

    $("auto-poll-checkbox").addEventListener("change", (e) => {
      clearInterval(autoPollTimer);
      autoPollTimer = null;
      if (e.target.checked) {
        autoPollTimer = setInterval(async () => {
          activeDemoIdx = -1;
          appState = await api("/api/clock/advance", {
            method: "POST",
            body: JSON.stringify({ minutes: 2 }),
          });
          render();
        }, 4000);
      }
    });

    document.querySelectorAll(".advance-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        activeDemoIdx = -1;
        appState = await api("/api/clock/advance", {
          method: "POST",
          body: JSON.stringify({ minutes: Number(btn.dataset.mins) }),
        });
        render();
      });
    });

    $("feed-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!selectedTripId) return;
      activeDemoIdx = -1;
      const delayRaw = $("input-delay").value.trim();
      const leg2Raw = $("input-leg2-delay").value.trim();
      appState = await api(`/api/trips/${selectedTripId}/feed`, {
        method: "POST",
        body: JSON.stringify({
          now: $("input-now").value.trim(),
          delay_min: delayRaw === "" ? null : Number(delayRaw),
          leg2_delay_min: leg2Raw === "" ? 0 : Number(leg2Raw),
          leg2_cancelled: $("input-leg2-cancelled") ? $("input-leg2-cancelled").checked : false,
        }),
      });
      render();
    });

    $("missing-feed-btn").addEventListener("click", async () => {
      if (!selectedTripId) return;
      activeDemoIdx = -1;
      appState = await api(`/api/trips/${selectedTripId}/feed`, {
        method: "POST",
        body: JSON.stringify({
          now: $("input-now").value.trim(),
          clear_feed: true,
        }),
      });
      render();
    });

    $("live-api-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!selectedTripId) return;
      activeDemoIdx = -1;
      const keyVal = $("railradar-key-input").value.trim();
      if (keyVal) {
        localStorage.setItem(KEY_STORAGE, keyVal);
      } else {
        localStorage.removeItem(KEY_STORAGE);
      }
      const payload = { trip_id: selectedTripId, use_ist_now: true };
      if (keyVal) payload.railradar_key = keyVal;
      try {
        appState = await api("/api/rail/live", {
          method: "POST",
          body: JSON.stringify(payload),
        });
        render();
      } catch (err) {
        $("live-feed-feedback").textContent = err.message;
      }
    });

    const toggleModal = (open) => $("trip-modal").classList.toggle("hidden", !open);
    $("open-modal-btn").addEventListener("click", () => toggleModal(true));
    $("close-modal-btn").addEventListener("click", () => toggleModal(false));
    $("modal-backdrop").addEventListener("click", () => toggleModal(false));

    $("new-trip-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      const initDelay = fd.get("initial_delay");
      const origRaw = String(fd.get("l1_origin") || "").trim();
      const hubRaw = String(fd.get("l1_dest") || "").trim();
      const destRaw = String(fd.get("l2_dest") || "").trim();
      const origCode = extractStationCode(origRaw);
      const hubCode = extractStationCode(hubRaw);
      const destCode = extractStationCode(destRaw);

      const payload = {
        label: `${origRaw} -> ${hubRaw} -> ${destRaw}`,
        leg1: {
          service_id: extractTrainNumber(fd.get("l1_service")),
          origin: origCode,
          destination: hubCode,
          sched_dep: fd.get("l1_dep"),
          sched_arr: fd.get("l1_arr"),
        },
        leg2: {
          service_id: extractTrainNumber(fd.get("l2_service")),
          origin: hubCode,
          destination: destCode,
          sched_dep: fd.get("l2_dep"),
          sched_arr: fd.get("l2_dep"),
        },
        transfer_p90_min: Number(fd.get("transfer_p90")),
        now: fd.get("now"),
        initial_delay: initDelay === "" ? null : Number(initDelay),
      };
      const created = await api("/api/trips", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      selectedTripId = created.trip.trip_id;
      activeDemoIdx = -1;
      toggleModal(false);
      appState = await api("/api/state");
      render();
    });
  }

  init().catch((err) => {
    console.error(err);
  });
})();
