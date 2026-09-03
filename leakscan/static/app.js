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


  // ---------------------------------------------------------
  // STATE
  // ---------------------------------------------------------

  let abortCtrl = null;
  let running = false;

  const hits = [];

  const nodes = new Map();
  const links = [];

  let simRunning = true;

  let timelineTicks = [];
  let timelineStart = 0;


  // ---------------------------------------------------------
  // SECURITY / UTILS
  // ---------------------------------------------------------

  function escapeHtml(value) {
    return String(value || "")
      .replace(/[&<>"']/g, (c) => ({
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        '"': "&quot;",
        "'": "&#39;"
      }[c]));
  }


  function safeHttpUrl(value) {
    try {
      const url = new URL(
        String(value || "")
      );

      if (
        url.protocol === "http:" ||
        url.protocol === "https:"
      ) {
        return url.href;
      }

      return "#";

    } catch {
      return "#";
    }
  }


  function hostFromUrl(value) {
    try {
      return new URL(
        value
      ).hostname || "";
    } catch {
      return "";
    }
  }


  // ---------------------------------------------------------
  // LIVE LEAK HUD
  // ---------------------------------------------------------

  function installLeakHud() {
    if ($("leakHud")) {
      return;
    }

    const host =
      canvas.parentElement;

    if (!host) {
      return;
    }

    const position =
      window
        .getComputedStyle(host)
        .position;

    if (position === "static") {
      host.style.position =
        "relative";
    }

    const style =
      document.createElement(
        "style"
      );

    style.textContent = `
      #leakHud {
        position: absolute;
        top: 12px;
        left: 12px;

        width: min(
          370px,
          calc(100% - 24px)
        );

        max-height: 52%;

        overflow: hidden;

        z-index: 20;

        background:
          rgba(
            3,
            8,
            14,
            0.91
          );

        border:
          1px solid
          rgba(
            120,
            190,
            255,
            0.22
          );

        border-radius: 10px;

        box-shadow:
          0 8px 26px
          rgba(
            0,
            0,
            0,
            0.30
          );

        backdrop-filter:
          blur(8px);

        -webkit-backdrop-filter:
          blur(8px);

        font-family:
          ui-monospace,
          SFMono-Regular,
          Menlo,
          Monaco,
          Consolas,
          monospace;
      }


      #leakHudHeader {
        display: flex;

        align-items: center;

        justify-content:
          space-between;

        padding:
          9px 10px;

        border-bottom:
          1px solid
          rgba(
            255,
            255,
            255,
            0.10
          );

        font-size: 11px;

        font-weight: 800;

        letter-spacing:
          0.10em;
      }


      #leakHudStatus {
        opacity: 0.72;
      }


      #leakHudList {
        max-height: 275px;

        overflow-y: auto;

        padding: 6px;
      }


      .leakHudEmpty {
        padding:
          18px 8px;

        opacity: 0.55;

        font-size: 11px;

        text-align: center;
      }


      .leakHudItem {
        padding:
          8px;

        margin-bottom:
          6px;

        border:
          1px solid
          rgba(
            255,
            255,
            255,
            0.08
          );

        border-radius:
          7px;

        background:
          rgba(
            255,
            255,
            255,
            0.025
          );
      }


      .leakHudMeta {
        display: flex;

        flex-wrap: wrap;

        gap: 5px;

        margin-bottom:
          5px;

        font-size: 9px;

        opacity: 0.78;
      }


      .leakHudBadge {
        padding:
          1px 4px;

        border:
          1px solid
          rgba(
            255,
            255,
            255,
            0.16
          );

        border-radius:
          3px;
      }


      .leakHudBadgeStrong {
        font-weight: 800;
      }


      .leakHudTitle {
        font-size: 11px;

        font-weight: 800;

        white-space:
          nowrap;

        overflow:
          hidden;

        text-overflow:
          ellipsis;
      }


      .leakHudSnippet {
        margin-top:
          4px;

        font-size: 9px;

        line-height: 1.35;

        opacity: 0.68;

        display:
          -webkit-box;

        -webkit-line-clamp:
          2;

        -webkit-box-orient:
          vertical;

        overflow:
          hidden;
      }


      .leakHudUrl {
        margin-top:
          4px;

        font-size: 8px;

        opacity: 0.50;

        overflow-wrap:
          anywhere;
      }


      .leakHudMatches {
        margin-top:
          5px;

        font-size: 9px;

        opacity: 0.70;
      }
    `;

    document.head.appendChild(
      style
    );

    const hud =
      document.createElement(
        "div"
      );

    hud.id =
      "leakHud";

    hud.innerHTML = `
      <div id="leakHudHeader">

        <span>
          LIVE LEAK FEED
        </span>

        <span id="leakHudStatus">
          WAITING
        </span>

      </div>

      <div id="leakHudList">

        <div class="leakHudEmpty">
          Waiting for matching exposure…
        </div>

      </div>
    `;

    host.appendChild(
      hud
    );
  }


  function resetLeakHud() {
    installLeakHud();

    const list =
      $("leakHudList");

    const status =
      $("leakHudStatus");

    if (list) {
      list.innerHTML = `
        <div class="leakHudEmpty">
          Scanning…
        </div>
      `;
    }

    if (status) {
      status.textContent =
        "SCANNING";
    }
  }


  function renderLeakHudHit(h) {
    installLeakHud();

    const list =
      $("leakHudList");

    const status =
      $("leakHudStatus");

    if (!list) {
      return;
    }

    const empty =
      list.querySelector(
        ".leakHudEmpty"
      );

    if (empty) {
      empty.remove();
    }

    const tags =
      Array.isArray(
        h.tags
      )
        ? h.tags.map(String)
        : [];

    const matches =
      h.matches || {};

    const onion =
      Boolean(
        h.is_onion
      )
      ||
      String(
        h.url || ""
      ).includes(
        ".onion"
      )
      ||
      tags.includes(
        "onion"
      );

    const resolved =
      Boolean(
        h.onion_resolved
      )
      ||
      tags.includes(
        "onion_resolved"
      );

    const chips = [
      matches.email
        ? "EMAIL ✓"
        : null,

      matches.phone
        ? "PHONE ✓"
        : null,

      matches.name
        ? "NAME ✓"
        : null,

      matches.alias
        ? "ALIAS ✓"
        : null,
    ]
      .filter(Boolean)
      .join(" · ");

    const item =
      document.createElement(
        "div"
      );

    item.className =
      "leakHudItem";

    item.innerHTML = `
      <div class="leakHudMeta">

        <span class="leakHudBadge leakHudBadgeStrong">
          ${escapeHtml(
            h.source ||
            "unknown"
          )}
        </span>

        <span class="leakHudBadge">
          SCORE ${Number(
            h.score || 0
          )}
        </span>

        ${
          onion
            ? `
              <span class="leakHudBadge">
                ONION
              </span>
            `
            : ""
        }

        ${
          resolved
            ? `
              <span class="leakHudBadge leakHudBadgeStrong">
                RESOLVED
              </span>
            `
            : ""
        }

        ${
          h.status
            ? `
              <span class="leakHudBadge">
                ${escapeHtml(
                  h.status
                )}
              </span>
            `
            : ""
        }

      </div>


      <div class="leakHudTitle">
        ${escapeHtml(
          h.title ||
          h.url ||
          "Exposure detected"
        )}
      </div>


      ${
        h.snippet
          ? `
            <div class="leakHudSnippet">

              ${escapeHtml(
                String(
                  h.snippet
                ).slice(
                  0,
                  320
                )
              )}

            </div>
          `
          : ""
      }


      ${
        chips
          ? `
            <div class="leakHudMatches">
              ${escapeHtml(
                chips
              )}
            </div>
          `
          : ""
      }


      ${
        h.url
          ? `
            <div class="leakHudUrl">
              ${escapeHtml(
                h.url
              )}
            </div>
          `
          : ""
      }
    `;

    list.prepend(
      item
    );

    while (
      list.children.length
      > 8
    ) {
      list.removeChild(
        list.lastElementChild
      );
    }

    if (status) {
      status.textContent =
        `${hits.length} HIT${
          hits.length === 1
            ? ""
            : "S"
        }`;
    }
  }


  function finishLeakHud() {
    const status =
      $("leakHudStatus");

    if (status) {
      status.textContent =
        `${hits.length} FOUND`;
    }
  }


  installLeakHud();


  // ---------------------------------------------------------
  // CANVAS
  // ---------------------------------------------------------

  function resizeCanvas() {
    const rect =
      canvas.getBoundingClientRect();

    const dpr =
      Math.max(
        1,
        Math.min(
          2,
          window.devicePixelRatio
          || 1
        )
      );

    canvas.width =
      Math.floor(
        rect.width * dpr
      );

    canvas.height =
      Math.floor(
        rect.height * dpr
      );

    ctx.setTransform(
      dpr,
      0,
      0,
      dpr,
      0,
      0
    );
  }


  window.addEventListener(
    "resize",
    resizeCanvas
  );

  resizeCanvas();


  // ---------------------------------------------------------
  // HEALTH
  // ---------------------------------------------------------

  async function ping() {
    try {
      const response =
        await fetch(
          "/healthz",
          {
            cache:
              "no-store"
          }
        );

      if (
        !response.ok
      ) {
        throw new Error(
          "health failed"
        );
      }

      dot?.classList.add(
        "ok"
      );

      dot?.classList.remove(
        "bad"
      );

    } catch {
      dot?.classList.add(
        "bad"
      );

      dot?.classList.remove(
        "ok"
      );
    }
  }


  ping();

  setInterval(
    ping,
    4000
  );


  // ---------------------------------------------------------
  // EXPORT
  // ---------------------------------------------------------

  btnExport
    ?.addEventListener(
      "click",
      () => {
        window.open(
          "/export.csv",
          "_blank"
        );
      }
    );


  // ---------------------------------------------------------
  // GRAPH
  // ---------------------------------------------------------

  function addNode(
    id,
    label,
    kind
  ) {
    if (
      nodes.has(
        id
      )
    ) {
      return nodes.get(
        id
      );
    }

    const width =
      canvas
        .getBoundingClientRect()
        .width;

    const height =
      canvas
        .getBoundingClientRect()
        .height;

    const node = {
      id,
      label,
      kind,

      x:
        (
          Math.random()
          * width
        )
        * 0.9
        + width * 0.05,

      y:
        (
          Math.random()
          * height
        )
        * 0.9
        + height * 0.05,

      vx: 0,
      vy: 0,

      mass:
        kind === "source"
          ? 1.6
          : 1.0,

      r:
        kind === "source"
          ? 10
          : 8,

      born:
        performance.now()
    };

    nodes.set(
      id,
      node
    );

    return node;
  }


  function addLink(
    a,
    b,
    k = 0.015
  ) {
    const key =
      a.id < b.id
        ? `${a.id}__${b.id}`
        : `${b.id}__${a.id}`;

    if (
      links.some(
        (link) =>
          link.key === key
      )
    ) {
      return;
    }

    links.push(
      {
        key,
        a,
        b,
        k
      }
    );
  }


  function pushTimeline(
    strong = false
  ) {
    const now =
      performance.now();

    if (
      !timelineStart
    ) {
      timelineStart =
        now;
    }

    timelineTicks.push(
      {
        t: now,
        strong
      }
    );

    if (
      timelineTicks.length
      > 220
    ) {
      timelineTicks.shift();
    }
  }


  function renderTimeline() {
    if (
      !timeline
      || !tlHint
    ) {
      return;
    }

    const now =
      performance.now();

    const width =
      timeline.clientWidth
      || 600;

    timeline.innerHTML =
      "";

    if (
      !timelineStart
    ) {
      tlHint.textContent =
        "—";

      return;
    }

    const span =
      Math.max(
        4000,
        now - timelineStart
      );

    tlHint.textContent =
      `${Math.round(
        span / 1000
      )}s window`;

    for (
      const tick
      of timelineTicks
    ) {
      const x =
        (
          width
          * (
            tick.t
            - (
              now
              - span
            )
          )
          / span
        );

      if (
        x < 0
        || x > width
      ) {
        continue;
      }

      const div =
        document.createElement(
          "div"
        );

      div.className =
        "tick"
        + (
          tick.strong
            ? ""
            : " dim"
        );

      div.style.left =
        `${Math.max(
          0,
          Math.min(
            width - 2,
            x
          )
        )}px`;

      div.style.height =
        tick.strong
          ? "70%"
          : "40%";

      timeline.appendChild(
        div
      );
    }

    const cursor =
      document.createElement(
        "div"
      );

    cursor.className =
      "tick";

    cursor.style.left =
      `${width - 2}px`;

    cursor.style.height =
      "100%";

    cursor.style.opacity =
      "0.35";

    timeline.appendChild(
      cursor
    );
  }


  // ---------------------------------------------------------
  // HITS
  // ---------------------------------------------------------

  function isLead(h) {
    const tags =
      (
        h.tags || []
      ).map(
        String
      );

    return (
      Number(
        h.score || 0
      )
      >= 2
    )
    ||
    tags.includes(
      "onion"
    )
    ||
    tags.includes(
      "leak_host"
    );
  }


  function renderHit(h) {
    if (
      leadsOnly
      && leadsOnly.checked
      && !isLead(h)
    ) {
      return;
    }

    const div =
      document.createElement(
        "div"
      );

    div.className =
      "hit";

    const score =
      Number(
        h.score || 0
      );

    const badgeClass =
      score >= 6
        ? "badge ok"
        : "badge";

    const matches =
      h.matches || {};

    const chips = [
      matches.email
        ? "email✅"
        : "email❌",

      matches.phone
        ? "phone✅"
        : "phone❌",

      matches.name
        ? "name✅"
        : "name❌",

      matches.alias
        ? "alias✅"
        : "alias❌",

      matches.url
        ? "url✅"
        : "url❌",
    ].join(
      " · "
    );

    const safeUrl =
      safeHttpUrl(
        h.url
      );

    div.innerHTML = `
      <div class="hitTop">

        <div style="min-width:0">

          <div
            style="
              font-weight:800;
              white-space:nowrap;
              overflow:hidden;
              text-overflow:ellipsis
            "
          >
            ${escapeHtml(
              h.title
              || h.url
              || "hit"
            )}
          </div>

          <div class="meta">
            ${escapeHtml(
              h.source
              || "source"
            )}
            • score ${score}
            •
            ${escapeHtml(
              (
                h.tags || []
              ).join(
                ", "
              )
            )}
          </div>

          <div class="meta">
            ${chips}
          </div>

          ${
            h.status
              ? `
                <div class="meta">
                  status:
                  ${escapeHtml(
                    h.status
                  )}
                </div>
              `
              : ""
          }

        </div>

        <div class="${badgeClass}">
          ${score}
        </div>

      </div>

      <div
        class="meta"
        style="margin-top:8px"
      >

        <a
          href="${escapeHtml(
            safeUrl
          )}"
          target="_blank"
          rel="noopener noreferrer"
        >
          ${escapeHtml(
            h.url || ""
          )}
        </a>

      </div>

      <div
        class="meta"
        style="margin-top:8px"
      >

        ${escapeHtml(
          (
            h.snippet || ""
          ).slice(
            0,
            300
          )
        )}

        ${
          (
            h.snippet || ""
          ).length > 300
            ? "…"
            : ""
        }

      </div>
    `;

    hitList?.prepend(
      div
    );
  }


  // ---------------------------------------------------------
  // RUNNING STATE
  // ---------------------------------------------------------

  function setRunning(
    isRunning
  ) {
    running =
      isRunning;

    if (
      spinner
    ) {
      spinner.hidden =
        !isRunning;
    }

    if (
      btnStop
    ) {
      btnStop.disabled =
        !isRunning;
    }
  }


  // ---------------------------------------------------------
  // PHYSICS
  // ---------------------------------------------------------

  function stepSim(
    dt
  ) {
    if (
      !simRunning
    ) {
      return;
    }

    const width =
      canvas
        .getBoundingClientRect()
        .width;

    const height =
      canvas
        .getBoundingClientRect()
        .height;

    const arr =
      Array.from(
        nodes.values()
      );

    for (
      let i = 0;
      i < arr.length;
      i++
    ) {
      const a =
        arr[i];

      for (
        let j = i + 1;
        j < arr.length;
        j++
      ) {
        const b =
          arr[j];

        const dx =
          a.x - b.x;

        const dy =
          a.y - b.y;

        const d2 =
          dx * dx
          + dy * dy
          + 0.01;

        const force =
          2200 / d2;

        const fx =
          force * dx;

        const fy =
          force * dy;

        a.vx +=
          fx / a.mass;

        a.vy +=
          fy / a.mass;

        b.vx -=
          fx / b.mass;

        b.vy -=
          fy / b.mass;
      }
    }

    for (
      const link
      of links
    ) {
      const a =
        link.a;

      const b =
        link.b;

      const dx =
        b.x - a.x;

      const dy =
        b.y - a.y;

      const distance =
        Math.sqrt(
          dx * dx
          + dy * dy
        )
        || 1;

      const rest =
        120;

      const force =
        (
          distance
          - rest
        )
        * link.k;

      const fx =
        force
        * dx
        / distance;

      const fy =
        force
        * dy
        / distance;

      a.vx +=
        fx / a.mass;

      a.vy +=
        fy / a.mass;

      b.vx -=
        fx / b.mass;

      b.vy -=
        fy / b.mass;
    }

    for (
      const node
      of arr
    ) {
      node.vx *= 0.86;
      node.vy *= 0.86;

      node.x +=
        node.vx * dt;

      node.y +=
        node.vy * dt;

      const pad =
        28;

      if (
        node.x < pad
      ) {
        node.x =
          pad;

        node.vx *=
          -0.6;
      }

      if (
        node.y < pad
      ) {
        node.y =
          pad;

        node.vy *=
          -0.6;
      }

      if (
        node.x
        > width - pad
      ) {
        node.x =
          width - pad;

        node.vx *=
          -0.6;
      }

      if (
        node.y
        > height - pad
      ) {
        node.y =
          height - pad;

        node.vy *=
          -0.6;
      }
    }
  }


  function draw() {
    const width =
      canvas
        .getBoundingClientRect()
        .width;

    const height =
      canvas
        .getBoundingClientRect()
        .height;

    ctx.clearRect(
      0,
      0,
      width,
      height
    );

    ctx.globalAlpha =
      0.85;

    ctx.lineWidth =
      1;

    ctx.strokeStyle =
      "rgba(74,168,255,0.35)";

    for (
      const link
      of links
    ) {
      ctx.beginPath();

      ctx.moveTo(
        link.a.x,
        link.a.y
      );

      ctx.lineTo(
        link.b.x,
        link.b.y
      );

      ctx.stroke();
    }

    ctx.globalAlpha =
      1;

    for (
      const node
      of nodes.values()
    ) {
      const age =
        (
          performance.now()
          - node.born
        );

      const pulse =
        Math.max(
          0,
          1
          - age / 900
        );

      const hue =
        hashStr(
          node.label
        )
        % 360;

      const saturation =
        node.kind === "source"
          ? 80
          : 65;

      const light =
        node.kind === "source"
          ? 60
          : 68;

      const core =
        `hsl(${hue}, ${saturation}%, ${light}%)`;

      const halo =
        `hsla(${hue}, 85%, 70%, ${
          0.18
          + 0.2 * pulse
        })`;

      ctx.beginPath();

      ctx.arc(
        node.x,
        node.y,
        node.r
        + pulse * 6,
        0,
        Math.PI * 2
      );

      ctx.fillStyle =
        halo;

      ctx.fill();

      ctx.beginPath();

      ctx.arc(
        node.x,
        node.y,
        node.r,
        0,
        Math.PI * 2
      );

      ctx.fillStyle =
        core;

      ctx.fill();

      ctx.font =
        "12px ui-sans-serif, system-ui, -apple-system";

      ctx.fillStyle =
        "#E7EDF5";

      ctx.fillText(
        node.label,
        node.x
        + node.r
        + 6,
        node.y
        + 4
      );
    }

    ctx.globalAlpha =
      1;
  }


  let lastT =
    performance.now();


  function loop() {
    const now =
      performance.now();

    const dt =
      Math.min(
        0.05,
        (
          now
          - lastT
        )
        / 1000
      );

    lastT =
      now;

    if (
      running
    ) {
      pushTimeline(
        false
      );
    }

    stepSim(
      dt * 60
    );

    draw();

    renderTimeline();

    requestAnimationFrame(
      loop
    );
  }


  requestAnimationFrame(
    loop
  );


  // ---------------------------------------------------------
  // GRAPH BUTTONS
  // ---------------------------------------------------------

  btnPlay
    ?.addEventListener(
      "click",
      () => {
        simRunning =
          true;
      }
    );


  btnPause
    ?.addEventListener(
      "click",
      () => {
        simRunning =
          false;
      }
    );


  btnReset
    ?.addEventListener(
      "click",
      () => {
        nodes.clear();

        links.length =
          0;

        hits.length =
          0;

        if (
          hitList
        ) {
          hitList.innerHTML =
            "";
        }

        if (
          keptEl
        ) {
          keptEl.textContent =
            "0";
        }

        if (
          topsrcEl
        ) {
          topsrcEl.textContent =
            "—";
        }

        timelineTicks =
          [];

        timelineStart =
          0;

        if (
          statusLine
        ) {
          statusLine.textContent =
            "Reset.";
        }

        if (
          statsLine
        ) {
          statsLine.textContent =
            "—";
        }

        resetLeakHud();

        const hudStatus =
          $("leakHudStatus");

        if (
          hudStatus
        ) {
          hudStatus.textContent =
            "WAITING";
        }
      }
    );


  btnStop
    ?.addEventListener(
      "click",
      () => {
        if (
          abortCtrl
        ) {
          abortCtrl.abort();
        }

        setRunning(
          false
        );

        if (
          statusLine
        ) {
          statusLine.textContent =
            "Stop requested.";
        }
      }
    );


  // ---------------------------------------------------------
  // STREAM SCAN
  // ---------------------------------------------------------

  form
    ?.addEventListener(
      "submit",
      async (
        event
      ) => {
        event.preventDefault();

        if (
          running
        ) {
          return;
        }

        const name =
          (
            $("name")?.value
            || ""
          ).trim();

        const phone =
          (
            $("phone")?.value
            || ""
          ).trim();

        const emails =
          (
            $("emails")?.value
            || ""
          )
            .split(",")
            .map(
              (item) =>
                item.trim()
            )
            .filter(
              Boolean
            );

        const aliases =
          (
            $("aliases")?.value
            || ""
          )
            .split(",")
            .map(
              (item) =>
                item.trim()
            )
            .filter(
              Boolean
            );

        const strict =
          Boolean(
            $("strict")?.checked
          );

        const match_url =
          Boolean(
            $("match_url")?.checked
          );

        const min_score =
          parseInt(
            $("min_score")?.value
            || "4",
            10
          );

        const max_hits =
          parseInt(
            $("max_hits")?.value
            || "200",
            10
          );


        // Reset previous scan.

        hits.length =
          0;

        nodes.clear();

        links.length =
          0;

        if (
          hitList
        ) {
          hitList.innerHTML =
            "";
        }

        if (
          keptEl
        ) {
          keptEl.textContent =
            "0";
        }

        if (
          topsrcEl
        ) {
          topsrcEl.textContent =
            "—";
        }

        timelineTicks =
          [];

        timelineStart =
          0;

        resetLeakHud();


        const payload = {
          name,
          phone,
          emails,
          aliases,
          strict,
          match_url,
          min_score,
          max_hits
        };


        abortCtrl =
          new AbortController();


        setRunning(
          true
        );


        if (
          statusLine
        ) {
          statusLine.textContent =
            "Scan started…";
        }


        try {
          const response =
            await fetch(
              "/scan_stream",
              {
                method:
                  "POST",

                headers: {
                  "Content-Type":
                    "application/json"
                },

                body:
                  JSON.stringify(
                    payload
                  ),

                signal:
                  abortCtrl.signal
              }
            );


          if (
            !response.ok
          ) {
            throw new Error(
              `HTTP ${
                response.status
              }`
            );
          }


          const reader =
            response.body.getReader();


          const decoder =
            new TextDecoder(
              "utf-8"
            );


          let buffer =
            "";


          while (
            true
          ) {
            const {
              value,
              done
            } =
              await reader.read();


            if (
              done
            ) {
              break;
            }


            buffer +=
              decoder.decode(
                value,
                {
                  stream:
                    true
                }
              );


            let newlineIndex;


            while (
              (
                newlineIndex =
                  buffer.indexOf(
                    "\n"
                  )
              )
              >= 0
            ) {
              const line =
                buffer
                  .slice(
                    0,
                    newlineIndex
                  )
                  .trim();


              buffer =
                buffer.slice(
                  newlineIndex + 1
                );


              if (
                !line
              ) {
                continue;
              }


              let ev;


              try {
                ev =
                  JSON.parse(
                    line
                  );

              } catch {
                continue;
              }


              // START

              if (
                ev.type
                === "start"
              ) {
                if (
                  statusLine
                ) {
                  statusLine.textContent =
                    `Scanning… (${
                      ev.queries
                    } queries)`;
                }

                pushTimeline(
                  true
                );
              }


              // QUERY

              if (
                ev.type
                === "query"
              ) {
                if (
                  statsLine
                ) {
                  statsLine.textContent =
                    `Query ${
                      ev.i
                      || "?"
                    }/${
                      ev.n
                      || "?"
                    } • ${
                      ev.idx
                    } • raw=${
                      ev.raw
                    }`;
                }
              }


              // HIT

              if (
                ev.type
                === "hit"
              ) {
                const h =
                  ev.hit;

                if (
                  !h
                ) {
                  continue;
                }


                hits.push(
                  h
                );


                if (
                  keptEl
                ) {
                  keptEl.textContent =
                    String(
                      hits.length
                    );
                }


                renderLeakHudHit(
                  h
                );


                const counts =
                  {};


                for (
                  const hit
                  of hits
                ) {
                  counts[
                    hit.source
                  ] =
                    (
                      counts[
                        hit.source
                      ]
                      || 0
                    )
                    + 1;
                }


                const top =
                  Object
                    .entries(
                      counts
                    )
                    .sort(
                      (
                        a,
                        b
                      ) =>
                        b[1]
                        - a[1]
                    )
                    .slice(
                      0,
                      3
                    )
                    .map(
                      (item) =>
                        item[0]
                    )
                    .join(
                      ", "
                    );


                if (
                  topsrcEl
                ) {
                  topsrcEl.textContent =
                    top
                    || "—";
                }


                renderHit(
                  h
                );


                pushTimeline(
                  true
                );


                const host =
                  hostFromUrl(
                    h.url
                  );


                const sourceNode =
                  addNode(
                    `src:${
                      h.source
                    }`,
                    h.source
                    || "source",
                    "source"
                  );


                if (
                  host
                ) {
                  const hostNode =
                    addNode(
                      `host:${
                        host
                      }`,
                      host,
                      "host"
                    );


                  addLink(
                    sourceNode,
                    hostNode,
                    0.02
                  );
                }
              }


              // STATS

              if (
                ev.type
                === "stats"
              ) {
                const stats =
                  ev.stats
                  || {};


                if (
                  statusLine
                ) {
                  statusLine.textContent =
                    `${
                      stats.kept
                      || 0
                    } kept hits • raw=${
                      stats.raw
                      || 0
                    } • elapsed ${
                      stats.elapsed_s
                      || 0
                    }s`;
                }


                if (
                  Array.isArray(
                    stats.top_sources
                  )
                  &&
                  stats.top_sources.length
                ) {
                  if (
                    topsrcEl
                  ) {
                    topsrcEl.textContent =
                      stats.top_sources
                        .map(
                          (item) =>
                            item[0]
                        )
                        .join(
                          ", "
                        );
                  }
                }
              }


              // ERROR

              if (
                ev.type
                === "error"
              ) {
                if (
                  statusLine
                ) {
                  statusLine.textContent =
                    `Indexer ${
                      ev.idx
                    } unavailable • fail ${
                      ev.fails
                      || "?"
                    }`;
                }
              }


              // DONE

              if (
                ev.type
                === "done"
              ) {
                if (
                  statusLine
                ) {
                  statusLine.textContent =
                    `Done. ${
                      hits.length
                    } kept hits.`;
                }

                finishLeakHud();
              }
            }
          }

        } catch (
          error
        ) {
          if (
            String(
              error
            ).includes(
              "AbortError"
            )
          ) {
            if (
              statusLine
            ) {
              statusLine.textContent =
                "Scan stopped.";
            }

          } else {
            if (
              statusLine
            ) {
              statusLine.textContent =
                `Error: ${
                  error
                }`;
            }
          }

        } finally {
          setRunning(
            false
          );
        }
      }
    );

})();


// ---------------------------------------------------------
// DETERMINISTIC STRING HASH
// ---------------------------------------------------------

function hashStr(
  value
) {
  const text =
    String(
      value || ""
    );

  let hash =
    2166136261 >>> 0;

  for (
    let i = 0;
    i < text.length;
    i++
  ) {
    hash ^=
      text.charCodeAt(
        i
      );

    hash =
      Math.imul(
        hash,
        16777619
      );
  }

  return (
    hash >>> 0
  ) % 360;
}