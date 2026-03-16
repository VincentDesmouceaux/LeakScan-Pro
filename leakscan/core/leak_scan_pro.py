#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from __future__ import annotations
from bs4 import BeautifulSoup
import requests
from urllib.parse import urlparse, parse_qs

import os
import re
import csv
import json
import time
import sys
import unicodedata
from typing import Any, Dict, List, Tuple, Optional, Generator, Protocol


class IndexerFn(Protocol):
    def __call__(
        self, q: str, session: requests.Session) -> List[Dict[str, str]]: ...


IndexerSpec = Tuple[str, IndexerFn]


try:
    import socks  # type: ignore
    HAS_SOCKS = True
except Exception:
    HAS_SOCKS = False

# ---------------------------------------------------------------------
# CONFIG
# ---------------------------------------------------------------------

UA = os.getenv(
    "LEAKSCAN_UA",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"
)

TIMEOUT = int(os.getenv("LEAKSCAN_TIMEOUT", "35") or 35)
SLEEP = float(os.getenv("LEAKSCAN_SLEEP", "0.7") or 0.7)
DEBUG = os.getenv("LEAKSCAN_DEBUG", "").lower() in {"1", "true", "yes"}

MAX_QUERIES = int(os.getenv("LEAKSCAN_MAX_QUERIES", "80")
                  or 80)  # un peu moins = moins de blocages
MAX_COMBOS = int(os.getenv("LEAKSCAN_MAX_COMBOS", "18") or 18)

# IMPORTANT: disable proxy env by default (prevents clearnet traffic going through Tor / being blocked)
TRUST_ENV = os.getenv("LEAKSCAN_TRUST_ENV", "").lower() in {"1", "true", "yes"}

ENABLE_ONION_RESOLVER = os.getenv("ENABLE_ONION_RESOLVER", "").lower() in {
    "1", "true", "yes", "on", "y"}

# Defaults for embedded tor in docker (127.0.0.1:9050). Override if you use host tor.
TOR_SOCKS_HOST = os.getenv(
    "TOR_SOCKS_HOST", "127.0.0.1").strip() or "127.0.0.1"
TOR_SOCKS_PORT = int(os.getenv("TOR_SOCKS_PORT", "9050") or 9050)

ONION_RESOLVE_TIMEOUT = int(os.getenv("ONION_RESOLVE_TIMEOUT", "18") or 18)
ONION_RESOLVE_MAX = int(os.getenv("ONION_RESOLVE_MAX", "6") or 6)
ONION_RESOLVE_SLEEP = float(os.getenv("ONION_RESOLVE_SLEEP", "0.8") or 0.8)

INDEXER_FAIL_DISABLE = int(
    os.getenv("LEAKSCAN_INDEXER_FAIL_DISABLE", "3") or 3)

# Bias search toward leak contexts (EN/FR) — applied mainly to email/phone/combined queries
LEAK_QUERY_TERMS: List[str] = [
    "leak", "leaks", "breach", "dump", "database", "db",
    "password", "passwords", "credentials", "combo", "hash", "paste",
    "fuite", "violation", "base de données", "mdp", "mot de passe",
]

LEAK_DOMAIN_HINTS: List[str] = [
    "pastebin.com", "ghostbin", "rentry.org", "telegra.ph", "justpaste.it",
    "0bin", "zerobin", "mega.nz", "anonfiles", "gofile.io", "mediafire.com",
]

# ---------------------------------------------------------------------
# UTILS
# ---------------------------------------------------------------------


def log(*a):
    if DEBUG:
        print("[DEBUG]", *a, file=sys.stderr)


def unaccent(s: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFD", s)
        if unicodedata.category(c) != "Mn"
    )


def _norm(s: str) -> str:
    s = unaccent(s or "").lower()
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _as_str(v) -> str:
    if v is None:
        return ""
    if isinstance(v, list):
        return " ".join(str(x) for x in v if x)
    return str(v)


def _digits_only(s: str) -> str:
    return re.sub(r"\D+", "", s or "")


def _contains_phone(text: str, phone_digits: str) -> bool:
    if not phone_digits or len(phone_digits) < 8:
        return False
    return phone_digits in _digits_only(text)


def _extract_snippet(a) -> str:
    c = a.find_parent(["li", "div", "article", "section"]) or a.parent
    txt = c.get_text(" ", strip=True) if c else a.get_text(" ", strip=True)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt[:700]


def _is_email(q: str) -> bool:
    return "@" in (q or "")


def _is_phone(q: str) -> bool:
    return len(_digits_only(q)) >= 8


def _is_quoted(q: str) -> bool:
    q = (q or "").strip()
    return len(q) >= 2 and q[0] == '"' and q[-1] == '"'


def _dedupe_keep_order(items: List[str]) -> List[str]:
    seen: set[str] = set()
    out: List[str] = []
    for x in items:
        x = (x or "").strip()
        if not x:
            continue
        if x not in seen:
            out.append(x)
            seen.add(x)
    return out


def _expand_queries(bases: List[str]) -> List[str]:
    """
    Expand base queries:
      - Prioritize contacts (email/phone), then identity (quoted name/name/alias).
      - Add combined queries (email + "name") and (phone + "name") to feed STRICT.
      - Add leak terms mostly to contact & combined queries (less noise, less blocks).
      - Keep within MAX_QUERIES.
    """
    raw = _dedupe_keep_order([b.strip() for b in bases if b and b.strip()])

    emails = _dedupe_keep_order([q for q in raw if _is_email(q)])
    phones = _dedupe_keep_order([q for q in raw if _is_phone(q)])
    quoted_names = _dedupe_keep_order([q for q in raw if _is_quoted(q)])
    # unquoted identities
    names_aliases = _dedupe_keep_order([q for q in raw if (
        not _is_email(q) and not _is_phone(q) and not _is_quoted(q))])

    primary: List[str] = []
    primary += emails
    primary += phones
    primary += quoted_names
    primary += names_aliases

    # Combined STRICT-friendly queries: ("name" email) etc.
    combos: List[str] = []
    for e in emails:
        for qn in quoted_names[:2] + ([f"\"{names_aliases[0]}\""] if names_aliases else []):
            combos.append(f"{qn} {e}")
            combos.append(f"{e} {qn}")
    for p in phones:
        for qn in quoted_names[:2] + ([f"\"{names_aliases[0]}\""] if names_aliases else []):
            combos.append(f"{qn} {p}")
            combos.append(f"{p} {qn}")

    combos = _dedupe_keep_order(combos)[:MAX_COMBOS]

    # Leak-biased expansions (apply to email/phone/combos mainly)
    biased: List[str] = []
    for q in (emails + phones + combos):
        for kw in LEAK_QUERY_TERMS:
            biased.append(f"{q} {kw}")

    # site: expansions for contact-ish queries
    site_qs: List[str] = []
    for q in (emails + phones):
        for dom in LEAK_DOMAIN_HINTS:
            site_qs.append(f"site:{dom} {q}")

    merged: List[str] = []
    merged += primary
    merged += combos
    # interleave biased lightly (avoid instant rate-limit)
    merged += biased[: max(0, MAX_QUERIES // 2)]
    merged += site_qs

    final = _dedupe_keep_order(merged)[:MAX_QUERIES]
    return final


# ---------------------------------------------------------------------
# SESSIONS / FETCH
# ---------------------------------------------------------------------


def _make_session(*, use_tor: bool) -> requests.Session:
    s = requests.Session()
    s.trust_env = TRUST_ENV  # default False unless you set LEAKSCAN_TRUST_ENV=1
    if use_tor:
        if not HAS_SOCKS:
            log("tor_session", "PySocks missing; tor proxies disabled")
        else:
            s.proxies.update(_onion_proxies())
    return s


def _fetch(url: str, params: Dict[str, str], session: Optional[requests.Session] = None) -> str:
    headers = {
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.8",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
        "Connection": "keep-alive",
    }

    last_exc: Optional[BaseException] = None
    s = session or requests

    for attempt in range(3):
        try:
            log("fetch", url, params, "attempt", attempt + 1)
            r = s.get(
                url,
                params=params,
                headers=headers,
                timeout=TIMEOUT,
                allow_redirects=True,
            )
            r.raise_for_status()
            return r.text
        except BaseException as e:
            last_exc = e
            time.sleep(1.2 + attempt * 1.7)

    raise RuntimeError(f"Fetch failed after retries: {url}") from last_exc


# ---------------------------------------------------------------------
# OPTIONAL: RESOLVE .ONION THROUGH TOR SOCKS
# ---------------------------------------------------------------------


def _onion_proxies() -> Dict[str, str]:
    return {
        "http": f"socks5h://{TOR_SOCKS_HOST}:{TOR_SOCKS_PORT}",
        "https": f"socks5h://{TOR_SOCKS_HOST}:{TOR_SOCKS_PORT}",
    }


def _resolve_onion_once(url: str, session: Optional[requests.Session] = None) -> Optional[str]:
    if not url or ".onion" not in url.lower():
        return None
    if not HAS_SOCKS:
        log("onion_resolver", "disabled_no_pysocks")
        return None
    s = session or _make_session(use_tor=True)
    try:
        headers = {
            "User-Agent": UA,
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.8",
        }
        r = s.get(url, headers=headers,
                  timeout=ONION_RESOLVE_TIMEOUT, allow_redirects=True)
        r.raise_for_status()
        html = r.text or ""
        soup = BeautifulSoup(html, "html.parser")
        title = _as_str(soup.title.string if soup.title else "").strip()
        body = _as_str(soup.get_text(" ", strip=True))
        snippet = (title + " — " + body) if title else body
        snippet = re.sub(r"\s+", " ", snippet).strip()[:800]
        return snippet or None
    except Exception as e:
        log("onion_resolve_error", url, str(e))
        return None


def enrich_onion_hits_inplace(hits: List[Dict[str, Any]]) -> int:
    if not ENABLE_ONION_RESOLVER:
        return 0
    if not HAS_SOCKS:
        log("onion_resolver", "PySocks missing — set PySocks in requirements")
        return 0
    count = 0
    s = _make_session(use_tor=True)
    for h in hits:
        if count >= max(0, ONION_RESOLVE_MAX):
            break
        url = _as_str(h.get("url")).strip()
        if not url or ".onion" not in url.lower():
            continue
        sn = _resolve_onion_once(url, session=s)
        if sn:
            prev = _as_str(h.get("snippet"))
            h["snippet"] = (prev + " | [onion] " + sn)[:1000] if prev else sn
            tags = list(set((h.get("tags") or []) + ["onion_resolved"]))
            h["tags"] = tags
            try:
                h["score"] = int(h.get("score", 0) or 0) + 1
            except Exception:
                pass
            count += 1
            time.sleep(ONION_RESOLVE_SLEEP)
    log("onion_resolver", f"enriched={count}")
    return count


# ---------------------------------------------------------------------
# INDEXERS
# ---------------------------------------------------------------------


def _parse_ahmia(html: str) -> List[Tuple[str, str, str]]:
    soup = BeautifulSoup(html, "html.parser")
    out: List[Tuple[str, str, str]] = []
    for a in soup.find_all("a", href=True):
        href = _as_str(a.get("href")).strip()
        if not href:
            continue

        if "/search/redirect" in href:
            try:
                full = "https://ahmia.fi" + href
                qs = parse_qs(urlparse(full).query)
                real = _as_str(qs.get("redirect_url", [""])[0])
                if real:
                    out.append((a.get_text(" ", strip=True)
                               or real, real, _extract_snippet(a)))
            except Exception:
                pass
        else:
            if ".onion" in href:
                out.append((a.get_text(" ", strip=True)
                           or href, href, _extract_snippet(a)))
    return out


def search_ahmia(q: str, session: requests.Session) -> List[Dict[str, str]]:
    try:
        html = _fetch("https://ahmia.fi/search/", {"q": q}, session=session)
        return [{"source": "ahmia", "title": t, "url": u, "snippet": s} for t, u, s in _parse_ahmia(html)]
    except Exception as e:
        log("ahmia error", e)
        return []


def search_duckduckgo(q: str, session: requests.Session) -> List[Dict[str, str]]:
    try:
        html = _fetch("https://html.duckduckgo.com/html/",
                      {"q": q}, session=session)
        if ("anomaly.js" in html) or ("anomaly-modal" in html) or ("data-testid=\"anomaly-modal\"" in html):
            log("ddg_blocked", "anomaly_html")
            return []
        soup = BeautifulSoup(html, "html.parser")
        out: List[Dict[str, str]] = []
        for a in soup.select("a.result__a[href]"):
            href = _as_str(a.get("href")).strip()
            if href.startswith("http"):
                out.append({
                    "source": "duckduckgo",
                    "title": a.get_text(" ", strip=True),
                    "url": href,
                    "snippet": _extract_snippet(a),
                })
        return out
    except Exception as e:
        log("ddg error", e)
        return []


def search_onionsearchengine(q: str, session: requests.Session) -> List[Dict[str, str]]:
    bases = ["https://onionsearchengine.com/search",
             "https://www.onionsearchengine.com/search"]
    for base in bases:
        try:
            html = _fetch(base, {"q": q}, session=session)
            soup = BeautifulSoup(html, "html.parser")
            out: List[Dict[str, str]] = []
            for a in soup.find_all("a", href=True):
                href = _as_str(a.get("href")).strip()
                if not href or not href.startswith("http"):
                    continue
                # reduce noise: keep onion links only
                if ".onion" not in href.lower():
                    continue
                out.append({
                    "source": "onionsearchengine",
                    "title": a.get_text(" ", strip=True) or href,
                    "url": href,
                    "snippet": _extract_snippet(a),
                })
            return out
        except Exception as e:
            log("onionsearchengine error", f"{base}: {e}")
            continue
    return []


def search_onionland(q: str, session: requests.Session) -> List[Dict[str, str]]:
    try:
        html = _fetch("https://onionlandsearchengine.com/search",
                      {"q": q}, session=session)
        soup = BeautifulSoup(html, "html.parser")
        out: List[Dict[str, str]] = []
        for a in soup.find_all("a", href=True):
            href = _as_str(a.get("href")).strip()
            if not href or not href.startswith("http"):
                continue
            if ".onion" not in href.lower():
                continue
            out.append({
                "source": "onionland",
                "title": a.get_text(" ", strip=True) or href,
                "url": href,
                "snippet": _extract_snippet(a),
            })
        return out
    except Exception as e:
        log("onionland error", e)
        return []


def search_searxng(q: str, session: requests.Session) -> List[Dict[str, str]]:
    base = os.getenv("SEARX_URL", "").strip().rstrip("/")
    if not base:
        return []
    url = f"{base}/search"
    try:
        txt = _fetch(url, {"q": q, "format": "json",
                     "safesearch": "0"}, session=session)
        try:
            data = json.loads(txt)
        except Exception:
            return []
        out: List[Dict[str, str]] = []
        for it in (data.get("results") or []):
            link = _as_str(it.get("url")).strip()
            if not link.startswith("http"):
                continue
            title = _as_str(it.get("title") or it.get("pretty_url") or link)
            snippet = _as_str(it.get("content") or "")
            out.append({
                "source": "searxng",
                "title": title,
                "url": link,
                "snippet": snippet,
            })
        return out
    except Exception as e:
        log("searxng error", e)
        return []


def search_mojeek(q: str, session: requests.Session) -> List[Dict[str, str]]:
    try:
        html = _fetch("https://www.mojeek.com/search",
                      {"q": q}, session=session)
        soup = BeautifulSoup(html, "html.parser")
        out: List[Dict[str, str]] = []
        for a in soup.select("a.result-title[href]"):
            href = _as_str(a.get("href")).strip()
            if href.startswith("http"):
                out.append({
                    "source": "mojeek",
                    "title": a.get_text(" ", strip=True),
                    "url": href,
                    "snippet": _extract_snippet(a),
                })
        return out
    except Exception as e:
        log("mojeek error", e)
        return []


def _init_indexers() -> List[IndexerSpec]:
    name_to_fn: Dict[str, IndexerFn] = {
        "ahmia": search_ahmia,
        "duckduckgo": search_duckduckgo,
        "onionsearchengine": search_onionsearchengine,
        "onionland": search_onionland,
        "searxng": search_searxng,
        "mojeek": search_mojeek,
    }

    def enabled(name: str) -> bool:
        if name == "searxng":
            return bool(os.getenv("SEARX_URL", "").strip())
        if name == "duckduckgo":
            return os.getenv("LEAKSCAN_ENABLE_DDG", "").lower() in {"1", "true", "yes"}
        if name in {"onionsearchengine", "onionland"}:
            return os.getenv("LEAKSCAN_ENABLE_ONION_INDEXERS", "").lower() in {"1", "true", "yes"}
        return True

    wanted = os.getenv("LEAKSCAN_INDEXERS", "").strip()
    idx: List[IndexerSpec] = []

    if wanted:
        for name in [w.strip().lower() for w in wanted.split(",") if w.strip()]:
            fn = name_to_fn.get(name)
            if fn and enabled(name):
                idx.append((name, fn))
        if idx:
            return idx

    # ✅ defaults "no-config" : rapides + stables
    idx = [("ahmia", search_ahmia), ("mojeek", search_mojeek)]
    if enabled("searxng"):
        idx.append(("searxng", search_searxng))
    return idx


INDEXERS = _init_indexers()

# ---------------------------------------------------------------------
# MATCH / SCORE
# ---------------------------------------------------------------------


def _score_hit(
    title: str,
    url: str,
    snippet: str,
    name: str,
    aliases: List[str],
    emails: List[str],
    phone_raw: str,
    strict: bool,
    min_score: int,
    match_url: bool,
) -> Tuple[int, List[str], bool, Dict[str, bool], Optional[str]]:
    tags: List[str] = []
    score = 0

    text = f"{title} {snippet}"
    text_n = _norm(text)
    url_n = _norm(url)

    name_n = _norm(name)
    aliases_n = [_norm(a) for a in aliases if _norm(a)]
    emails_n = [(_norm(e)).replace(" ", "") for e in emails if e and "@" in e]
    phone_digits = _digits_only(phone_raw)

    email_hit = False
    for e in emails_n:
        if not e:
            continue
        blob = (text_n.replace(" ", "") + " " + url_n.replace(" ", ""))
        if e in blob:
            email_hit = True
            score += 3
            tags.append("email")
            break

    phone_hit = False
    if phone_digits and len(phone_digits) >= 8:
        if _contains_phone(text, phone_digits) or (match_url and _contains_phone(url, phone_digits)):
            phone_hit = True
            score += 2
            tags.append("phone")

    name_hit = False
    if name_n and len(name_n) >= 3 and name_n in text_n:
        name_hit = True
        score += 2
        tags.append("name")

    alias_hit = False
    for a in aliases_n:
        if a and len(a) >= 2 and (a in text_n or (match_url and a in url_n)):
            alias_hit = True
            score += 1
            tags.append("alias")
            break

    if match_url and (email_hit or phone_hit or alias_hit or name_hit):
        score += 1
        tags.append("url")

    if ".onion" in url.lower() or ".onion" in text.lower():
        score += 2
        tags.append("onion")

    u_all = (url + " " + text).lower()
    for hint in LEAK_DOMAIN_HINTS:
        if hint in u_all:
            score += 1
            tags.append("leak_host")
            break

    keep = score >= int(min_score)

    drop_reason: Optional[str] = None
    if strict:
        if not ((email_hit or phone_hit) and (name_hit or alias_hit)):
            keep = False
            drop_reason = "strict_missing_contact_or_identity"

    if not keep and drop_reason is None:
        drop_reason = "score_below_min"

    matches = {
        "email": email_hit,
        "phone": phone_hit,
        "name": name_hit,
        "alias": alias_hit,
        "url": bool(match_url and (email_hit or phone_hit or alias_hit or name_hit)),
    }

    return score, sorted(set(tags)), keep, matches, drop_reason


# ---------------------------------------------------------------------
# PUBLIC API
# ---------------------------------------------------------------------


def scan_stream(
    name: str,
    phone_raw: str,
    aliases: List[str],
    emails: List[str],
    strict: bool = True,
    min_score: int = 4,
    max_hits: int = 200,
    match_url: bool = True,
) -> Generator[Dict[str, Any], None, None]:
    t0 = time.time()

    bases = [
        _as_str(name).strip(),
        f"\"{_as_str(name).strip()}\"" if _as_str(name).strip() else "",
        *_as_str(phone_raw).strip().split("\n"),
        *[a.strip() for a in aliases if a and a.strip()],
        *[e.strip() for e in emails if e and e.strip()],
    ]
    queries = _expand_queries(bases)

    clearnet = _make_session(use_tor=False)

    raw_total = 0
    kept_total = 0
    errors: Dict[str, int] = {}
    top_sources: Dict[str, int] = {}
    seen_urls: set[str] = set()
    kept: List[Dict[str, Any]] = []

    idx_fail: Dict[str, int] = {}

    yield {"type": "start", "queries": len(queries), "t0": int(t0), "trust_env": TRUST_ENV}

    for qi, q in enumerate(queries, start=1):
        dropped_preview: List[Dict[str, Any]] = []

        for idx_name, idx_fn in INDEXERS:
            if idx_fail.get(idx_name, 0) >= INDEXER_FAIL_DISABLE:
                continue

            try:
                results = idx_fn(q, session=clearnet)
                raw_total += len(results)
                yield {"type": "query", "q": q, "idx": idx_name, "raw": len(results), "i": qi, "n": len(queries)}

                for r in results:
                    title = r.get("title", "") or ""
                    url = r.get("url", "") or ""
                    snippet = r.get("snippet", "") or ""

                    if not url or url in seen_urls:
                        continue

                    score, tags, keep, matches, drop_reason = _score_hit(
                        title=title,
                        url=url,
                        snippet=snippet,
                        name=name,
                        aliases=aliases,
                        emails=emails,
                        phone_raw=phone_raw,
                        strict=strict,
                        min_score=min_score,
                        match_url=match_url,
                    )

                    hit = {
                        "source": r.get("source", idx_name),
                        "title": title[:300],
                        "url": url,
                        "snippet": snippet[:700],
                        "score": int(score),
                        "tags": tags,
                        "matches": matches,
                        "ts": int(time.time()),
                    }

                    seen_urls.add(url)

                    if keep:
                        kept_total += 1
                        kept.append(hit)
                        src = hit["source"] or "unknown"
                        top_sources[src] = top_sources.get(src, 0) + 1
                        yield {"type": "hit", "hit": hit}

                        if kept_total >= int(max_hits):
                            break
                    else:
                        if drop_reason and len(dropped_preview) < 20:
                            dropped_preview.append(
                                {**hit, "drop_reason": drop_reason})

                if kept_total >= int(max_hits):
                    break

            except Exception as e:
                idx_fail[idx_name] = idx_fail.get(idx_name, 0) + 1
                errors[idx_name] = errors.get(idx_name, 0) + 1
                yield {"type": "error", "idx": idx_name, "q": q, "msg": str(e)[:240], "fails": idx_fail[idx_name]}
            finally:
                time.sleep(SLEEP)

        tops = sorted(top_sources.items(),
                      key=lambda kv: kv[1], reverse=True)[:3]
        yield {
            "type": "stats",
            "stats": {
                "raw": raw_total,
                "kept": kept_total,
                "errors": errors,
                "top_sources": tops,
                "elapsed_s": round(time.time() - t0, 2),
                "dropped_preview": dropped_preview,
            },
        }

        if kept_total >= int(max_hits):
            break

    yield {"type": "done", "stats": {"raw": raw_total, "kept": kept_total, "errors": errors}}


def scan(
    name: str,
    phone_raw: str,
    aliases: List[str],
    emails: List[str],
    strict: bool = True,
    min_score: int = 4,
    max_hits: int = 200,
    match_url: bool = True,
) -> Dict[str, Any]:
    collected: List[Dict[str, Any]] = []
    last_stats: Dict[str, Any] = {}
    for ev in scan_stream(
        name=name,
        phone_raw=phone_raw,
        aliases=aliases,
        emails=emails,
        strict=strict,
        min_score=min_score,
        max_hits=max_hits,
        match_url=match_url,
    ):
        if ev.get("type") == "hit":
            collected.append(ev["hit"])
        if ev.get("type") == "stats":
            last_stats = ev.get("stats", last_stats)

    try:
        enrich_onion_hits_inplace(collected)
    except Exception:
        pass

    return {
        "input": {"name": name, "aliases": aliases, "emails": emails, "phone": phone_raw},
        "stats": last_stats,
        "index_results": collected[:max_hits],
        "timestamp": int(time.time()),
    }


def save_outputs(res: Dict[str, Any], base: str) -> Tuple[str, str]:
    jp = f"{base}.json"
    cp = f"{base}.csv"

    with open(jp, "w", encoding="utf-8") as f:
        json.dump(res, f, indent=2, ensure_ascii=False)

    fields = ["source", "score", "tags", "title", "url", "snippet", "ts"]
    with open(cp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for h in res.get("index_results", []):
            row = {k: h.get(k, "") for k in fields}
            if isinstance(row.get("tags"), list):
                row["tags"] = "|".join(row["tags"])
            w.writerow(row)

    return jp, cp
