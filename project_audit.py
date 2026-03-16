#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Project Audit — scan complet d’un dépôt multi-langages (sans dépendances obligatoires).

Ce script :
- Parcourt l’arborescence (avec exclusions intelligentes).
- Valide : Python (ast), JSON, TOML (tomllib si dispo), CSV (Sniffer), YAML (si PyYAML dispo).
- Vérifie : Dockerfile (heuristiques), Node (package.json + lockfile), fichiers clés (README, LICENSE, .gitignore).
- Hygiène : fin de ligne manquante, CRLF, espaces traînants, gros fichiers, binaires, TODO/FIXME.
- Secrets : patterns communs (AWS/GitHub/Google/Slack/Stripe/JWT/Private keys/Twilio).
- Exporte : rapport JSON + résumé Markdown. Retourne code de sortie non-nul si erreurs.
"""

from __future__ import annotations
import os
import re
import sys
import json
import csv
import ast
import argparse
import time
import stat
from typing import List, Dict, Tuple, Optional
from concurrent.futures import ThreadPoolExecutor, as_completed

# --------- Config défaut ----------
DEFAULT_EXCLUDES = {
    ".git", ".svn", ".hg", ".idea", ".vscode", ".pytest_cache", ".mypy_cache", ".cache",
    "__pycache__", "node_modules", "dist", "build", "out", ".next", ".angular",
    "venv", ".venv", "env", ".tox", ".DS_Store"
}
TEXT_EXTS = {
    ".py", ".json", ".md", ".yml", ".yaml", ".toml", ".ini", ".cfg",
    ".env", ".txt", ".csv", ".tsv", ".gitignore", ".dockerignore",
    ".js", ".ts", ".tsx", ".jsx", ".html", ".css", ".scss", ".sass", ".sh", ".bash", ".zsh"
}
MAX_TEXT_BYTES = 2 * 1024 * 1024  # 2 MB (limite lecture/scan text)
DEFAULT_MAX_SIZE_MB = 50  # alerte “gros fichier” (WARN) au-dessus

# Secrets : patterns (best-effort)
SECRET_PATTERNS: List[Tuple[str, str]] = [
    (r"AKIA[0-9A-Z]{16}", "aws_access_key_id"),
    (r"(?i)aws(.{0,20})?(secret|access)[-_ ]?key.{0,20}?[:=]['\"]?([A-Za-z0-9/+=]{40})", "aws_secret_key"),
    (r"AIza[0-9A-Za-z\-_]{35}", "google_api_key"),
    (r"ghp_[A-Za-z0-9]{36}", "github_token"),
    (r"xox[abrs]-[0-9A-Za-z\-]{10,64}", "slack_token"),
    (r"sk_live_[0-9a-zA-Z]{24,}", "stripe_live_key"),
    (r"-----BEGIN (?:RSA|DSA|EC|OPENSSH|PGP) PRIVATE KEY-----", "private_key_block"),
    (r"\beyJ[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b", "jwt_token"),
    (r"\b[0-9a-f]{32}\b", "hex32_maybe_secret"),  # Twilio-like / generic
]

# Fichiers attendus (soft)
REPO_EXPECTED = ["README.md", "LICENSE", ".gitignore"]

# --------- Utilitaires ----------


def is_probably_binary(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            chunk = f.read(1024)
        return b"\x00" in chunk
    except Exception:
        return False


def read_text(path: str, limit: int = MAX_TEXT_BYTES) -> str:
    size = os.path.getsize(path)
    if size > limit:
        with open(path, "rb") as f:
            return f.read(limit).decode("utf-8", errors="ignore")
    with open(path, "rb") as f:
        return f.read().decode("utf-8", errors="ignore")


def ext(path: str) -> str:
    return os.path.splitext(path)[1].lower()


def rel(root: str, path: str) -> str:
    try:
        return os.path.relpath(path, root)
    except Exception:
        return path


def severity_order(s: str) -> int:
    return {"ERROR": 3, "WARN": 2, "INFO": 1}.get(s, 0)


def add_issue(issues: List[Dict], severity: str, path: str, code: str, msg: str, meta: Optional[Dict] = None):
    issues.append({
        "severity": severity,
        "path": path,
        "code": code,
        "message": msg,
        "meta": meta or {}
    })

# --------- Vérif contenus ----------


def check_python(path: str, issues: List[Dict], root: str):
    try:
        src = read_text(path)
        ast.parse(src, filename=path)
    except SyntaxError as e:
        add_issue(issues, "ERROR", rel(root, path),
                  "py_syntax_error", f"Ligne {e.lineno}: {e.msg}")
    except Exception as e:
        add_issue(issues, "WARN", rel(root, path),
                  "py_parse_problem", f"Lecture/parse: {e}")


def check_json(path: str, issues: List[Dict], root: str):
    try:
        txt = read_text(path)
        json.loads(txt)
    except Exception as e:
        add_issue(issues, "ERROR", rel(root, path),
                  "json_invalid", f"JSON invalide: {e}")


def check_toml(path: str, issues: List[Dict], root: str):
    try:
        if sys.version_info >= (3, 11):
            import tomllib  # stdlib 3.11+
            with open(path, "rb") as f:
                tomllib.load(f)
        else:
            try:
                import tomli
                with open(path, "rb") as f:
                    tomli.load(f)
            except Exception:
                add_issue(issues, "WARN", rel(root, path), "toml_skipped",
                          "tomllib/tomli indisponible : validation TOML sautée")
                return
    except Exception as e:
        add_issue(issues, "ERROR", rel(root, path),
                  "toml_invalid", f"TOML invalide: {e}")


def check_yaml(path: str, issues: List[Dict], root: str):
    try:
        import yaml  # type: ignore
    except Exception:
        add_issue(issues, "INFO", rel(root, path), "yaml_skipped",
                  "PyYAML indisponible : validation YAML sautée")
        return
    try:
        txt = read_text(path)
        yaml.safe_load(txt)
    except Exception as e:
        add_issue(issues, "ERROR", rel(root, path),
                  "yaml_invalid", f"YAML invalide: {e}")


def check_csv_file(path: str, issues: List[Dict], root: str):
    try:
        txt = read_text(path, limit=256*1024)
        sample = txt[:4096]
        try:
            dialect = csv.Sniffer().sniff(sample)
        except Exception:
            dialect = None
        rdr = csv.reader(sample.splitlines(), dialect=dialect) if dialect else csv.reader(
            sample.splitlines())
        # Essayons d'itérer quelques lignes
        rows = 0
        for _ in rdr:
            rows += 1
            if rows > 50:
                break
    except Exception as e:
        add_issue(issues, "ERROR", rel(root, path),
                  "csv_invalid", f"CSV douteux: {e}")


def check_text_hygiene(path: str, issues: List[Dict], root: str):
    try:
        txt = read_text(path)
    except Exception as e:
        add_issue(issues, "WARN", rel(root, path),
                  "text_read_issue", f"Impossible de lire: {e}")
        return
    # Fin de ligne
    if not txt.endswith("\n"):
        add_issue(issues, "INFO", rel(root, path),
                  "no_trailing_newline", "Fin de fichier sans newline")
    # CRLF
    if "\r\n" in txt:
        add_issue(issues, "WARN", rel(root, path), "crlf_detected",
                  "Fin de ligne Windows (CRLF) détectée")
    # Espaces traînants
    trailing = sum(1 for line in txt.splitlines()
                   if len(line) and line.rstrip() != line)
    if trailing > 0:
        add_issue(issues, "INFO", rel(root, path), "trailing_spaces",
                  f"Lignes avec espaces traînants: {trailing}")
    # TODO/FIXME
    todo = len(re.findall(r"\bTODO\b", txt))
    fixme = len(re.findall(r"\bFIXME\b", txt))
    if todo or fixme:
        add_issue(issues, "INFO", rel(root, path),
                  "todo_fixme", f"TODO={todo}, FIXME={fixme}")
    # Secrets
    for patt, label in SECRET_PATTERNS:
        if re.search(patt, txt):
            add_issue(issues, "ERROR", rel(root, path), "secret_match",
                      f"Pattern secret détecté: {label}", {"pattern": label})


def check_dockerfile(path: str, issues: List[Dict], root: str):
    try:
        txt = read_text(path)
        if "FROM " not in txt and not txt.strip().lower().startswith("from"):
            add_issue(issues, "ERROR", rel(root, path),
                      "docker_no_from", "Dockerfile sans FROM")
        if "HEALTHCHECK" not in txt.upper():
            add_issue(issues, "WARN", rel(
                root, path), "docker_no_healthcheck", "Absence de HEALTHCHECK (conseillé)")
        if "USER " not in txt and "USER\n" not in txt:
            add_issue(issues, "WARN", rel(root, path), "docker_no_user",
                      "Absence de USER non-root (recommandé)")
        if "apt-get" in txt and "rm -rf /var/lib/apt/lists" not in txt:
            add_issue(issues, "INFO", rel(root, path), "docker_apt_cache",
                      "Pense à nettoyer le cache apt (rm -rf /var/lib/apt/lists/*)")
    except Exception as e:
        add_issue(issues, "WARN", rel(root, path),
                  "docker_read_issue", f"Lecture Dockerfile: {e}")


def check_node_coherence(root: str, issues: List[Dict]):
    pkg = os.path.join(root, "package.json")
    if os.path.isfile(pkg):
        try:
            data = json.loads(read_text(pkg))
            missing = [k for k in (
                "name", "version", "scripts") if k not in data]
            if missing:
                add_issue(issues, "WARN", "package.json", "node_pkg_missing_fields",
                          f"Champs manquants: {', '.join(missing)}")
        except Exception as e:
            add_issue(issues, "ERROR", "package.json",
                      "node_pkg_invalid", f"JSON invalide: {e}")
        locks = ["package-lock.json", "yarn.lock", "pnpm-lock.yaml"]
        if not any(os.path.isfile(os.path.join(root, l)) for l in locks):
            add_issue(issues, "INFO", "package.json", "node_lock_missing",
                      "Aucun lockfile détecté (package-lock/yarn.lock/pnpm-lock)")


def check_repo_basics(root: str, issues: List[Dict]):
    for f in REPO_EXPECTED:
        if not os.path.isfile(os.path.join(root, f)):
            add_issue(issues, "INFO", f, "repo_expected_missing",
                      f"Fichier recommandé manquant: {f}")


def check_private_key_permissions(path: str, issues: List[Dict], root: str):
    # Permissions strictes recommandées sur clés privées (posix)
    try:
        mode = stat.S_IMODE(os.stat(path).st_mode)
        if mode & (stat.S_IRWXG | stat.S_IRWXO):
            add_issue(issues, "WARN", rel(root, path), "key_perms_open",
                      f"Permissions trop larges ({oct(mode)}), privilégier 0o600")
    except Exception:
        pass

# --------- Scan de fichier (worker) ----------


def scan_file(root: str, path: str, max_size_mb: int) -> List[Dict]:
    issues: List[Dict] = []
    relp = rel(root, path)
    try:
        size = os.path.getsize(path)
    except Exception:
        return issues

    # Gros fichiers
    if size > max_size_mb * 1024 * 1024:
        add_issue(issues, "WARN", relp, "file_too_large",
                  f"Fichier volumineux ({size/1024/1024:.1f} MB)")

    # Binaire ?
    if is_probably_binary(path):
        # On ne scanne pas les binaires, on signale juste si très gros
        return issues

    extension = ext(path)
    # Hygiène texte générique
    if extension in TEXT_EXTS or size <= MAX_TEXT_BYTES:
        check_text_hygiene(path, issues, root)

    # Validations spécifiques
    if extension == ".py":
        check_python(path, issues, root)
    elif extension == ".json":
        check_json(path, issues, root)
    elif extension in (".toml",):
        check_toml(path, issues, root)
    elif extension in (".yml", ".yaml"):
        check_yaml(path, issues, root)
    elif extension in (".csv", ".tsv"):
        check_csv_file(path, issues, root)

    # Dockerfile (nom exact sans extension)
    base = os.path.basename(path)
    if base == "Dockerfile" or base.startswith("Dockerfile."):
        check_dockerfile(path, issues, root)

    # Clés privées : permissions
    try:
        txt_head = read_text(path, limit=8192)
        if "PRIVATE KEY-----" in txt_head:
            check_private_key_permissions(path, issues, root)
    except Exception:
        pass

    return issues

# --------- Rapport ----------


def to_markdown(report: Dict) -> str:
    lines = []
    lines.append(f"# Project Audit — Résumé\n")
    lines.append(f"- Racine : `{report['root']}`")
    lines.append(f"- Fichiers scannés : **{report['files_scanned']}**")
    lines.append(f"- Durée : {report['duration_sec']:.2f}s")
    lines.append(f"- Règles : v1\n")

    counts = report["counts"]
    lines.append(f"## Statut global")
    lines.append(
        f"- **ERROR** : {counts['ERROR']}  \n- **WARN** : {counts['WARN']}  \n- **INFO** : {counts['INFO']}\n")

    def section(title: str, sev: str, limit: int = 50):
        items = [i for i in report["issues"] if i["severity"] == sev]
        if not items:
            return
        lines.append(f"## {title} ({len(items)})")
        for i, it in enumerate(items[:limit], 1):
            meta = f" — {json.dumps(it['meta'], ensure_ascii=False)}" if it.get(
                "meta") else ""
            lines.append(
                f"- `{it['path']}` — **{it['code']}** — {it['message']}{meta}")
        if len(items) > limit:
            lines.append(f"\n… ({len(items)-limit} autres)\n")

    section("Erreurs", "ERROR")
    section("Avertissements", "WARN")
    section("Infos", "INFO")
    return "\n".join(lines)

# --------- Walk ----------


def iter_files(root: str, excludes: List[str]) -> List[str]:
    out: List[str] = []
    ex_set = set(excludes) | DEFAULT_EXCLUDES
    for dirpath, dirnames, filenames in os.walk(root):
        # filtre dossiers
        dirnames[:] = [
            d for d in dirnames if d not in ex_set and not d.startswith(".cache")]
        for fn in filenames:
            p = os.path.join(dirpath, fn)
            out.append(p)
    return out

# --------- Main ----------


def main():
    ap = argparse.ArgumentParser(
        description="Audit de projet : syntaxe, hygiène, secrets, Docker/Node, etc.")
    ap.add_argument("--root", default=".", help="Racine du projet (défaut: .)")
    ap.add_argument("--exclude", default="",
                    help="Dossiers à exclure (comma-sep)")
    ap.add_argument("--max-size-mb", type=int, default=DEFAULT_MAX_SIZE_MB,
                    help="Seuil taille fichier (MB) pour WARN")
    ap.add_argument("--out-json", default="project_audit.json",
                    help="Chemin du rapport JSON")
    ap.add_argument("--out-md", default="project_audit.md",
                    help="Chemin du résumé Markdown")
    ap.add_argument("--threads", type=int, default=0,
                    help="Threads (0 = auto)")
    ap.add_argument("--fail-on", default="error", choices=["none", "warn", "error", "any"],
                    help="Seuil d’échec (code sortie non-nul)")
    args = ap.parse_args()

    root = os.path.abspath(args.root)
    excludes = [x.strip() for x in args.exclude.split(",") if x.strip()]

    t0 = time.time()
    files = iter_files(root, excludes)
    issues: List[Dict] = []

    workers = args.threads if args.threads > 0 else min(
        32, (os.cpu_count() or 4) * 2)

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(scan_file, root, p, args.max_size_mb)                : p for p in files}
        for fut in as_completed(futs):
            try:
                issues.extend(fut.result())
            except Exception as e:
                add_issue(issues, "WARN", rel(
                    root, futs[fut]), "scan_exception", f"{e}")

    # Vérifs racine
    check_repo_basics(root, issues)
    check_node_coherence(root, issues)

    # Tri et comptage
    issues.sort(
        key=lambda x: (-severity_order(x["severity"]), x["path"], x["code"]))
    counts = {"ERROR": 0, "WARN": 0, "INFO": 0}
    for it in issues:
        counts[it["severity"]] += 1

    report = {
        "root": root,
        "files_scanned": len(files),
        "duration_sec": time.time() - t0,
        "counts": counts,
        "issues": issues,
        "rules_version": "1",
        "timestamp": int(time.time()),
    }

    # Sorties
    with open(args.out_json, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    with open(args.out_md, "w", encoding="utf-8") as f:
        f.write(to_markdown(report))

    # Résumé console
    print(
        f"[OK] Audit terminé en {report['duration_sec']:.2f}s — fichiers: {report['files_scanned']}")
    print(
        f"     Errors={counts['ERROR']}  Warns={counts['WARN']}  Infos={counts['INFO']}")
    print(f"     JSON  : {args.out_json}")
    print(f"     MD    : {args.out_md}")

    # Code de sortie selon seuil
    rc = 0
    if args.fail_on == "any" and (counts["ERROR"] or counts["WARN"] or counts["INFO"]):
        rc = 2
    elif args.fail_on == "error" and counts["ERROR"]:
        rc = 2
    elif args.fail_on == "warn" and (counts["ERROR"] or counts["WARN"]):
        rc = 2
    elif args.fail_on == "none":
        rc = 0
    sys.exit(rc)


if __name__ == "__main__":
    main()
