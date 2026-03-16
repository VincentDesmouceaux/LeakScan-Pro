(() => {
  const $ = (id) => document.getElementById(id);

  const dot = document.querySelector(".dot");
  const statusLine = $("statusLine");
  const statsLine = $("statsLine");
  const spinner = $("spinner");
  const keptEl = $("kept");
  const topsrcEl = $("topsrc");
  const hitList = $("hitList");
  const timeline = $("timeline");
  const tlHint = $("tlHint");

  const btnExport = $("btnExport");
  const btnPlay = $("btnPlay");
  const btnPause = $("btnPause");
  const btnReset = $("btnReset");
  const btnStop = $("btnStop");
  const form = $("scanForm");
  const leadsOnly = $("leads_only");

  const canvas = $("graph");
  const ctx = canvas.getContext("2d");

  // -------------------------
  // State
  // -------------------------
  let abortCtrl = null;
  let running = false;

  const hits = [];
  const nodes = new Map(); // id -> node
  const links = [];        // {a,b,k}
  let simRunning = true;

  let timelineTicks = [];  // {t, strong}
  let timelineStart = 0;

  function resizeCanvas() {
    const rect = canvas.getBoundingClientRect();
    const dpr = Math.max(1, Math.min(2, window.devicePixelRatio || 1));
    canvas.width = Math.floor(rect.width * dpr);
    canvas.height = Math.floor(rect.height * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }
  window.addEventListener("resize", resizeCanvas);
  resizeCanvas();

  // -------------------------
  // Health ping
  // -------------------------
  async function ping() {
    try {
      const r = await fetch("/healthz", { cache: "no-store" });
      if (!r.ok) throw new Error("bad");
      dot.classList.add("ok"); dot.classList.remove("bad");
    } catch {
      dot.classList.add("bad"); dot.classList.remove("ok");
    }
  }
  ping();
  setInterval(ping, 4000);

  btnExport?.addEventListener("click", () => {
    window.open("/export.csv", "_blank");
  });

  // -------------------------
  // Helpers
  // -------------------------
  function hostFromUrl(u) {
    try { return new URL(u).hostname || ""; } catch { return ""; }
  }

  function addNode(id, label, kind) {
    if (nodes.has(id)) return nodes.get(id);
    const w = canvas.getBoundingClientRect().width;
    const h = canvas.getBoundingClientRect().height;
    const n = {
      id,
      label,
      kind,
      x: (Math.random() * w) * 0.9 + w * 0.05,
      y: (Math.random() * h) * 0.9 + h * 0.05,
      vx: 0, vy: 0,
      mass: kind === "source" ? 1.6 : 1.0,
      r: kind === "source" ? 10 : 8,
      born: performance.now()
    };
    nodes.set(id, n);
    return n;
  }

  function addLink(a, b, k = 0.015) {
    // prevent duplicates
    const key = a.id < b.id ? `${a.id}__${b.id}` : `${b.id}__${a.id}`;
    if (links.some(l => l.key === key)) return;
    links.push({ key, a, b, k });
  }

  function pushTimeline(strong=false) {
    const now = performance.now();
    if (!timelineStart) timelineStart = now;
    timelineTicks.push({ t: now, strong });
    if (timelineTicks.length > 220) timelineTicks.shift();
  }

  function renderTimeline() {
    const now = performance.now();
    const W = timeline.clientWidth || 600;
    const H = timeline.clientHeight || 70;
    timeline.innerHTML = "";
    if (!timelineStart) {
      tlHint.textContent = "—";
      return;
    }
    const span = Math.max(4000, now - timelineStart);
    tlHint.textContent = `${Math.round(span/1000)}s window`;

    for (const tk of timelineTicks) {
      const x = (W * (tk.t - (now - span)) / span);
      if (x < 0 || x > W) continue;
      const div = document.createElement("div");
      div.className = "tick" + (tk.strong ? "" : " dim");
      div.style.left = `${Math.max(0, Math.min(W-2, x))}px`;
      div.style.height = tk.strong ? "70%" : "40%";
      timeline.appendChild(div);
    }

    // moving cursor
    const c = document.createElement("div");
    c.className = "tick";
    c.style.left = `${W-2}px`;
    c.style.height = "100%";
    c.style.opacity = "0.35";
    timeline.appendChild(c);
  }

  function isLead(h){
    const tags = (h.tags || []).map(String);
    return (h.score >= 2) || tags.includes("onion") || tags.includes("leak_host");
  }

  function renderHit(h) {
    if (leadsOnly && leadsOnly.checked && !isLead(h)) return;
    const div = document.createElement("div");
    div.className = "hit";
    const badgeClass = (h.score >= 6) ? "badge ok" : "badge";
    const m = h.matches || {};
    const chips = [
      m.email ? 'email✅' : 'email❌',
      m.phone ? 'phone✅' : 'phone❌',
      m.name ? 'name✅' : 'name❌',
      m.alias ? 'alias✅' : 'alias❌',
      m.url ? 'url✅' : 'url❌',
    ].join(' · ');
    div.innerHTML = `
      <div class="hitTop">
        <div style="min-width:0">
          <div style="font-weight:800;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">
            ${escapeHtml(h.title || h.url || "hit")}
          </div>
          <div class="meta">${escapeHtml(h.source || "source")} • score ${h.score} • ${escapeHtml((h.tags||[]).join(", "))}</div>
          <div class="meta">${chips}</div>
        </div>
        <div class="${badgeClass}">${h.score}</div>
      </div>
      <div class="meta" style="margin-top:8px">
        <a href="${h.url}" target="_blank" rel="noreferrer">${escapeHtml(h.url)}</a>
      </div>
      <div class="meta" style="margin-top:8px">${escapeHtml((h.snippet||"").slice(0,220))}${(h.snippet||"").length>220?"…":""}</div>
    `;
    hitList.prepend(div);
  }

  function escapeHtml(s) {
    return (s || "").replace(/[&<>"']/g, (c) => ({
      "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"
    }[c]));
  }

  function setRunning(isRunning) {
    running = isRunning;
    spinner.hidden = !isRunning;
    btnStop.disabled = !isRunning;
  }

  // -------------------------
  // Force sim (simple physics)
  // -------------------------
  function stepSim(dt) {
    if (!simRunning) return;

    const w = canvas.getBoundingClientRect().width;
    const h = canvas.getBoundingClientRect().height;

    const arr = Array.from(nodes.values());
    // repulsion
    for (let i=0;i<arr.length;i++){
      const a = arr[i];
      for (let j=i+1;j<arr.length;j++){
        const b = arr[j];
        const dx = a.x - b.x;
        const dy = a.y - b.y;
        const d2 = dx*dx + dy*dy + 0.01;
        const f = 2200 / d2; // repulsion
        const fx = f * dx;
        const fy = f * dy;
        a.vx += fx / a.mass;
        a.vy += fy / a.mass;
        b.vx -= fx / b.mass;
        b.vy -= fy / b.mass;
      }
    }
    // springs
    for (const l of links){
      const a = l.a, b = l.b;
      const dx = b.x - a.x;
      const dy = b.y - a.y;
      const dist = Math.sqrt(dx*dx + dy*dy) || 1;
      const rest = 120;
      const f = (dist - rest) * l.k;
      const fx = (f * dx / dist);
      const fy = (f * dy / dist);
      a.vx += fx / a.mass;
      a.vy += fy / a.mass;
      b.vx -= fx / b.mass;
      b.vy -= fy / b.mass;
    }
    // integrate + bounds + damping
    for (const n of arr){
      n.vx *= 0.86; n.vy *= 0.86;
      n.x += n.vx * dt;
      n.y += n.vy * dt;

      const pad = 28;
      if (n.x < pad) { n.x = pad; n.vx *= -0.6; }
      if (n.y < pad) { n.y = pad; n.vy *= -0.6; }
      if (n.x > w - pad) { n.x = w - pad; n.vx *= -0.6; }
      if (n.y > h - pad) { n.y = h - pad; n.vy *= -0.6; }
    }
  }

  function draw() {
    const w = canvas.getBoundingClientRect().width;
    const h = canvas.getBoundingClientRect().height;

    ctx.clearRect(0, 0, w, h);

    // links
    ctx.globalAlpha = 0.85;
    ctx.lineWidth = 1;
    ctx.strokeStyle = "rgba(74,168,255,0.35)";
    for (const l of links){
      ctx.beginPath();
      ctx.moveTo(l.a.x, l.a.y);
      ctx.lineTo(l.b.x, l.b.y);
      ctx.stroke();
    }

    // nodes
    ctx.globalAlpha = 1;
    for (const n of nodes.values()){
      const age = (performance.now() - n.born);
      const pulse = Math.max(0, 1 - age/900);
      // color by kind + label hash for variety
      const hue = (hashStr(n.label) % 360);
      const sat = n.kind === "source" ? 80 : 65;
      const light = n.kind === "source" ? 60 : 68;
      const core = `hsl(${hue}, ${sat}%, ${light}%)`;
      const halo = `hsla(${hue}, 85%, 70%, ${0.18 + 0.2*pulse})`;

      ctx.beginPath();
      ctx.arc(n.x, n.y, n.r + pulse*6, 0, Math.PI*2);
      ctx.globalAlpha = 1;
      ctx.fillStyle = halo;
      ctx.fill();

      ctx.globalAlpha = 0.95;
      ctx.beginPath();
      ctx.arc(n.x, n.y, n.r, 0, Math.PI*2);
      ctx.fillStyle = core;
      ctx.fill();

      ctx.globalAlpha = 0.95;
      ctx.font = "12px ui-sans-serif, system-ui, -apple-system";
      ctx.fillStyle = "#E7EDF5";
      ctx.fillText(n.label, n.x + n.r + 6, n.y + 4);
    }

    ctx.globalAlpha = 1;
  }

  let lastT = performance.now();
  function loop() {
    const now = performance.now();
    const dt = Math.min(0.05, (now - lastT) / 1000);
    lastT = now;

    // Always animate timeline a bit even with 0 hits
    if (running) pushTimeline(false);

    stepSim(dt * 60);
    draw();
    renderTimeline();
    requestAnimationFrame(loop);
  }
  requestAnimationFrame(loop);

  btnPlay?.addEventListener("click", () => simRunning = true);
  btnPause?.addEventListener("click", () => simRunning = false);
  btnReset?.addEventListener("click", () => {
    nodes.clear();
    links.length = 0;
    hits.length = 0;
    hitList.innerHTML = "";
    keptEl.textContent = "0";
    topsrcEl.textContent = "—";
    timelineTicks = [];
    timelineStart = 0;
    statusLine.textContent = "Reset.";
    statsLine.textContent = "—";
  });

  btnStop?.addEventListener("click", () => {
    if (abortCtrl) abortCtrl.abort();
    setRunning(false);
    statusLine.textContent = "Stop requested.";
  });

  // -------------------------
  // Stream scan
  // -------------------------
  form?.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (running) return;

    const name = ($("name").value || "").trim();
    const phone = ($("phone").value || "").trim();
    const emails = ($("emails").value || "").split(",").map(s => s.trim()).filter(Boolean);
    const aliases = ($("aliases").value || "").split(",").map(s => s.trim()).filter(Boolean);
    const strict = $("strict").checked;
    const match_url = $("match_url").checked;
    const min_score = parseInt($("min_score").value || "4", 10);
    const max_hits = parseInt($("max_hits").value || "200", 10);

    // reset UI view but keep graph if you want
    hitList.innerHTML = "";
    keptEl.textContent = "0";
    topsrcEl.textContent = "—";
    timelineTicks = [];
    timelineStart = 0;

    const payload = { name, phone, emails, aliases, strict, match_url, min_score, max_hits };

    abortCtrl = new AbortController();
    setRunning(true);
    statusLine.textContent = "Scan started…";

    try {
      const res = await fetch("/scan_stream", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
        signal: abortCtrl.signal
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);

      const reader = res.body.getReader();
      const dec = new TextDecoder("utf-8");
      let buf = "";

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });

        let idx;
        while ((idx = buf.indexOf("\n")) >= 0) {
          const line = buf.slice(0, idx).trim();
          buf = buf.slice(idx + 1);

          if (!line) continue;
          let ev;
          try { ev = JSON.parse(line); } catch { continue; }

          if (ev.type === "start") {
            statusLine.textContent = `Scanning… (${ev.queries} queries)`;
            pushTimeline(true);
          }

          if (ev.type === "query") {
            statsLine.textContent = `Query: ${ev.idx} • "${ev.q}" • raw=${ev.raw}`;
          }

          if (ev.type === "hit") {
            const h = ev.hit;
            hits.push(h);
            keptEl.textContent = String(hits.length);

            // top source display (cheap)
            const c = {};
            for (const x of hits) c[x.source] = (c[x.source] || 0) + 1;
            const top = Object.entries(c).sort((a,b)=>b[1]-a[1]).slice(0,3).map(x=>x[0]).join(", ");
            topsrcEl.textContent = top || "—";

            renderHit(h);
            pushTimeline(true);

            // graph nodes: source + host
            const host = hostFromUrl(h.url);
            const sN = addNode(`src:${h.source}`, h.source, "source");
            if (host) {
              const hN = addNode(`host:${host}`, host, "host");
              addLink(sN, hN, 0.02);
            }
          }

          if (ev.type === "stats") {
            const st = ev.stats || {};
            statusLine.textContent = `${st.kept || 0} kept hits • raw=${st.raw || 0} • elapsed ${st.elapsed_s || 0}s`;
            if (Array.isArray(st.top_sources) && st.top_sources.length) {
              topsrcEl.textContent = st.top_sources.map(x => x[0]).join(", ");
            }
            // show a tiny dropped preview (up to 3) with reasons
            const dp = Array.isArray(st.dropped_preview) ? st.dropped_preview.slice(0,3) : [];
            for (const d of dp) {
              const div = document.createElement("div");
              div.className = "hit";
              div.style.opacity = "0.65";
              const m = d.matches || {};
              const chips = [
                m.email ? 'email✅' : 'email❌',
                m.phone ? 'phone✅' : 'phone❌',
                m.name ? 'name✅' : 'name❌',
                m.alias ? 'alias✅' : 'alias❌',
                m.url ? 'url✅' : 'url❌',
              ].join(' · ');
              div.innerHTML = `
                <div class="hitTop">
                  <div style="min-width:0">
                    <div style="font-weight:800;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">
                      (dropped) ${escapeHtml(d.title || d.url || "hit")}
                    </div>
                    <div class="meta">reason: ${escapeHtml(d.drop_reason||"?")} • ${escapeHtml((d.tags||[]).join(", "))}</div>
                    <div class="meta">${chips}</div>
                  </div>
                  <div class="badge">${d.score}</div>
                </div>`;
              hitList.append(div);
            }
          }

          if (ev.type === "error") {
            statusLine.textContent = `Error ${ev.idx} on "${ev.q}"`;
          }

          if (ev.type === "done") {
            statusLine.textContent = `Done. ${hits.length} kept hits.`;
          }
        }
      }
    } catch (err) {
      if (String(err).includes("AbortError")) {
        statusLine.textContent = "Scan stopped.";
      } else {
        statusLine.textContent = `Error: ${err}`;
      }
    } finally {
      setRunning(false);
    }
  });

})();

// Deterministic string hash (FNV-1a variant) for color selection
function hashStr(s) {
  let h = 2166136261 >>> 0;
  for (let i=0; i<s.length; i++) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return (h >>> 0) % 360;
}
