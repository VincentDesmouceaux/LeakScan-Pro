#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import csv
import json
import os
import re
import sys
import time
import unicodedata

from html import unescape
from html.parser import HTMLParser
from typing import Any, Dict, Generator, List, Optional, Protocol, Tuple
from urllib.parse import parse_qs, urlparse

import requests


# ---------------------------------------------------------------------
# TYPES
# ---------------------------------------------------------------------


class IndexerFn(Protocol):
    def __call__(
        self,
        q: str,
        session: requests.Session,
    ) -> List[Dict[str, str]]:
        ...


IndexerSpec = Tuple[str, IndexerFn]


# ---------------------------------------------------------------------
# OPTIONAL SOCKS SUPPORT
# ---------------------------------------------------------------------

try:
    import socks  # type: ignore  # noqa: F401

    HAS_SOCKS = True
except Exception:
    HAS_SOCKS = False


# ---------------------------------------------------------------------
# CONFIG
# ---------------------------------------------------------------------

UA = os.getenv(
    "LEAKSCAN_UA",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) "
    "Version/17.0 Safari/605.1.15",
)

TIMEOUT = int(os.getenv("LEAKSCAN_TIMEOUT", "35") or 35)
SLEEP = float(os.getenv("LEAKSCAN_SLEEP", "0.7") or 0.7)

DEBUG = os.getenv(
    "LEAKSCAN_DEBUG",
    "",
).lower() in {"1", "true", "yes"}

MAX_QUERIES = int(os.getenv("LEAKSCAN_MAX_QUERIES", "80") or 80)
MAX_COMBOS = int(os.getenv("LEAKSCAN_MAX_COMBOS", "18") or 18)

TRUST_ENV = os.getenv(
    "LEAKSCAN_TRUST_ENV",
    "",
).lower() in {"1", "true", "yes"}

ENABLE_ONION_RESOLVER = os.getenv(
    "ENABLE_ONION_RESOLVER",
    "",
).lower() in {"1", "true", "yes", "on", "y"}

TOR_SOCKS_HOST = (
    os.getenv("TOR_SOCKS_HOST", "127.0.0.1").strip()
    or "127.0.0.1"
)

TOR_SOCKS_PORT = int(os.getenv("TOR_SOCKS_PORT", "9050") or 9050)
ONION_RESOLVE_TIMEOUT = int(os.getenv("ONION_RESOLVE_TIMEOUT", "18") or 18)
ONION_RESOLVE_MAX = int(os.getenv("ONION_RESOLVE_MAX", "6") or 6)
ONION_RESOLVE_SLEEP = float(os.getenv("ONION_RESOLVE_SLEEP", "0.8") or 0.8)

INDEXER_FAIL_DISABLE = int(
    os.getenv("LEAKSCAN_INDEXER_FAIL_DISABLE", "3") or 3
)


LEAK_QUERY_TERMS: List[str] = [
    "leak",
    "leaks",
    "breach",
    "dump",
    "database",
    "db",
    "password",
    "passwords",
    "credentials",
    "combo",
    "hash",
    "paste",
    "fuite",
    "violation",
    "base de données",
    "mdp",
    "mot de passe",
]


LEAK_DOMAIN_HINTS: List[str] = [
    "pastebin.com",
    "ghostbin",
    "rentry.org",
    "telegra.ph",
    "justpaste.it",
    "0bin",
    "zerobin",
    "mega.nz",
    "anonfiles",
    "gofile.io",
    "mediafire.com",
]


# ---------------------------------------------------------------------
# UTILS
# ---------------------------------------------------------------------


def log(*args: Any) -> None:
    if DEBUG:
        print(
            "[DEBUG]",
            *args,
            file=sys.stderr,
            flush=True,
        )


def _clean_text(value: str) -> str:
    value = unescape(value or "")
    return re.sub(r"\s+", " ", value).strip()


def unaccent(s: str) -> str:
    return "".join(
        c
        for c in unicodedata.normalize("NFD", s)
        if unicodedata.category(c) != "Mn"
    )


def _norm(s: str) -> str:
    s = unaccent(s or "").lower()
    return re.sub(r"\s+", " ", s).strip()


def _as_str(value: Any) -> str:
    if value is None:
        return ""

    if isinstance(value, list):
        return " ".join(str(x) for x in value if x)

    return str(value)


def _digits_only(s: str) -> str:
    return re.sub(r"\D+", "", s or "")


def _phone_variants(phone_raw: str) -> List[str]:
    digits = _digits_only(phone_raw)

    if not digits:
        return []

    variants = {digits}

    if digits.startswith("33") and len(digits) == 11:
        variants.add("0" + digits[2:])

    if digits.startswith("0") and len(digits) == 10:
        variants.add("33" + digits[1:])

    if len(digits) > 10:
        variants.add(digits[-10:])

    return sorted(variants, key=len, reverse=True)


def _contains_phone(
    text: str,
    phone_raw: str,
) -> bool:
    text_digits = _digits_only(text)

    if not text_digits:
        return False

    for variant in _phone_variants(phone_raw):
        if len(variant) >= 8 and variant in text_digits:
            return True

    return False


def _is_email(q: str) -> bool:
    return "@" in (q or "")


def _is_phone(q: str) -> bool:
    return len(_digits_only(q)) >= 8


def _is_quoted(q: str) -> bool:
    q = (q or "").strip()
    return (
        len(q) >= 2
        and q[0] == '"'
        and q[-1] == '"'
    )


def _dedupe_keep_order(items: List[str]) -> List[str]:
    seen: set[str] = set()
    out: List[str] = []

    for item in items:
        item = (item or "").strip()

        if not item or item in seen:
            continue

        seen.add(item)
        out.append(item)

    return out


# ---------------------------------------------------------------------
# HTML PARSER - STANDARD LIBRARY ONLY
# ---------------------------------------------------------------------


class LinkCollector(HTMLParser):
    """
    Replaces BeautifulSoup.

    Collects:
      - title
      - visible page text
      - links and their labels
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)

        self.links: List[Dict[str, str]] = []
        self.text_parts: List[str] = []

        self._in_title = False
        self._title_parts: List[str] = []

        self._current_href: Optional[str] = None
        self._current_link_text: List[str] = []

        self._ignore_depth = 0

    def handle_starttag(
        self,
        tag: str,
        attrs: List[Tuple[str, Optional[str]]],
    ) -> None:
        tag = tag.lower()

        if tag in {"script", "style", "noscript", "svg"}:
            self._ignore_depth += 1
            return

        if self._ignore_depth:
            return

        if tag == "title":
            self._in_title = True

        if tag == "a":
            attrs_dict = dict(attrs)
            self._current_href = (attrs_dict.get("href") or "").strip()
            self._current_link_text = []

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()

        if tag in {"script", "style", "noscript", "svg"}:
            if self._ignore_depth > 0:
                self._ignore_depth -= 1
            return

        if self._ignore_depth:
            return

        if tag == "title":
            self._in_title = False

        if tag == "a" and self._current_href is not None:
            label = _clean_text(" ".join(self._current_link_text))

            self.links.append(
                {
                    "href": self._current_href,
                    "text": label,
                }
            )

            self._current_href = None
            self._current_link_text = []

    def handle_data(self, data: str) -> None:
        if self._ignore_depth:
            return

        value = _clean_text(data)

        if not value:
            return

        self.text_parts.append(value)

        if self._in_title:
            self._title_parts.append(value)

        if self._current_href is not None:
            self._current_link_text.append(value)

    @property
    def title(self) -> str:
        return _clean_text(" ".join(self._title_parts))

    @property
    def text(self) -> str:
        return _clean_text(" ".join(self.text_parts))


def _parse_html(html: str) -> LinkCollector:
    parser = LinkCollector()

    try:
        parser.feed(html or "")
        parser.close()
    except Exception as exc:
        log("html_parser_error", str(exc))

    return parser


def _snippet_from_document(
    document_text: str,
    label: str,
    limit: int = 700,
) -> str:
    text = _clean_text(document_text)
    label = _clean_text(label)

    if not text:
        return ""

    if label:
        pos = text.lower().find(label.lower())

        if pos >= 0:
            start = max(0, pos - 180)
            end = min(len(text), pos + len(label) + 420)
            return text[start:end][:limit]

    return text[:limit]


# ---------------------------------------------------------------------
# QUERY GENERATION
# ---------------------------------------------------------------------


def _expand_queries(bases: List[str]) -> List[str]:
    raw = _dedupe_keep_order(
        [b.strip() for b in bases if b and b.strip()]
    )

    emails = _dedupe_keep_order(
        [q for q in raw if _is_email(q)]
    )

    phones = _dedupe_keep_order(
        [q for q in raw if _is_phone(q)]
    )

    quoted_names = _dedupe_keep_order(
        [q for q in raw if _is_quoted(q)]
    )

    names_aliases = _dedupe_keep_order(
        [
            q
            for q in raw
            if not _is_email(q)
            and not _is_phone(q)
            and not _is_quoted(q)
        ]
    )

    primary: List[str] = []
    primary += emails
    primary += phones
    primary += quoted_names
    primary += names_aliases

    combos: List[str] = []
    identity_queries = list(quoted_names[:2])

    if names_aliases:
        identity_queries.append(f'"{names_aliases[0]}"')

    for email in emails:
        for identity in identity_queries:
            combos.append(f"{identity} {email}")
            combos.append(f"{email} {identity}")

    for phone in phones:
        for identity in identity_queries:
            combos.append(f"{identity} {phone}")
            combos.append(f"{phone} {identity}")

    combos = _dedupe_keep_order(combos)[:MAX_COMBOS]

    biased: List[str] = []

    for q in emails + phones + combos:
        for keyword in LEAK_QUERY_TERMS:
            biased.append(f"{q} {keyword}")

    site_queries: List[str] = []

    for q in emails + phones:
        for domain in LEAK_DOMAIN_HINTS:
            site_queries.append(f"site:{domain} {q}")

    merged: List[str] = []
    merged += primary
    merged += combos
    merged += biased[: max(0, MAX_QUERIES // 2)]
    merged += site_queries

    return _dedupe_keep_order(merged)[:MAX_QUERIES]


# ---------------------------------------------------------------------
# NETWORK
# ---------------------------------------------------------------------


def _onion_proxies() -> Dict[str, str]:
    return {
        "http": f"socks5h://{TOR_SOCKS_HOST}:{TOR_SOCKS_PORT}",
        "https": f"socks5h://{TOR_SOCKS_HOST}:{TOR_SOCKS_PORT}",
    }


def _make_session(
    *,
    use_tor: bool,
) -> requests.Session:
    session = requests.Session()
    session.trust_env = TRUST_ENV

    if use_tor:
        if not HAS_SOCKS:
            log(
                "tor_session",
                "PySocks missing; Tor proxy disabled",
            )
        else:
            session.proxies.update(_onion_proxies())

    return session


def _fetch(
    url: str,
    params: Dict[str, str],
    session: Optional[requests.Session] = None,
) -> str:
    headers = {
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,application/json",
        "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.8",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
        "Connection": "keep-alive",
    }

    last_exc: Optional[BaseException] = None
    requester = session or requests

    for attempt in range(3):
        try:
            log(
                "fetch",
                url,
                params,
                "attempt",
                attempt + 1,
            )

            response = requester.get(
                url,
                params=params,
                headers=headers,
                timeout=TIMEOUT,
                allow_redirects=True,
            )

            response.raise_for_status()
            return response.text

        except requests.RequestException as exc:
            last_exc = exc

            time.sleep(
                1.2 + attempt * 1.7
            )

    raise RuntimeError(
        f"Fetch failed after retries: {url}"
    ) from last_exc


# ---------------------------------------------------------------------
# TOR / ONION
# ---------------------------------------------------------------------


def _resolve_onion_once(
    url: str,
    session: Optional[requests.Session] = None,
) -> Optional[str]:
    if not url or ".onion" not in url.lower():
        return None

    if not HAS_SOCKS:
        log(
            "onion_resolver",
            "disabled_no_pysocks",
        )
        return None

    tor_session = session or _make_session(use_tor=True)

    try:
        headers = {
            "User-Agent": UA,
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.8",
        }

        response = tor_session.get(
            url,
            headers=headers,
            timeout=ONION_RESOLVE_TIMEOUT,
            allow_redirects=True,
        )

        response.raise_for_status()

        parser = _parse_html(response.text or "")

        title = parser.title
        body = parser.text

        if title and body:
            snippet = f"{title} — {body}"
        else:
            snippet = title or body

        snippet = _clean_text(snippet)[:800]

        return snippet or None

    except requests.RequestException as exc:
        log(
            "onion_resolve_error",
            url,
            str(exc),
        )
        return None


def enrich_onion_hit_inplace(
    hit: Dict[str, Any],
    session: Optional[requests.Session] = None,
) -> bool:
    if not ENABLE_ONION_RESOLVER or not HAS_SOCKS:
        return False

    url = _as_str(hit.get("url")).strip()

    if not url or ".onion" not in url.lower():
        return False

    current_tags = list(hit.get("tags") or [])

    if "onion_resolved" in current_tags:
        return False

    snippet = _resolve_onion_once(
        url,
        session=session,
    )

    if not snippet:
        hit["onion_resolved"] = False
        hit["status"] = "onion_unreachable"
        return False

    previous = _as_str(hit.get("snippet")).strip()

    if previous:
        hit["snippet"] = (
            previous
            + " | [onion] "
            + snippet
        )[:1000]
    else:
        hit["snippet"] = snippet[:1000]

    hit["tags"] = sorted(
        set(
            current_tags
            + ["onion_resolved"]
        )
    )

    hit["onion_resolved"] = True
    hit["status"] = "onion_resolved"

    try:
        hit["score"] = int(
            hit.get("score", 0) or 0
        ) + 1
    except Exception:
        pass

    return True


def enrich_onion_hits_inplace(
    hits: List[Dict[str, Any]],
) -> int:
    if not ENABLE_ONION_RESOLVER or not HAS_SOCKS:
        return 0

    count = 0
    session = _make_session(use_tor=True)

    for hit in hits:
        if count >= max(0, ONION_RESOLVE_MAX):
            break

        if enrich_onion_hit_inplace(
            hit,
            session=session,
        ):
            count += 1
            time.sleep(ONION_RESOLVE_SLEEP)

    log(
        "onion_resolver",
        f"enriched={count}",
    )

    return count


# ---------------------------------------------------------------------
# INDEXERS
# ---------------------------------------------------------------------


def _parse_ahmia(
    html: str,
) -> List[Tuple[str, str, str]]:
    parser = _parse_html(html)

    out: List[Tuple[str, str, str]] = []
    seen: set[str] = set()

    for link in parser.links:
        href = _as_str(link.get("href")).strip()
        label = _as_str(link.get("text")).strip()

        if not href:
            continue

        real = ""

        if "/search/redirect" in href:
            try:
                full = (
                    href
                    if href.startswith("http")
                    else "https://ahmia.fi" + href
                )

                query = parse_qs(
                    urlparse(full).query
                )

                real = _as_str(
                    query.get(
                        "redirect_url",
                        [""],
                    )[0]
                )
            except Exception:
                real = ""

        elif ".onion" in href.lower():
            real = href

        if not real:
            continue

        if ".onion" not in real.lower():
            continue

        if real in seen:
            continue

        seen.add(real)

        snippet = _snippet_from_document(
            parser.text,
            label,
        )

        out.append(
            (
                label or real,
                real,
                snippet,
            )
        )

    return out


def search_ahmia(
    q: str,
    session: requests.Session,
) -> List[Dict[str, str]]:
    html = _fetch(
        "https://ahmia.fi/search/",
        {"q": q},
        session=session,
    )

    return [
        {
            "source": "ahmia",
            "title": title,
            "url": url,
            "snippet": snippet,
        }
        for title, url, snippet in _parse_ahmia(html)
    ]


def search_duckduckgo(
    q: str,
    session: requests.Session,
) -> List[Dict[str, str]]:
    html = _fetch(
        "https://html.duckduckgo.com/html/",
        {"q": q},
        session=session,
    )

    if (
        "anomaly.js" in html
        or "anomaly-modal" in html
        or 'data-testid="anomaly-modal"' in html
    ):
        raise RuntimeError(
            "DuckDuckGo blocked automated request"
        )

    parser = _parse_html(html)
    out: List[Dict[str, str]] = []

    for link in parser.links:
        href = _as_str(link.get("href")).strip()
        label = _as_str(link.get("text")).strip()

        if not href.startswith("http"):
            continue

        out.append(
            {
                "source": "duckduckgo",
                "title": label or href,
                "url": href,
                "snippet": _snippet_from_document(
                    parser.text,
                    label,
                ),
            }
        )

    return out


def search_onionsearchengine(
    q: str,
    session: requests.Session,
) -> List[Dict[str, str]]:
    bases = [
        "https://onionsearchengine.com/search",
        "https://www.onionsearchengine.com/search",
    ]

    last_exc: Optional[Exception] = None

    for base in bases:
        try:
            html = _fetch(
                base,
                {"q": q},
                session=session,
            )

            parser = _parse_html(html)
            out: List[Dict[str, str]] = []

            for link in parser.links:
                href = _as_str(link.get("href")).strip()
                label = _as_str(link.get("text")).strip()

                if (
                    not href.startswith("http")
                    or ".onion" not in href.lower()
                ):
                    continue

                out.append(
                    {
                        "source": "onionsearchengine",
                        "title": label or href,
                        "url": href,
                        "snippet": _snippet_from_document(
                            parser.text,
                            label,
                        ),
                    }
                )

            return out

        except Exception as exc:
            last_exc = exc

    raise RuntimeError(
        "OnionSearchEngine unavailable"
    ) from last_exc


def search_onionland(
    q: str,
    session: requests.Session,
) -> List[Dict[str, str]]:
    try:
        html = _fetch(
            "https://onionlandsearchengine.com/search",
            {"q": q},
            session=session,
        )

        parser = _parse_html(html)
        out: List[Dict[str, str]] = []

        for link in parser.links:
            href = _as_str(link.get("href")).strip()
            label = _as_str(link.get("text")).strip()

            if (
                not href.startswith("http")
                or ".onion" not in href.lower()
            ):
                continue

            out.append(
                {
                    "source": "onionland",
                    "title": label or href,
                    "url": href,
                    "snippet": _snippet_from_document(
                        parser.text,
                        label,
                    ),
                }
            )

        return out

    except Exception as exc:
        raise RuntimeError(
            "OnionLand unavailable"
        ) from exc


def search_searxng(
    q: str,
    session: requests.Session,
) -> List[Dict[str, str]]:
    base = (
        os.getenv(
            "SEARX_URL",
            "",
        )
        .strip()
        .rstrip("/")
    )

    if not base:
        return []

    txt = _fetch(
        f"{base}/search",
        {
            "q": q,
            "format": "json",
            "safesearch": "0",
        },
        session=session,
    )

    try:
        data = json.loads(txt)
    except Exception as exc:
        raise RuntimeError(
            "Invalid SearXNG response"
        ) from exc

    out: List[Dict[str, str]] = []

    for item in data.get("results") or []:
        link = _as_str(item.get("url")).strip()

        if not link.startswith("http"):
            continue

        title = _as_str(
            item.get("title")
            or item.get("pretty_url")
            or link
        )

        snippet = _as_str(
            item.get("content")
            or ""
        )

        out.append(
            {
                "source": "searxng",
                "title": title,
                "url": link,
                "snippet": snippet,
            }
        )

    return out


def search_mojeek(
    q: str,
    session: requests.Session,
) -> List[Dict[str, str]]:
    try:
        html = _fetch(
            "https://www.mojeek.com/search",
            {"q": q},
            session=session,
        )

        parser = _parse_html(html)
        out: List[Dict[str, str]] = []

        for link in parser.links:
            href = _as_str(link.get("href")).strip()
            label = _as_str(link.get("text")).strip()

            if not href.startswith("http"):
                continue

            out.append(
                {
                    "source": "mojeek",
                    "title": label or href,
                    "url": href,
                    "snippet": _snippet_from_document(
                        parser.text,
                        label,
                    ),
                }
            )

        return out

    except Exception as exc:
        raise RuntimeError(
            "Mojeek unavailable"
        ) from exc


# ---------------------------------------------------------------------
# INDEXER INITIALIZATION
# ---------------------------------------------------------------------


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
            return bool(
                os.getenv(
                    "SEARX_URL",
                    "",
                ).strip()
            )

        if name == "duckduckgo":
            return os.getenv(
                "LEAKSCAN_ENABLE_DDG",
                "",
            ).lower() in {
                "1",
                "true",
                "yes",
            }

        if name in {
            "onionsearchengine",
            "onionland",
        }:
            return os.getenv(
                "LEAKSCAN_ENABLE_ONION_INDEXERS",
                "",
            ).lower() in {
                "1",
                "true",
                "yes",
            }

        return True

    wanted = os.getenv(
        "LEAKSCAN_INDEXERS",
        "",
    ).strip()

    indexers: List[IndexerSpec] = []

    if wanted:
        for name in [
            item.strip().lower()
            for item in wanted.split(",")
            if item.strip()
        ]:
            fn = name_to_fn.get(name)

            if fn and enabled(name):
                indexers.append(
                    (
                        name,
                        fn,
                    )
                )

        if indexers:
            return indexers

    indexers = [
        (
            "ahmia",
            search_ahmia,
        ),
        (
            "mojeek",
            search_mojeek,
        ),
    ]

    if enabled("searxng"):
        indexers.append(
            (
                "searxng",
                search_searxng,
            )
        )

    return indexers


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
) -> Tuple[
    int,
    List[str],
    bool,
    Dict[str, bool],
    Optional[str],
]:
    tags: List[str] = []
    score = 0

    text = f"{title} {snippet}"
    text_n = _norm(text)
    url_n = _norm(url)
    name_n = _norm(name)

    aliases_n = [
        _norm(alias)
        for alias in aliases
        if _norm(alias)
    ]

    emails_n = [
        _norm(email).replace(" ", "")
        for email in emails
        if email and "@" in email
    ]

    email_hit = False

    for email in emails_n:
        blob = (
            text_n.replace(" ", "")
            + " "
            + url_n.replace(" ", "")
        )

        if email in blob:
            email_hit = True
            score += 3
            tags.append("email")
            break

    phone_hit = False

    if _phone_variants(phone_raw):
        if (
            _contains_phone(text, phone_raw)
            or (
                match_url
                and _contains_phone(
                    url,
                    phone_raw,
                )
            )
        ):
            phone_hit = True
            score += 2
            tags.append("phone")

    name_hit = False

    if (
        name_n
        and len(name_n) >= 3
        and name_n in text_n
    ):
        name_hit = True
        score += 2
        tags.append("name")

    alias_hit = False

    for alias in aliases_n:
        if (
            alias
            and len(alias) >= 2
            and (
                alias in text_n
                or (
                    match_url
                    and alias in url_n
                )
            )
        ):
            alias_hit = True
            score += 1
            tags.append("alias")
            break

    if (
        match_url
        and (
            email_hit
            or phone_hit
            or alias_hit
            or name_hit
        )
    ):
        score += 1
        tags.append("url")

    if (
        ".onion" in url.lower()
        or ".onion" in text.lower()
    ):
        score += 2
        tags.append("onion")

    combined = (
        url
        + " "
        + text
    ).lower()

    for hint in LEAK_DOMAIN_HINTS:
        if hint in combined:
            score += 1
            tags.append("leak_host")
            break

    keep = score >= int(min_score)
    drop_reason: Optional[str] = None

    if strict:
        if not (
            (email_hit or phone_hit)
            and (name_hit or alias_hit)
        ):
            keep = False
            drop_reason = (
                "strict_missing_contact_or_identity"
            )

    if not keep and drop_reason is None:
        drop_reason = "score_below_min"

    matches = {
        "email": email_hit,
        "phone": phone_hit,
        "name": name_hit,
        "alias": alias_hit,
        "url": bool(
            match_url
            and (
                email_hit
                or phone_hit
                or alias_hit
                or name_hit
            )
        ),
    }

    return (
        score,
        sorted(set(tags)),
        keep,
        matches,
        drop_reason,
    )


# ---------------------------------------------------------------------
# STREAMING API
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
) -> Generator[
    Dict[str, Any],
    None,
    None,
]:
    started_at = time.time()

    bases = [
        _as_str(name).strip(),
        (
            f'"{_as_str(name).strip()}"'
            if _as_str(name).strip()
            else ""
        ),
        *(
            _as_str(phone_raw)
            .strip()
            .split("\n")
        ),
        *[
            alias.strip()
            for alias in aliases
            if alias and alias.strip()
        ],
        *[
            email.strip()
            for email in emails
            if email and email.strip()
        ],
    ]

    queries = _expand_queries(bases)

    clearnet = _make_session(use_tor=False)

    tor_session: Optional[requests.Session] = None

    if ENABLE_ONION_RESOLVER and HAS_SOCKS:
        tor_session = _make_session(use_tor=True)

    raw_total = 0
    kept_total = 0
    onion_enriched_total = 0

    errors: Dict[str, int] = {}
    top_sources: Dict[str, int] = {}
    seen_urls: set[str] = set()
    idx_fail: Dict[str, int] = {}

    yield {
        "type": "start",
        "queries": len(queries),
        "t0": int(started_at),
        "trust_env": TRUST_ENV,
        "tor_enabled": bool(
            ENABLE_ONION_RESOLVER
            and HAS_SOCKS
        ),
        "indexers": [
            indexer_name
            for indexer_name, _ in INDEXERS
        ],
    }

    for query_index, query in enumerate(
        queries,
        start=1,
    ):
        dropped_preview: List[
            Dict[str, Any]
        ] = []

        for indexer_name, indexer_fn in INDEXERS:
            if (
                idx_fail.get(
                    indexer_name,
                    0,
                )
                >= INDEXER_FAIL_DISABLE
            ):
                continue

            try:
                results = indexer_fn(
                    query,
                    session=clearnet,
                )

                raw_total += len(results)

                yield {
                    "type": "query",
                    "q": query,
                    "idx": indexer_name,
                    "raw": len(results),
                    "i": query_index,
                    "n": len(queries),
                }

                for result in results:
                    title = result.get(
                        "title",
                        "",
                    ) or ""

                    url = result.get(
                        "url",
                        "",
                    ) or ""

                    snippet = result.get(
                        "snippet",
                        "",
                    ) or ""

                    if not url or url in seen_urls:
                        continue

                    (
                        score,
                        tags,
                        keep,
                        matches,
                        drop_reason,
                    ) = _score_hit(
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

                    hit: Dict[str, Any] = {
                        "source": result.get(
                            "source",
                            indexer_name,
                        ),
                        "title": title[:300],
                        "url": url,
                        "snippet": snippet[:700],
                        "score": int(score),
                        "tags": tags,
                        "matches": matches,
                        "ts": int(time.time()),
                        "is_onion": ".onion" in url.lower(),
                        "onion_resolved": False,
                        "status": "matched",
                    }

                    seen_urls.add(url)

                    if keep:
                        if (
                            tor_session is not None
                            and hit["is_onion"]
                            and onion_enriched_total
                            < ONION_RESOLVE_MAX
                        ):
                            try:
                                enriched = (
                                    enrich_onion_hit_inplace(
                                        hit,
                                        session=tor_session,
                                    )
                                )

                                if enriched:
                                    onion_enriched_total += 1
                                    time.sleep(
                                        ONION_RESOLVE_SLEEP
                                    )

                            except Exception as exc:
                                hit["status"] = "onion_error"

                                log(
                                    "stream_onion_enrich_error",
                                    url,
                                    str(exc),
                                )

                        kept_total += 1

                        source = (
                            hit.get("source")
                            or "unknown"
                        )

                        top_sources[source] = (
                            top_sources.get(
                                source,
                                0,
                            )
                            + 1
                        )

                        yield {
                            "type": "hit",
                            "hit": hit,
                        }

                        if kept_total >= int(max_hits):
                            break

                    elif (
                        drop_reason
                        and len(dropped_preview) < 20
                    ):
                        dropped_preview.append(
                            {
                                **hit,
                                "drop_reason": drop_reason,
                            }
                        )

                if kept_total >= int(max_hits):
                    break

            except Exception as exc:
                idx_fail[indexer_name] = (
                    idx_fail.get(
                        indexer_name,
                        0,
                    )
                    + 1
                )

                errors[indexer_name] = (
                    errors.get(
                        indexer_name,
                        0,
                    )
                    + 1
                )

                yield {
                    "type": "error",
                    "idx": indexer_name,
                    "q": query,
                    "msg": str(exc)[:240],
                    "fails": idx_fail[indexer_name],
                }

            finally:
                time.sleep(SLEEP)

        top = sorted(
            top_sources.items(),
            key=lambda item: item[1],
            reverse=True,
        )[:3]

        yield {
            "type": "stats",
            "stats": {
                "raw": raw_total,
                "kept": kept_total,
                "errors": errors,
                "top_sources": top,
                "onion_enriched": onion_enriched_total,
                "elapsed_s": round(
                    time.time() - started_at,
                    2,
                ),
                "dropped_preview": dropped_preview,
            },
        }

        if kept_total >= int(max_hits):
            break

    yield {
        "type": "done",
        "stats": {
            "raw": raw_total,
            "kept": kept_total,
            "errors": errors,
            "onion_enriched": onion_enriched_total,
            "elapsed_s": round(
                time.time() - started_at,
                2,
            ),
        },
    }


# ---------------------------------------------------------------------
# NON STREAMING API
# ---------------------------------------------------------------------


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
    collected: List[
        Dict[str, Any]
    ] = []

    last_stats: Dict[str, Any] = {}

    for event in scan_stream(
        name=name,
        phone_raw=phone_raw,
        aliases=aliases,
        emails=emails,
        strict=strict,
        min_score=min_score,
        max_hits=max_hits,
        match_url=match_url,
    ):
        if event.get("type") == "hit":
            hit = event.get("hit")

            if isinstance(hit, dict):
                collected.append(hit)

        elif event.get("type") == "stats":
            last_stats = event.get(
                "stats",
                last_stats,
            )

    try:
        enrich_onion_hits_inplace(
            collected
        )
    except Exception as exc:
        log(
            "final_onion_enrich_error",
            str(exc),
        )

    return {
        "input": {
            "name": name,
            "aliases": aliases,
            "emails": emails,
            "phone": phone_raw,
        },
        "stats": last_stats,
        "index_results": collected[:max_hits],
        "timestamp": int(time.time()),
    }


# ---------------------------------------------------------------------
# EXPORT
# ---------------------------------------------------------------------


def save_outputs(
    res: Dict[str, Any],
    base: str,
) -> Tuple[str, str]:
    json_path = f"{base}.json"
    csv_path = f"{base}.csv"

    with open(
        json_path,
        "w",
        encoding="utf-8",
    ) as file:
        json.dump(
            res,
            file,
            indent=2,
            ensure_ascii=False,
        )

    fields = [
        "source",
        "score",
        "tags",
        "title",
        "url",
        "snippet",
        "ts",
        "status",
        "is_onion",
        "onion_resolved",
    ]

    with open(
        csv_path,
        "w",
        newline="",
        encoding="utf-8",
    ) as file:
        writer = csv.DictWriter(
            file,
            fieldnames=fields,
        )

        writer.writeheader()

        for hit in res.get(
            "index_results",
            [],
        ):
            row = {
                key: hit.get(
                    key,
                    "",
                )
                for key in fields
            }

            if isinstance(
                row.get("tags"),
                list,
            ):
                row["tags"] = "|".join(
                    row["tags"]
                )

            writer.writerow(row)

    return (
        json_path,
        csv_path,
    )
