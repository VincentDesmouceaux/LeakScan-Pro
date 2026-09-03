#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from __future__ import annotations

import os
import time
import json
from pathlib import Path
from urllib.parse import urlparse

from typing import Any, Dict, List, Optional, Tuple

from fastapi import FastAPI, HTTPException, Depends, Header
from fastapi.responses import HTMLResponse, StreamingResponse, RedirectResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from leakscan.core.leak_scan_pro import scan as core_scan, scan_stream as core_scan_stream

APP_NAME = "LeakScan Pro"
APP_VERSION = "2.0.0"

PORT = int(os.getenv("PORT", "6500"))
API_TOKEN = os.getenv("API_TOKEN", "").strip()

app = FastAPI(title=APP_NAME, version=APP_VERSION)

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

LAST_RESULTS: Dict[str, Any] = {}

def check_token(authorization: Optional[str] = Header(None)):
    if not API_TOKEN:
        return

    if os.getenv("ALLOW_UI_WITHOUT_TOKEN") == "true":
        return

    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401)

    if authorization.split(" ", 1)[1].strip() != API_TOKEN:
        raise HTTPException(status_code=403)
   


class ScanRequest(BaseModel):
    name: str = Field("", description="Full name")
    phone: str = ""
    aliases: List[str] = Field(default_factory=list)
    emails: List[str] = Field(default_factory=list)
    strict: bool = False
    min_score: int = 0
    max_hits: int = 200
    match_url: bool = True


class ScanResponse(BaseModel):
    input: Dict[str, Any]
    stats: Dict[str, Any]
    index_results: List[Dict[str, Any]]
    timestamp: int


@app.get("/healthz")
def healthz():
    return {"status": "ok", "service": APP_NAME, "version": APP_VERSION, "time": int(time.time())}


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse("/ui", status_code=307)


@app.get("/ui", response_class=HTMLResponse, include_in_schema=False)
def ui():
    # UI = full web viz cross-OS (force graph + timeline), sans libs externes
    page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>{APP_NAME}</title>
<link rel="stylesheet" href="/static/style.css?v={APP_VERSION}" />
</head>
<body>
<header class="top">
  <div class="brand">
    <div class="dot" title="status"></div>
    <div>
      <div class="title">{APP_NAME}</div>
      <div class="sub">OSINT index • clearnet only • live viz</div>
    </div>
  </div>

  <nav class="nav">
    <a class="btn ghost" href="/healthz" target="_blank">Health</a>
    <button id="btnExport" class="btn ghost" type="button">Export CSV</button>
  </nav>
</header>

<main class="grid">
  <section class="card">
    <h2>Scan</h2>
    <p class="muted">Start a scan and watch results stream in real time.</p>
    <details class="card" style="margin:10px 0;background:var(--panel2)">
      <summary style="cursor:pointer;font-weight:700">Quick help: Strict, Score, more results</summary>
      <ul style="line-height:1.5;color:var(--muted)">
        <li><b>Strict</b> keeps only hits containing (email or phone) AND (name or alias). Turn it off to broaden.</li>
        <li><b>Score</b> adds: email(+3), phone(+2), name(+2), alias(+1), URL(+1), .onion(+2), paste hosts(+1).</li>
        <li><b>Tips</b>: Provide at least one email or phone for stronger matches. Set min score to 0 to explore.</li>
        <li><b>Sources</b>: public indexers (clearnet referring to .onion): Ahmia, DuckDuckGo HTML, OnionSearchEngine, OnionLand, MetaGer.</li>
        <li><b>Rate limits</b>: increase <code>LEAKSCAN_SLEEP</code> (e.g. 1.2) if you see 403s.</li>
      </ul>
    </details>

    <form id="scanForm" class="form" autocomplete="off">
      <label>Full name <input id="name" name="name" placeholder="e.g. Jane Doe" /></label>
      <label>Phone <input id="phone" name="phone" placeholder="+337..." /></label>
      <label>Emails (comma-separated) <input id="emails" name="emails" placeholder="a@b.com, x@y.com" /></label>
      <label>Aliases (comma-separated) <input id="aliases" name="aliases" placeholder="alias1, alias2" /></label>

      <div class="row">
        <label class="small">Minimum score <input id="min_score" type="number" value="0" min="0" /></label>
        <label class="small">Max hits <input id="max_hits" type="number" value="200" min="1" /></label>
      </div>

      <div class="row toggles">
        <label class="check"><input id="strict" type="checkbox" /> Strict</label>
        <label class="check"><input id="match_url" type="checkbox" checked /> Match URL</label>
        <label class="check"><input id="leads_only" type="checkbox" /> Leads only (onion/paste/score≥2)</label>
      </div>

      <div class="actions">
        <button id="btnStart" class="btn primary" type="submit">✦ Start scan</button>
        <button id="btnStop" class="btn" type="button" disabled>Stop</button>
      </div>
    </form>

    <div class="status">
      <div class="spinner" id="spinner" hidden></div>
      <div>
        <div id="statusLine" class="statusLine">Ready.</div>
        <div id="statsLine" class="muted">—</div>
      </div>
    </div>

    <div class="hits">
      <div class="hitsHead">
        <div class="kpi"><span id="kept">0</span> kept hits</div>
        <div class="muted">Top sources: <span id="topsrc">—</span></div>
      </div>
      <div id="hitList" class="hitList"></div>
    </div>
  </section>

  <section class="card viz">
    <div class="vizHead">
      <h2>Live Graph</h2>
      <div class="vizBtns">
        <button class="btn ghost" id="btnPlay" type="button">Play</button>
        <button class="btn ghost" id="btnPause" type="button">Pause</button>
        <button class="btn ghost" id="btnReset" type="button">Reset</button>
      </div>
    </div>

    <canvas id="graph" width="1200" height="720"></canvas>

    <div class="timelineWrap">
      <div class="tlHead">
        <h3>Timeline</h3>
        <div class="muted" id="tlHint">—</div>
      </div>
      <div id="timeline" class="timeline"></div>
    </div>

    <p class="muted tip">Tip: even with 0 hits, the loader and timeline animate — the graph builds as hits arrive.</p>
  </section>
</main>

<script>window.__PORT__ = {PORT};</script>
<script src="/static/app.js?v={APP_VERSION}"></script>
</body>
</html>
"""
    return HTMLResponse(content=page, headers={"Cache-Control": "no-store"})


@app.post("/scan", response_model=ScanResponse)
def scan(payload: ScanRequest, _: None = Depends(check_token)):
    res = core_scan(
        name=payload.name,
        phone_raw=payload.phone,
        aliases=payload.aliases,
        emails=payload.emails,
        strict=payload.strict,
        min_score=payload.min_score,
        max_hits=payload.max_hits,
        match_url=payload.match_url,
    )
    global LAST_RESULTS
    LAST_RESULTS = res
    return res


@app.post("/scan_stream")
def scan_stream(payload: ScanRequest, _: None = Depends(check_token)):
    def gen():
        global LAST_RESULTS
        collected: List[Dict[str, Any]] = []
        last_stats: Dict[str, Any] = {}

        for ev in core_scan_stream(
            name=payload.name,
            phone_raw=payload.phone,
            aliases=payload.aliases,
            emails=payload.emails,
            strict=payload.strict,
            min_score=payload.min_score,
            max_hits=payload.max_hits,
            match_url=payload.match_url,
        ):
            if ev.get("type") == "hit":
                collected.append(ev["hit"])
            if "stats" in ev:
                last_stats = ev["stats"]
            yield (json.dumps(ev, ensure_ascii=False) + "\n").encode("utf-8")

        LAST_RESULTS = {
            "input": payload.model_dump(),
            "stats": last_stats,
            "index_results": collected,
            "timestamp": int(time.time()),
        }

    return StreamingResponse(gen(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})


@app.get("/export.csv")
def export_csv():
    results = LAST_RESULTS or {}
    hits = results.get("index_results") or []
    # CSV minimal
    import io
    import csv
    fields = ["source", "score", "tags", "title", "url", "snippet"]
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fields)
    w.writeheader()
    for h in hits:
        row = {k: h.get(k, "") for k in fields}
        if isinstance(row.get("tags"), list):
            row["tags"] = "|".join(row["tags"])
        w.writerow(row)

    data = buf.getvalue().encode("utf-8")
    filename = f"leakscan_{int(time.time())}.csv"
    return Response(
        content=data,
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}",
                 "Cache-Control": "no-store"},
    )


def _host_and_port_from_url(u: str) -> Tuple[str, int]:
    try:
        pu = urlparse(u)
        host = pu.hostname or ""
        if pu.port:
            port = int(pu.port)
        else:
            port = 443 if (pu.scheme or "").lower() == "https" else 80
        return host, port
    except Exception:
        return "", 0


@app.get("/connections.json")
def connections():
    results = LAST_RESULTS or {}
    features = []
    for h in results.get("index_results", []) or []:
        url = h.get("url", "")
        title = h.get("title", "")
        source = h.get("source", "")
        score = int(h.get("score", 0) or 0)
        host, port = _host_and_port_from_url(url)
        props = {
            "remote_host": host,
            "remote_ip": "",
            "port": port,
            "process": source or "leak",
            "app": source or "leak",
            "title": title,
            "url": url,
            "score": score,
            "tags": h.get("tags", []),
        }
        features.append({"type": "Feature", "properties": props})
    return JSONResponse({"type": "FeatureCollection", "features": features})


@app.get("/devices.json")
def devices():
    results = LAST_RESULTS or {}
    sources = []
    for h in results.get("index_results", []) or []:
        src = (h.get("source") or "leak").strip()
        if src and src not in sources:
            sources.append(src)
    features = []
    for i, src in enumerate(sources[:6] or ["leak"]):
        features.append({"type": "Feature", "properties": {
                        "device": src, "os": "n/a", "id": f"dev{i+1}"}})
    return JSONResponse({"type": "FeatureCollection", "features": features})
