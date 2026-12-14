#!/usr/bin/env python3
"""
Pre-publication check for Finance Dash.

Scans the files that would be published (the repository working tree, or any folder / files given
as arguments) for anything that could identify you or leak a secret:
  - an access key left in FD_API.key at the top of index.html,
  - a real config.json, backups exported from the page, SQLite caches, logs,
  - e-mail addresses, personal folder paths (C:\\Users\\name, /home/name, /Users/name),
  - private IP addresses, long random-looking tokens,
  - and, in a git repository, the author names / e-mails and time zones recorded in the commit history.

Usage:  python tools/check_publish.py [path ...]      (default: the repository root)
Exit code 0 = nothing found, 1 = something to review.
"""
import os, re, subprocess, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TARGETS = sys.argv[1:] or [ROOT]
SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", "node_modules"}
TEXT_EXT = {".html", ".htm", ".js", ".css", ".py", ".json", ".md", ".txt", ".ps1", ".sh", ".toml", ".yml", ".yaml", ".cfg", ".ini", ""}

# Allowed placeholders and well-known public addresses
ALLOWED_EMAILS = re.compile(r"noreply|example\.(com|org)|users\.noreply\.github\.com", re.I)
ALLOWED_TOKENS = {"REPLACE_WITH_A_LONG_RANDOM_KEY"}

CHECKS = [
    ("access key in FD_API.key", re.compile(r'^\s*key:\s*"([^"]+)"', re.M)),
    ("api_key value", re.compile(r'"api_key"\s*:\s*"([^"]+)"')),
    ("TradingView password", re.compile(r'"tv_password"\s*:\s*"([^"]+)"')),
    ("TradingView user name", re.compile(r'"tv_username"\s*:\s*"([^"]+)"')),
    ("e-mail address", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("personal folder path", re.compile(r"(?:[A-Za-z]:\\\\?Users\\\\?[^\\\s\"'<>]+|/home/[a-z_][a-z0-9_-]+|/Users/[A-Za-z0-9_.-]+)")),
    ("private IP address", re.compile(r"\b(?:10|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}(?:\.\d{1,3})?\b")),
    ("long random token", re.compile(r"(?<![A-Za-z0-9_+/-])[A-Za-z0-9_-]{32,}(?![A-Za-z0-9_+/-])")),
]
FORBIDDEN_FILES = [
    (re.compile(r"(^|/)config\.json$"), "real API configuration (contains the access key)"),
    (re.compile(r"finance-dash-settings-.*\.json$"), "settings backup exported from the page (portfolios, keys)"),
    (re.compile(r"\.(db|sqlite|sqlite3)$"), "price cache database"),
    (re.compile(r"\.log$"), "log file"),
    (re.compile(r"(^|/)\.env$"), "environment file"),
]

def files():
    for t in TARGETS:
        if os.path.isfile(t):
            yield t
            continue
        for d, dirs, fs in os.walk(t):
            dirs[:] = [x for x in dirs if x not in SKIP_DIRS]
            for f in fs:
                yield os.path.join(d, f)

def git_tracked(root):
    try:
        out = subprocess.run(["git", "-C", root, "ls-files"], capture_output=True, text=True, check=True).stdout
        return {os.path.normpath(os.path.join(root, x)) for x in out.splitlines()}
    except Exception:
        return None

problems = []
tracked = git_tracked(ROOT) if not sys.argv[1:] else None
for path in files():
    rel = os.path.relpath(path, ROOT).replace("\\", "/")
    if os.path.abspath(path) == os.path.abspath(__file__):
        continue  # this script contains the patterns themselves
    if tracked is not None and os.path.normpath(path) not in tracked:
        # Untracked and ignored files are not published by git; still warn if they are not ignored
        ignored = subprocess.run(["git", "-C", ROOT, "check-ignore", "-q", path]).returncode == 0
        if ignored:
            continue
    for rx, why in FORBIDDEN_FILES:
        if rx.search(rel):
            problems.append(f"{rel}: {why} — do not publish this file")
    if os.path.splitext(path)[1].lower() not in TEXT_EXT:
        continue
    try:
        text = open(path, encoding="utf-8", errors="ignore").read()
    except OSError:
        continue
    for name, rx in CHECKS:
        for m in rx.finditer(text):
            val = m.group(1) if m.groups() else m.group(0)
            if name == "e-mail address" and ALLOWED_EMAILS.search(val):
                continue
            if name == "personal folder path" and re.search(r"[\\/](name|you|username|USERNAME|user|<you>)\b", val):
                continue  # documentation placeholder
            if name == "long random token":
                # A secret mixes many letters and digits; skip readable identifiers and the page's CSP hash
                if val.startswith("sha256-") or text[max(0, m.start() - 7):m.start()] == "sha256-" or len(re.findall(r"\d", val)) < 6 or len(re.findall(r"[A-Za-z]", val)) < 6:
                    continue
            if val in ALLOWED_TOKENS:
                continue
            line = text.count("\n", 0, m.start()) + 1
            problems.append(f"{rel}:{line}: {name}: {val[:60]}")

# Commit history: names and e-mails are public once pushed
if tracked is not None:
    try:
        log = subprocess.run(["git", "-C", ROOT, "log", "--format=%an <%ae> | %cn <%ce>"], capture_output=True, text=True, check=True).stdout
        for ident in sorted(set(x for line in log.splitlines() for x in line.split(" | "))):
            if not ALLOWED_EMAILS.search(ident):
                problems.append(f"git history: commit identity {ident} — use a pseudonym and a GitHub no-reply address")
    except Exception:
        pass
    # Commit dates carry the local time zone offset (+0100, -0500…), which hints at where you live
    try:
        dates = subprocess.run(["git", "-C", ROOT, "log", "--format=%ad|%cd", "--date=format:%z"], capture_output=True, text=True, check=True).stdout
        zones = sorted(set(z for line in dates.splitlines() for z in line.split("|") if z and z != "+0000"))
        if zones:
            problems.append(f"git history: commit time zone(s) {', '.join(zones)} — commit in UTC (see README, Publishing anonymously)")
    except Exception:
        pass

if problems:
    print("Review before publishing:\n  " + "\n  ".join(problems))
    sys.exit(1)
print("Nothing identifying or secret found.")
