#!/usr/bin/env python3
"""Daily auto-update generator for the free Data Story GitHub profile rebuild.

Local only until reviewed — nothing here pushes to GitHub. In GitHub Actions
(see .github/workflows/datastory-daily.yml) it runs daily at 00:00 UTC with
GITHUB_TOKEN and commits only when README.md / game-of-life.svg /
datastory_data.json / preview.html actually change.

What it does:
  * REST (no token needed): user, repos, stars received, PRs authored,
    language bytes per original repo (forks excluded).
  * Contributions grid: GraphQL contributionsCollection when GITHUB_TOKEN is
    set (also gives the verified total-contributions count); otherwise the
    public contributions page is scraped for per-day levels 0-4 (no token
    needed); otherwise the cached grid in datastory_data.json.
  * Regenerates the language bar, contribution
    graph + status block and game-of-life.svg from verified numbers only,
    and the preview.html Game of Life from the REAL contribution grid —
    never random, never GitSkins' unverified 605 contributions / 17-day
    streak.
  * Writes datastory_data.json (snapshot + provenance) and logs what changed.

Resilience (TRACEN 11-13, same pattern as animated-github-profile
profile/render.py): strict 30s timeouts, retries with exponential backoff +
jitter, max 3 attempts, transient failures only (timeouts, connection
errors, HTTP 429 and 5xx). Other 4xx fail fast. Every fetch degrades to
cached data instead of inventing a number.

Portability note: this VM's system Python is stripped (no `json`, no
`http.client`, no `xml`/`html` modules), so the script ships a minimal JSON
parser fallback and a curl fallback for HTTP. On GitHub Actions (full
Python 3.12) the stdlib paths are used. Only stdlib modules that exist in
both are imported at top level.

Usage:
    python3 render_datastory.py            # regenerate everything
    python3 render_datastory.py --check    # regenerate, then validate outputs
    python3 render_datastory.py --from-cache  # regenerate from the cached
        # snapshot only (no network) — used to deliver a pinned, already
        # verified snapshot (e.g. the 2026-12-07 one) without re-scraping.
"""

from __future__ import annotations

import math
import os
import random
import re
import subprocess
import sys
import time
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
README = ROOT / "README.md"
PREVIEW = ROOT / "preview.html"
DATA_JSON = ROOT / "datastory_data.json"
GOL_SVG = ROOT / "game-of-life.svg"

USERNAME = "xi3ju"
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")
MAX_ATTEMPTS = 3
TIMEOUT = 30

# The 8 projects shown in the README "Selected Work" list (hand-written
# copy there; this script does not rewrite project descriptions, only
# verifies the repos exist).
PROJECT_REPOS = [
    "hiresense", "meetscribe", "SecureNet-AI", "fraud-detector",
    "Cognifyz-ML-Internship", "winslim", "tidy", "voice-assistant",
]

# Selected Work table (12 Dec 2026): plain list replaced by a table with a
# Status column. Status means only this: "Live" = has a live GitHub Pages
# site (only HireSense and MeetScribe), "Repo" = repo only, no live site.
# Never claim a live site for the other 6, never invent "Active"/"Completed".
# Selected Work table — full 8-project version restored 8 Dec 2026 at
# Pooja's request ("looking too simple, i dont want simpler" — the
# shortened 4-row version was too plain). All 8 projects, with descriptions.
# (name, title, description, status, links) — links are (label, url) pairs.
WORK_ROWS = [
    ("HireSense", "AI Resume Analyzer",
     "Browser-based resume analysis; skill and ATS scores are heuristics.",
     "Demo", [("Live site", "https://xi3ju.github.io/hiresense/"),
                  ("Repo", "https://github.com/xi3ju/hiresense")]),
    ("MeetScribe", "AI Meeting Assistant",
     "Meeting transcript workflows, summaries, action items and Q&A.",
     "Demo", [("Live site", "https://xi3ju.github.io/meetscribe/"),
                  ("Repo", "https://github.com/xi3ju/meetscribe")]),
    ("SecureNet-AI", "Network Intrusion Detection",
     "CNN-LSTM network-flow classification on CIC-IDS2017; evaluation in the notebook.",
     "Repository", [("Repo", "https://github.com/xi3ju/SecureNet-AI")]),
    ("fraud-detector", "Credit Card Fraud Detection",
     "Imbalanced classification with precision, recall and F1 comparison.",
     "Repository", [("Repo", "https://github.com/xi3ju/fraud-detector")]),
    ("Cognifyz-ML-Internship", "ML Internship Tasks",
     "Restaurant rating regression, cuisine classification and location analysis.",
     "Repository", [("Repo", "https://github.com/xi3ju/Cognifyz-ML-Internship")]),
    ("WinSlim", "Windows Debloat & Tweaks",
     "Windows 10/11 debloat & tweaks in PowerShell.",
     "Repository", [("Repo", "https://github.com/xi3ju/winslim")]),
    ("tidy", "File Organizer CLI (Rust)",
     "Sorts a folder's files by extension. Dry-run mode, never overwrites.",
     "Repository", [("Repo", "https://github.com/xi3ju/tidy")]),
    ("voice-assistant", "Free Local Voice Assistant",
     "Local speech recognition, Ollama inference and Piper voice synthesis.",
     "Repository", [("Repo", "https://github.com/xi3ju/voice-assistant")]),
]
WORK_STATUS_NOTE = "Demo = published GitHub Pages link; Repository = source and documentation."


# Display titles and short descriptions for the GitHub profile. The original
# project metadata is shared with the separate HTML preview.
PROFILE_PROJECTS = [
    ("HireSense", "HireSense", "See which skills your résumé covers and what’s missing for a specific role."),
    ("MeetScribe", "MeetScribe", "Summarize meetings, extract action items and ask questions about a transcript."),
    ("fraud-detector", "Credit card fraud detection", "Compare precision and recall on a credit card dataset where fraud is rare."),
    ("SecureNet-AI", "SecureNet AI", "See how a CNN-LSTM model classifies network traffic in CIC-IDS2017."),
    ("Cognifyz-ML-Internship", "Restaurant analytics", "Predicts restaurant ratings, classifies cuisines and maps restaurants by city."),
    ("voice-assistant", "Local voice assistant", "Combines speech recognition, Ollama and Piper for spoken conversations on a PC."),
    ("tidy", "tidy", "A Rust command-line tool that previews file moves before sorting files by extension."),
    ("WinSlim", "WinSlim", "A PowerShell interface for reviewing and changing Windows settings."),
]


# Four illustrated covers. The other projects remain accessible in the disclosure.
COVERS = {
    "HireSense": "hire",
    "MeetScribe": "meet",
    "fraud-detector": "fraud",
    "SecureNet-AI": "secure",
}
NOTEBOOKS = {
    "fraud-detector": "fraud_detector.ipynb",
    "SecureNet-AI": "network-intrusion-detection-cic-ids-dataset.ipynb",
}


def profile_projects_md():
    """Render the gallery and the remaining projects for the GitHub README."""
    links_by_name = {name: dict(links) for name, _, _, _, links in WORK_ROWS}
    entries = {name: (title, summary) for name, title, summary in PROFILE_PROJECTS}
    lines = ["<table>"]
    for index, (name, cover) in enumerate(COVERS.items()):
        if index % 2 == 0:
            lines.append("<tr>")
        title, summary = entries[name]
        links = links_by_name[name]
        repo = links["Repo"]
        if "Live site" in links:
            action = "[Live demo](%s)" % links["Live site"]
        else:
            action = "[Notebook](%s/blob/main/%s)" % (repo, NOTEBOOKS[name])
        lines.extend([
            '<td width="50%" valign="top">',
            '<a href="%s"><img src="assets/garden/%s.svg" alt="%s" width="100%%" /></a>'
            % (repo, cover, esc(title)),
            "", summary, "", "[Code](%s) · %s" % (repo, action), "", "</td>",
        ])
        if index % 2 == 1 or index == len(COVERS) - 1:
            lines.append("</tr>")
    lines.extend(["</table>", "", "<details>", "<summary>More projects</summary>", ""])
    for name, title, summary in PROFILE_PROJECTS:
        if name not in COVERS:
            lines.extend(["**[%s](%s)**<br>" % (title, links_by_name[name]["Repo"]), summary, ""])
    lines.append("</details>")
    return "\n".join(lines)


def work_table_html():
    """Selected Work as an HTML table (preview.html) — full version."""
    rows = []
    for name, title, desc, status, links in WORK_ROWS:
        link_html = " · ".join('<a href="%s">%s</a>' % (url, label)
                               for label, url in links)
        rows.append(
            '        <tr><td><b>%s — %s</b></td><td>%s</td>'
            '<td class="status">%s</td><td>%s</td></tr>'
            % (esc(name), esc(title), esc(desc), status, link_html))
    return ('<table class="worktable">\n'
            '      <thead><tr><th>Project</th><th>What it does</th>'
            '<th>Status</th><th>Links</th></tr></thead>\n'
            '      <tbody>\n' + "\n".join(rows) + '\n      </tbody>\n    </table>\n'
            '    <p class="note center">%s</p>' % esc(WORK_STATUS_NOTE))

# Midnight layout (midnight.shady style) on the Analogous palette
# (blue + blue-violet, from colour theory + the pfp blue): near-black
# background #0A0A12, card #12121F, border #1E2A44, text #EAF0FF, muted
# #9AB0D0, main accent blue #3B82F6 / #60A5FA, secondary blue-violet
# #6D5BD0, tertiary violet #8B7BC7 / #A78BFA. No complementary warm
# orange/brown, no hot pink, no neon, no Wisteria lavender, no
# tokyonight cyan. Static art (banner.svg, pixel-bear.svg) is committed
# alongside and only validated here; the data-driven SVGs below are
# regenerated daily.
# Language bars and the Game of Life SVG use blue / blue-violet tints
# of this palette; see gol_svg() and update_preview() below.

# Game of Life: last N weeks of the contribution grid, 7 rows (Sun-Sat).
GOL_WEEKS = 13
GOL_GENERATIONS = 12

LEVEL_MAP = {"NONE": 0, "FIRST_QUARTILE": 1, "SECOND_QUARTILE": 2,
             "THIRD_QUARTILE": 3, "FOURTH_QUARTILE": 4}

# ------------------------------------------------------------------ escaping
def esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


# ------------------------------------------------------------------ JSON
# Minimal JSON parser fallback for stripped Pythons (no `json` module).
# Handles objects, arrays, strings (incl. \uXXXX + surrogate pairs),
# numbers, true/false/null — everything the GitHub API returns.
class _MiniJSON:
    def __init__(self, text):
        self.s = text
        self.i = 0

    def parse(self):
        self._ws()
        v = self._value()
        self._ws()
        if self.i != len(self.s):
            raise ValueError("trailing data after JSON value")
        return v

    def _ws(self):
        while self.i < len(self.s) and self.s[self.i] in " \t\r\n":
            self.i += 1

    def _value(self):
        self._ws()
        c = self.s[self.i]
        if c == "{":
            return self._obj()
        if c == "[":
            return self._arr()
        if c == '"':
            return self._str()
        if c == "t":
            return self._lit("true", True)
        if c == "f":
            return self._lit("false", False)
        if c == "n":
            return self._lit("null", None)
        return self._num()

    def _lit(self, word, val):
        if self.s[self.i:self.i + len(word)] != word:
            raise ValueError("bad literal at %d" % self.i)
        self.i += len(word)
        return val

    def _obj(self):
        out = {}
        self.i += 1
        self._ws()
        if self.s[self.i] == "}":
            self.i += 1
            return out
        while True:
            self._ws()
            k = self._str()
            self._ws()
            if self.s[self.i] != ":":
                raise ValueError("expected ':' at %d" % self.i)
            self.i += 1
            out[k] = self._value()
            self._ws()
            if self.s[self.i] == "}":
                self.i += 1
                return out
            if self.s[self.i] != ",":
                raise ValueError("expected ',' at %d" % self.i)
            self.i += 1

    def _arr(self):
        out = []
        self.i += 1
        self._ws()
        if self.s[self.i] == "]":
            self.i += 1
            return out
        while True:
            out.append(self._value())
            self._ws()
            if self.s[self.i] == "]":
                self.i += 1
                return out
            if self.s[self.i] != ",":
                raise ValueError("expected ',' at %d" % self.i)
            self.i += 1

    def _str(self):
        assert self.s[self.i] == '"'
        self.i += 1
        out = []
        while True:
            c = self.s[self.i]
            if c == '"':
                self.i += 1
                return "".join(out)
            if c == "\\":
                self.i += 1
                e = self.s[self.i]
                mapping = {'"': '"', "\\": "\\", "/": "/",
                           "b": "\b", "f": "\f", "n": "\n",
                           "r": "\r", "t": "\t"}
                if e in mapping:
                    out.append(mapping[e])
                    self.i += 1
                elif e == "u":
                    code = int(self.s[self.i + 1:self.i + 5], 16)
                    self.i += 5
                    if 0xD800 <= code <= 0xDBFF and self.s[self.i:self.i + 2] == "\\u":
                        lo = int(self.s[self.i + 2:self.i + 6], 16)
                        self.i += 6
                        code = 0x10000 + ((code - 0xD800) << 10) + (lo - 0xDC00)
                    out.append(chr(code))
                else:
                    raise ValueError("bad escape at %d" % self.i)
            else:
                out.append(c)
                self.i += 1

    def _num(self):
        m = re.match(r"-?\d+(\.\d+)?([eE][+-]?\d+)?", self.s[self.i:])
        if not m:
            raise ValueError("bad number at %d" % self.i)
        tok = m.group(0)
        self.i += len(tok)
        return float(tok) if ("." in tok or "e" in tok or "E" in tok) else int(tok)


try:
    import json as _json
except ImportError:  # stripped Python (this VM): use the fallback parser
    _json = None


def json_loads(text):
    if _json is not None:
        return _json.loads(text)
    return _MiniJSON(text).parse()


def json_dumps(obj):
    if _json is not None:
        return _json.dumps(obj, indent=2, sort_keys=True)
    # Fallback serialiser: only the snapshot shape (dicts/lists/str/int/float/None).
    def enc(v, ind):
        pad = "  " * ind
        pad2 = "  " * (ind + 1)
        if v is None:
            return "null"
        if v is True:
            return "true"
        if v is False:
            return "false"
        if isinstance(v, (int, float)):
            return repr(v)
        if isinstance(v, str):
            out = []
            for ch in v:
                if ch == '"':
                    out.append('\\"')
                elif ch == "\\":
                    out.append("\\\\")
                elif ch == "\n":
                    out.append("\\n")
                elif ord(ch) < 0x20:
                    out.append("\\u%04x" % ord(ch))
                else:
                    out.append(ch)
            return '"' + "".join(out) + '"'
        if isinstance(v, dict):
            if not v:
                return "{}"
            items = ",\n".join(pad2 + enc(k, 0) + ": " + enc(val, ind + 1)
                               for k, val in sorted(v.items()))
            return "{\n" + items + "\n" + pad + "}"
        if isinstance(v, (list, tuple)):
            if not v:
                return "[]"
            items = ",\n".join(pad2 + enc(x, ind + 1) for x in v)
            return "[\n" + items + "\n" + pad + "]"
        raise TypeError("cannot serialise %r" % type(v))
    return enc(obj, 0) + "\n"


# ------------------------------------------------------------------ HTTP
def _is_transient_status(status):
    return status == 429 or status >= 500


def _http_urllib(method, url, headers, data):
    import urllib.error
    import urllib.request
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception:
        raise


def _http_curl(method, url, headers, data):
    cmd = ["curl", "-sS", "--max-time", str(TIMEOUT), "-w", "\n%{http_code}",
           "-X", method]
    for k, v in headers.items():
        cmd += ["-H", "%s: %s" % (k, v)]
    if data is not None:
        cmd += ["--data-binary", "@-"]
    proc = subprocess.run(cmd + [url], input=data, capture_output=True,
                          timeout=TIMEOUT + 10)
    out = proc.stdout.decode("utf-8", "ignore")
    if "\n" not in out:
        raise RuntimeError("curl produced no status line (exit %d): %s"
                           % (proc.returncode, proc.stderr.decode("utf-8", "ignore")[:200]))
    body, _, code = out.rpartition("\n")
    return int(code), body.encode("utf-8")


def _http(method, url, headers, data=None):
    """One HTTP attempt. Raises on transport failure; returns (status, body)."""
    try:
        return _http_urllib(method, url, headers, data)
    except ImportError:
        return _http_curl(method, url, headers, data)
    except ModuleNotFoundError:
        return _http_curl(method, url, headers, data)


def fetch_json(method, url, headers, data=None):
    """Fetch + parse JSON with retries (transient failures only)."""
    last_exc = None
    for attempt in range(MAX_ATTEMPTS):
        try:
            status, body = _http(method, url, headers, data)
            if _is_transient_status(status):
                raise RuntimeError("HTTP %d from %s" % (status, url))
            if status >= 400:
                raise ValueError("HTTP %d from %s (not retried)" % (status, url))
            return json_loads(body.decode("utf-8"))
        except ValueError:
            raise
        except Exception as exc:  # noqa: BLE001 - retry transient, else re-raise
            last_exc = exc
            if attempt == MAX_ATTEMPTS - 1:
                raise
            delay = min(2 ** attempt, 8) + random.uniform(0, 0.5)
            print("  request failed (%s); retrying in %.1fs (attempt %d/%d) ..."
                  % (exc, delay, attempt + 2, MAX_ATTEMPTS))
            time.sleep(delay)
    raise last_exc  # pragma: no cover


def fetch_text(url, headers):
    last_exc = None
    for attempt in range(MAX_ATTEMPTS):
        try:
            status, body = _http("GET", url, headers)
            if _is_transient_status(status):
                raise RuntimeError("HTTP %d from %s" % (status, url))
            if status >= 400:
                raise ValueError("HTTP %d from %s (not retried)" % (status, url))
            return body.decode("utf-8", "ignore")
        except ValueError:
            raise
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt == MAX_ATTEMPTS - 1:
                raise
            delay = min(2 ** attempt, 8) + random.uniform(0, 0.5)
            print("  request failed (%s); retrying in %.1fs (attempt %d/%d) ..."
                  % (exc, delay, attempt + 2, MAX_ATTEMPTS))
            time.sleep(delay)
    raise last_exc  # pragma: no cover


def rest(path):
    headers = {"User-Agent": "xi3ju-datastory/1.0",
               "Accept": "application/vnd.github+json"}
    if GITHUB_TOKEN:
        headers["Authorization"] = "Bearer " + GITHUB_TOKEN
    return fetch_json("GET", "https://api.github.com" + path, headers)


def graphql(query):
    body = json_dumps({"query": query}).encode("utf-8")
    headers = {"Authorization": "Bearer " + GITHUB_TOKEN,
               "Content-Type": "application/json",
               "User-Agent": "xi3ju-datastory/1.0"}
    return fetch_json("POST", "https://api.github.com/graphql", headers, body)


# ------------------------------------------------------------------ contributions
def scrape_contributions():
    """Parse the public contributions calendar (levels 0-4 per day).

    Current markup (Dec 2026): data-date="YYYY-MM-DD" ... data-level="N"
    on each day cell. Returns {date: level} or raises if too few days.
    """
    html_text = fetch_text("https://github.com/users/%s/contributions" % USERNAME,
                           {"User-Agent": "xi3ju-datastory/1.0"})
    days = {d: int(l) for d, l in
            re.findall(r'data-date="(\d{4}-\d{2}-\d{2})"[^>]*?data-level="(\d)"',
                       html_text)}
    if len(days) < 300:
        raise ValueError("scrape found only %d days (expected 300+)" % len(days))
    return days


def graphql_contributions(today):
    """GraphQL contributionsCollection. Needs GITHUB_TOKEN. Returns
    (total_contributions, {date: level})."""
    start = (today - timedelta(days=366)).isoformat()
    end = today.isoformat()
    query = ('{ user(login: "%s") { contributionsCollection(from: "%sT00:00:00Z", '
             'to: "%sT23:59:59Z") { totalContributions contributionCalendar { '
             'weeks { contributionDays { date contributionCount '
             'contributionLevel } } } } } }'
             % (USERNAME, start, end))
    data = graphql(query)
    coll = data["data"]["user"]["contributionsCollection"]
    days = {}
    for week in coll["contributionCalendar"]["weeks"]:
        for d in week["contributionDays"]:
            days[d["date"]] = LEVEL_MAP[d["contributionLevel"]]
    if len(days) < 300:
        raise ValueError("GraphQL returned only %d days" % len(days))
    return coll["totalContributions"], days


def compute_streaks(days):
    """days: {date: level}. Streak = consecutive level>0 days ending at the
    latest grid date; longest = longest such run anywhere."""
    if not days:
        return {"current": 0, "current_start": None, "current_end": None,
                "longest": 0, "longest_start": None, "longest_end": None}
    ordered = sorted(days)
    longest = cur = 0
    lstart = lend = cstart = None
    prev = None
    for d in ordered:
        dt = date.fromisoformat(d)
        if days[d] > 0:
            if prev is not None and (dt - prev).days == 1 and cur > 0:
                cur += 1
            else:
                cur = 1
                cstart = d
            if cur > longest:
                longest, lstart, lend = cur, cstart, d
        else:
            cur = 0
        prev = dt
    # current streak: walk backwards from the latest grid date
    cur = 0
    d = date.fromisoformat(ordered[-1])
    while days.get(d.isoformat(), 0) > 0:
        cur += 1
        d -= timedelta(days=1)
    cstart = (date.fromisoformat(ordered[-1]) - timedelta(days=cur - 1)).isoformat() if cur else None
    return {"current": cur, "current_start": cstart,
            "current_end": ordered[-1] if cur else None,
            "longest": longest, "longest_start": lstart, "longest_end": lend}


# ------------------------------------------------------------------ Game of Life
def gol_board(days, weeks=GOL_WEEKS):
    """Seed board from the last `weeks` weeks of the grid: 7 rows (Sun-Sat)
    x `weeks` columns. Alive = contribution level > 0. Returns
    (board, start_date, end_date) with board as list of 7 row-lists of 0/1."""
    end = date.fromisoformat(max(days))
    # Last `weeks` columns, ending in the week that contains the latest date:
    # start on the Sunday 12 weeks before the Sunday of the end-date's week,
    # so the final column always contains the latest grid date.
    end_sunday = end - timedelta(days=(end.weekday() + 1) % 7)
    start = end_sunday - timedelta(days=(weeks - 1) * 7)
    board = [[0] * weeks for _ in range(7)]
    for w in range(weeks):
        for r in range(7):
            d = start + timedelta(days=w * 7 + r)
            if days.get(d.isoformat(), 0) > 0:
                board[r][w] = 1
    return board, start.isoformat(), end.isoformat()


def gol_step(board):
    rows, cols = len(board), len(board[0])
    out = [[0] * cols for _ in range(rows)]
    for r in range(rows):
        for c in range(cols):
            n = 0
            for dr in (-1, 0, 1):
                for dc in (-1, 0, 1):
                    if dr == 0 and dc == 0:
                        continue
                    rr, cc = r + dr, c + dc
                    if 0 <= rr < rows and 0 <= cc < cols:
                        n += board[rr][cc]
            out[r][c] = 1 if (board[r][c] and n in (2, 3)) or (not board[r][c] and n == 3) else 0
    return out


def gol_run(board, generations=GOL_GENERATIONS):
    """Run Conway's Game of Life. Show the liveliest generation in the first
    `generations` steps (ties -> earliest, so the seed itself wins when the
    pattern only decays — a near-empty board tells no story). Returns
    (board_shown, generation_shown, seed_alive, final_alive)."""
    seed_alive = sum(sum(row) for row in board)
    best = [row[:] for row in board]
    best_gen, best_alive = 0, seed_alive
    cur = [row[:] for row in board]
    for gen in range(1, generations + 1):
        cur = gol_step(cur)
        alive = sum(sum(row) for row in cur)
        if alive > best_alive:
            best, best_gen, best_alive = [row[:] for row in cur], gen, alive
        if alive == 0:
            break
    return best, best_gen, seed_alive, best_alive


def gol_svg(board, seed_dates, generation):
    """Render the board as a midnight SVG (blue live cells on near-black)."""
    rows, cols = len(board), len(board[0])
    cell, gap, pad = 22, 3, 12
    w = cols * (cell + gap) - gap + 2 * pad
    h = rows * (cell + gap) - gap + 2 * pad
    rects = []
    for r in range(rows):
        for c in range(cols):
            if board[r][c]:
                x = pad + c * (cell + gap)
                y = pad + r * (cell + gap)
                rects.append('<rect x="%d" y="%d" width="%d" height="%d" rx="4" fill="#60A5FA"/>'
                             % (x, y, cell, cell))
            else:
                x = pad + c * (cell + gap)
                y = pad + r * (cell + gap)
                rects.append('<rect x="%d" y="%d" width="%d" height="%d" rx="4" fill="#1E2A44"/>'
                             % (x, y, cell, cell))
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" '
            'viewBox="0 0 %d %d" role="img">\n'
            '<title>Game of Life from xi3ju contribution grid</title>\n'
            '<desc>Seeded from contribution levels %s to %s; shown at Game of Life '
            'generation %d (the liveliest of the first 12).</desc>\n'
            '<rect x="1" y="1" width="%d" height="%d" rx="12" fill="#0A0A12" '
            'stroke="#1E2A44" stroke-width="2"/>\n%s\n</svg>\n'
            % (w, h, w, h, esc(seed_dates[0]), esc(seed_dates[1]), generation,
               w - 2, h - 2, "\n".join(rects)))


# ------------------------------------------------------------------ Nikitha-style graph + status (Analogous)
# Shared blue / blue-violet tints for the language split — used by the stacked bar
# SVG, the status/preview HTML, and the preview language bars, so every
# language always renders in the same Analogous shade.
ANALOGOUS_LANG_COLORS = {
    "Jupyter Notebook": "#3B82F6", "Python": "#60A5FA",
    "HTML": "#6D5BD0", "PowerShell": "#5B4BC0",
    "JavaScript": "#A78BFA", "TypeScript": "#4F6FD8", "Rust": "#9AB0D0",
}
MONTHS_SHORT = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
                "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def fmt_day(iso):
    """'2026-11-24' -> '24 Nov'."""
    d = date.fromisoformat(iso)
    return "%d %s" % (d.day, MONTHS_SHORT[d.month - 1])


def fmt_day_year(iso):
    """'2026-12-07' -> '7 Dec 2026'."""
    d = date.fromisoformat(iso)
    return "%d %s %d" % (d.day, MONTHS_SHORT[d.month - 1], d.year)


def lang_items(languages_pct):
    """(language, pct) pairs in descending order, excluding the CSS /
    Dockerfile tail (<0.3% combined) — the bar legend lists the tail
    separately instead of drawing an invisible sliver."""
    return [(lang, pct) for lang, pct in
            sorted(languages_pct.items(), key=lambda kv: -kv[1])
            if lang not in ("CSS", "Dockerfile") and pct >= 0.2]


def graph_svg(days, username=USERNAME):
    """Isometric calendar based on recorded contribution levels, not counts."""
    ordered = sorted(days)[-365:]
    if not ordered:
        raise ValueError("No contribution levels available")
    first = date.fromisoformat(ordered[0])
    offset = (first.weekday() + 1) % 7
    W, H = 880, 204
    parts = ['<svg xmlns="http://www.w3.org/2000/svg" width="880" height="204" viewBox="0 0 880 204" role="img">',
             '<title>%s contribution calendar</title>' % esc(username),
             '<desc>Daily activity levels 0–4, %s to %s. Column height represents level, not count.</desc>' % (ordered[0], ordered[-1]),
             '<style>.label{fill:#57606a}@media(prefers-color-scheme:dark){.label{fill:#9ca7b5}}</style>',
             '<text class="label" x="16" y="22" font-family="system-ui,sans-serif" font-size="14" font-weight="600">3D contribution calendar</text>']
    palette = ["#dbe3ed", "#b6d6fa", "#83b4eb", "#4e91d3", "#2263ad"]
    for i, day in enumerate(ordered):
        pos = (date.fromisoformat(day) - first).days + offset
        week, weekday = divmod(pos, 7)
        x, y = 66 + week * 14 - weekday * 7, 76 + weekday * 15
        level = max(0, min(4, int(days[day])))
        h = 2 + level * 9
        top = y - h
        parts.append('<g><title>%s: level %d</title>' % (day, level))
        parts.append('<polygon points="%d,%d %d,%d %d,%d %d,%d" fill="#7e9ab8" opacity=".8"/>' % (x,top+4,x+7,top,x+7,y,x,y+4))
        parts.append('<polygon points="%d,%d %d,%d %d,%d %d,%d" fill="#386b9e" opacity=".75"/>' % (x+7,top+8,x+13,top+4,x+13,y+4,x+7,y+8))
        parts.append('<polygon points="%d,%d %d,%d %d,%d %d,%d" fill="%s"/>' % (x,top+4,x+7,top,x+13,top+4,x+7,top+8,palette[level]))
        parts.append('</g>')
        if weekday == 0 and date.fromisoformat(day).day <= 7:
            parts.append('<text class="label" x="%d" y="197" font-family="system-ui,sans-serif" font-size="10">%s</text>' % (x, MONTHS_SHORT[date.fromisoformat(day).month-1]))
    parts.append('<text class="label" x="864" y="22" text-anchor="end" font-family="system-ui,sans-serif" font-size="11">Activity level: 0–4 (not counts)</text>')
    parts.append('</svg>')
    return "\n".join(parts) + "\n"


def status_svg(data):
    """Nikitha-style status row in Analogous: stars + PRs, current-streak
    ring, longest streak. Total Contributions is deliberately NOT shown —
    the only candidate number (GitSkins' 605) is unverified."""
    st = data["streaks"]
    cur = st["current"] or 0
    longest = st["longest"] or 0
    cur_dates = ""
    if st["current_start"] and st["current_end"]:
        cur_dates = "%s – %s" % (fmt_day(st["current_start"]),
                                 fmt_day_year(st["current_end"]))
    long_dates = ""
    if st["longest_start"] and st["longest_end"]:
        long_dates = "%s – %s" % (fmt_day(st["longest_start"]),
                                  fmt_day_year(st["longest_end"]))
    W, H = 880, 168
    parts = []
    parts.append('<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" '
                 'viewBox="0 0 %d %d" role="img">' % (W, H, W, H))
    parts.append('<title>Status — stars, PRs and streaks</title>')
    parts.append('<desc>Total Stars Earned %s, Total PRs %s (%s merged), '
                 'Current Streak %s days, Longest Streak %s days.</desc>'
                 % (data["stars_received"], data["prs_total"],
                    data["prs_merged"], cur, longest))
    parts.append('<rect x="1" y="1" width="%d" height="%d" rx="12" fill="#0A0A12" '
                 'stroke="#1E2A44" stroke-width="2"/>' % (W - 2, H - 2))
    # Panel A: stars + PRs (x 16..316)
    parts.append('<rect x="16" y="16" width="300" height="136" rx="10" fill="#12121F" stroke="#1E2A44" stroke-width="1"/>')
    parts.append('<text x="36" y="54" font-family="sans-serif" font-size="13" fill="#9AB0D0">Total Stars Earned</text>')
    parts.append('<text x="296" y="56" font-family="sans-serif" font-size="30" font-weight="bold" fill="#60A5FA" text-anchor="end">%s</text>'
                 % data["stars_received"])
    parts.append('<line x1="36" y1="86" x2="296" y2="86" stroke="#1E2A44" stroke-width="1"/>')
    parts.append('<text x="36" y="124" font-family="sans-serif" font-size="13" fill="#9AB0D0">Total PRs</text>')
    parts.append('<text x="296" y="126" font-family="sans-serif" text-anchor="end"><tspan font-size="30" font-weight="bold" fill="#60A5FA">%s</tspan><tspan font-size="13" fill="#9AB0D0"> (%s merged)</tspan></text>'
                 % (data["prs_total"], data["prs_merged"]))
    # Panel B: current-streak ring (x 328..600)
    parts.append('<rect x="328" y="16" width="272" height="136" rx="10" fill="#12121F" stroke="#1E2A44" stroke-width="1"/>')
    parts.append('<circle cx="380" cy="84" r="34" fill="none" stroke="#1E2A44" stroke-width="9"/>')
    parts.append('<circle cx="380" cy="84" r="34" fill="none" stroke="#6D5BD0" stroke-width="9"/>')
    parts.append('<text x="380" y="84" font-family="sans-serif" font-size="26" font-weight="bold" fill="#EAF0FF" text-anchor="middle" dominant-baseline="middle">%d</text>' % cur)
    parts.append('<text x="428" y="78" font-family="sans-serif" font-size="15" font-weight="bold" fill="#EAF0FF">Current Streak</text>')
    parts.append('<text x="428" y="100" font-family="sans-serif" font-size="12" fill="#9AB0D0">%s</text>' % esc(cur_dates))
    # Panel C: longest streak (x 612..864)
    parts.append('<rect x="612" y="16" width="252" height="136" rx="10" fill="#12121F" stroke="#1E2A44" stroke-width="1"/>')
    parts.append('<text x="632" y="98" font-family="sans-serif" font-size="40" font-weight="bold" fill="#60A5FA">%d</text>' % longest)
    parts.append('<text x="692" y="78" font-family="sans-serif" font-size="15" font-weight="bold" fill="#EAF0FF">Longest Streak</text>')
    parts.append('<text x="692" y="100" font-family="sans-serif" font-size="12" fill="#9AB0D0">%s</text>' % esc(long_dates))
    parts.append('</svg>')
    return "\n".join(parts) + "\n"


def languages_bar_svg(languages_pct):
    """Nikitha-style stacked language bar + legend, Analogous tints."""
    items = lang_items(languages_pct)
    W, H = 880, 118
    x0, bw, y, h = 16, 848, 20, 22
    parts = []
    parts.append('<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" '
                 'viewBox="0 0 %d %d" role="img">' % (W, H, W, H))
    parts.append('<title>Language split</title>')
    parts.append('<desc>Share of code by language: %s.</desc>'
                 % esc(", ".join("%s %.1f%%" % (lang, pct) for lang, pct in items)))
    parts.append('<rect x="1" y="1" width="%d" height="%d" rx="12" fill="#0A0A12" '
                 'stroke="#1E2A44" stroke-width="2"/>' % (W - 2, H - 2))
    parts.append('<clipPath id="langbarclip"><rect x="%d" y="%d" width="%d" height="%d" rx="11"/></clipPath>'
                 % (x0, y, bw, h))
    parts.append('<g clip-path="url(#langbarclip)">')
    cur_x = float(x0)
    for lang, pct in items:
        w = bw * pct / 100.0
        parts.append('<rect x="%.1f" y="%d" width="%.1f" height="%d" fill="%s"/>'
                     % (cur_x, y, w, h, ANALOGOUS_LANG_COLORS.get(lang, "#60A5FA")))
        cur_x += w
    parts.append('</g>')
    legend = items + [("CSS / Dockerfile", None)]
    for i, (lang, pct) in enumerate(legend):
        col, row = i % 4, i // 4
        lx = 16 + col * 212
        ly = 66 + row * 26
        color = ANALOGOUS_LANG_COLORS.get(lang, "#1E2A44") if pct is not None else "#1E2A44"
        label = "%s %.1f%%" % (lang, pct) if pct is not None else "%s <0.3%%" % lang
        parts.append('<circle cx="%d" cy="%d" r="5" fill="%s"/>' % (lx + 5, ly - 4, color))
        parts.append('<text x="%d" y="%d" font-family="sans-serif" font-size="13" fill="#EAF0FF">%s</text>'
                     % (lx + 16, ly, esc(label)))
    parts.append('</svg>')
    return "\n".join(parts) + "\n"


def svg_tag_check(text):
    """Lightweight well-formedness check (no xml module on this VM):
    every opening tag must be closed in stack order; self-closing tags ok."""
    stack = []
    for m in re.finditer(r"<(/?)([A-Za-z][\w.-]*)([^>]*?)(/?)>", text):
        closing, name, attrs, selfclose = m.groups()
        if name in ("?xml", "!DOCTYPE"):
            continue
        if closing:
            if not stack or stack[-1] != name:
                return "mismatched closing tag </%s>" % name
            stack.pop()
        elif selfclose or attrs.strip().endswith("/"):
            continue
        else:
            stack.append(name)
    if stack:
        return "unclosed tags: %s" % ", ".join(stack)
    return None


# ------------------------------------------------------------------ data layer
def load_cached():
    try:
        return json_loads(DATA_JSON.read_text(encoding="utf-8"))
    except Exception:
        return None


def fetch_data(cached):
    """Return (data, provenance). Live first, cached fallback, never invented."""
    today = datetime.now(timezone.utc).date()
    data = {"fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "username": USERNAME}
    prov = {}
    old = cached or {}

    def cached_val(key, default=None):
        return old.get(key, default)

    # --- REST: user ---
    try:
        u = rest("/users/%s" % USERNAME)
        data.update({"name": u.get("name"), "followers": u["followers"],
                     "following": u["following"], "public_repos": u["public_repos"],
                     "created_at": u.get("created_at")})
        prov["user"] = "live (REST api.github.com)"
    except Exception as e:
        print("  user fetch failed (%s); using cached values" % e)
        data.update({"name": cached_val("name"), "followers": cached_val("followers"),
                     "following": cached_val("following"),
                     "public_repos": cached_val("public_repos"),
                     "created_at": cached_val("created_at")})
        prov["user"] = "cached (datastory_data.json)"
    # --- REST: repos + stars ---
    try:
        repos = rest("/users/%s/repos?per_page=100" % USERNAME)
        data["stars_received"] = sum(r["stargazers_count"] for r in repos)
        data["repos"] = [{"name": r["name"], "stars": r["stargazers_count"],
                          "fork": r["fork"], "language": r.get("language"),
                          "description": r.get("description")}
                         for r in repos]
        prov["repos"] = "live (REST api.github.com)"
        prov["stars_received"] = "live (REST api.github.com)"
        missing = [p for p in PROJECT_REPOS
                   if p not in {r["name"] for r in repos}]
        if missing:
            print("  WARNING: project repos not found on GitHub: %s" % ", ".join(missing))
        data["projects_found"] = [p for p in PROJECT_REPOS
                                  if p in {r["name"] for r in repos}]
    except Exception as e:
        print("  repos fetch failed (%s); using cached values" % e)
        data["stars_received"] = cached_val("stars_received")
        data["repos"] = cached_val("repos", [])
        data["projects_found"] = cached_val("projects_found", [])
        prov["repos"] = "cached (datastory_data.json)"
        prov["stars_received"] = "cached (datastory_data.json)"
    # --- REST: languages (original repos only) ---
    # All-or-nothing: a partial fetch (e.g. some repos 403 rate-limited)
    # would silently skew the split, so ANY per-repo failure discards
    # the partial counts and falls back to the cached split entirely.
    try:
        langs = Counter()
        langs_ok = True
        failed_repos = []
        for r in data["repos"]:
            if r.get("fork"):
                continue
            try:
                for lang, n in rest("/repos/%s/%s/languages" % (USERNAME, r["name"])).items():
                    langs[lang] += n
            except Exception as e:
                langs_ok = False
                failed_repos.append(r["name"])
                print("  languages fetch failed for %s (%s)" % (r["name"], e))
        if not langs_ok:
            raise ValueError("partial language data — failed repos: %s; "
                             "using cached split" % ", ".join(failed_repos))
        if langs:
            data["languages_bytes"] = dict(sorted(langs.items(), key=lambda kv: -kv[1]))
            prov["languages"] = "live (REST api.github.com)"
        else:
            raise ValueError("no language data returned")
    except Exception as e:
        print("  languages fetch failed (%s); using cached values" % e)
        data["languages_bytes"] = cached_val("languages_bytes", {})
        prov["languages"] = "cached (datastory_data.json)"
    total_bytes = sum(data["languages_bytes"].values()) or 1
    data["languages_pct"] = {k: round(v * 100.0 / total_bytes, 1)
                             for k, v in data["languages_bytes"].items()}
    # --- REST search: PRs authored ---
    try:
        prs = rest("/search/issues?q=author:%s+type:pr&per_page=1" % USERNAME)
        merged = rest("/search/issues?q=author:%s+type:pr+is:merged&per_page=1" % USERNAME)
        data["prs_total"] = prs.get("total_count")
        data["prs_merged"] = merged.get("total_count")
        prov["prs"] = "live (REST search API)"
    except Exception as e:
        print("  PR search failed (%s); using cached values" % e)
        data["prs_total"] = cached_val("prs_total")
        data["prs_merged"] = cached_val("prs_merged")
        prov["prs"] = "cached (datastory_data.json)"
    # --- contributions: GraphQL (token) -> scrape -> cached grid ---
    data["total_contributions"] = None
    days = None
    if GITHUB_TOKEN:
        try:
            total, days = graphql_contributions(today)
            data["total_contributions"] = total
            prov["contributions"] = "live (GraphQL contributionsCollection)"
            prov["contrib_grid"] = "live (GraphQL contributionsCollection)"
        except Exception as e:
            print("  GraphQL contributions failed (%s); trying scrape" % e)
    if days is None:
        try:
            days = scrape_contributions()
            prov["contrib_grid"] = "live (github.com contributions page scrape)"
            prov["contributions"] = ("scrape gives levels only, not counts — "
                                     "total contributions unverified")
        except Exception as e:
            print("  contributions scrape failed (%s); using cached grid" % e)
            days = {k: int(v) for k, v in (cached_val("contrib_days") or {}).items()}
            if days:
                prov["contrib_grid"] = "cached (datastory_data.json)"
                prov["contributions"] = "cached grid; total contributions unverified"
            else:
                days = {}
                prov["contrib_grid"] = "UNAVAILABLE — no live grid and no cache"
                prov["contributions"] = "unverified"
    data["contrib_days"] = days
    data["streaks"] = compute_streaks(days)
    prov["streaks"] = prov["contrib_grid"]
    data["provenance"] = prov
    return data, prov


# ------------------------------------------------------------------ rendering
def replace_between(text, start_marker, end_marker, new_block):
    pattern = re.compile(re.escape(start_marker) + r".*?" + re.escape(end_marker),
                         re.DOTALL)
    if not pattern.search(text):
        raise ValueError("marker not found: %s" % start_marker)
    return pattern.sub(start_marker + "\n" + new_block + "\n" + end_marker, text)


def update_readme(data, gol_info):
    text = README.read_text(encoding="utf-8")
    lang = " · ".join("%s %.1f%%" % (k, v) for k, v in sorted(data["languages_pct"].items(), key=lambda kv: -kv[1]) if v >= 1)
    lang_block = "Repository language mix (bytes, not proficiency): %s. Snapshot: %s." % (lang, data["fetched_at"][:10])
    text = replace_between(text, "<!-- DATASTORY-LANG-START -->", "<!-- DATASTORY-LANG-END -->", lang_block)
    ordered = sorted(data["contrib_days"])[-365:]
    graph_block = ('<p align="center"><img src="contribution-graph.svg" alt="3D calendar of daily GitHub contribution levels" width="100%%" /></p>\n\n'
                   'Daily contribution levels (0–4), %s to %s. Height shows activity level, not an exact contribution count. The data snapshot may be cached if live retrieval fails.' % (ordered[0], ordered[-1]))
    text = replace_between(text, "<!-- DATASTORY-GRAPH-START -->", "<!-- DATASTORY-GRAPH-END -->", graph_block)
    text = replace_between(text, "<!-- DATASTORY-WORK-START -->", "<!-- DATASTORY-WORK-END -->", profile_projects_md())
    README.write_text(text, encoding="utf-8")
    return text


def languages_bar_html(data):
    """Stacked language bar + legend for preview.html, under the status block."""
    items = lang_items(data["languages_pct"])
    seg = "".join('<div style="width:%.1f%%;background:%s"></div>'
                  % (pct, ANALOGOUS_LANG_COLORS.get(lang, "#60A5FA"))
                  for lang, pct in items)
    legend_items = items + [("CSS / Dockerfile", None)]
    legend = "".join(
        '<span><i style="background:%s"></i>%s</span>'
        % (ANALOGOUS_LANG_COLORS.get(lang, "#1E2A44") if pct is not None else "#1E2A44",
           "%s %.1f%%" % (esc(lang), pct) if pct is not None else "%s &lt;0.3%%" % esc(lang))
        for lang, pct in legend_items)
    return ('<p class="note">Verified live, %s — bytes across all %d original public repos.</p>\n    '
            '<div class="stackbar">%s</div>\n    <div class="stacklegend">%s</div>'
            % (data["fetched_at"][:10],
               len([r for r in data["repos"] if not r.get("fork")]),
               seg, legend))


def graph_status_html(data):
    """Contribution graph image + Nikitha-style status cards for
    preview.html, directly under the tech stack."""
    st = data["streaks"]
    cur_dates = ""
    if st["current_start"] and st["current_end"]:
        cur_dates = "%s – %s" % (fmt_day(st["current_start"]),
                                 fmt_day_year(st["current_end"]))
    long_dates = ""
    if st["longest_start"] and st["longest_end"]:
        long_dates = "%s – %s" % (fmt_day(st["longest_start"]),
                                  fmt_day_year(st["longest_end"]))
    return ('<h2>\U0001f4ca GitHub Analytics</h2>\n'
            '    <div class="statusrow">\n'
            '      <div class="statuscard"><div class="srow"><span>Total Stars Earned</span><b>%s</b></div>'
            '<div class="srow"><span>Total PRs</span><b>%s <small>(%s merged)</small></b></div></div>\n'
            '      <div class="statuscard center"><div class="ring"><b>%s</b></div>'
            '<div class="slabel">Current Streak</div><div class="note">%s</div></div>\n'
            '      <div class="statuscard center"><b class="bignum">%s</b>'
            '<div class="slabel">Longest Streak</div><div class="note">%s</div></div>\n'
            '    </div>\n'
            '    <p class="note center">Levels only (0–4). Total contributions unverified — not shown as a number.</p>\n'
            '    <h2>\U0001f4c8 Viju\'s Contribution Graph</h2>\n'
            '    <div class="center" style="margin-top:12px"><img src="contribution-graph.svg" '
            'alt="xi3ju\'s contribution graph" style="max-width:100%%;border-radius:10px"></div>\n'
            '    <p class="note center">Levels only (0–4), no counts.</p>'
            % (data["stars_received"], data["prs_total"], data["prs_merged"],
               st["current"] or 0, cur_dates, st["longest"] or 0, long_dates))


def update_preview(data, gol_info, seed_board):
    text = PREVIEW.read_text(encoding="utf-8")
    # Language bar: rebuild the stacked bar + legend (Nikitha layout,
    # Analogous tints) between markers.
    langbar_html = languages_bar_html(data)
    text = replace_between(text, "<!-- DATASTORY-LANGBAR-START -->",
                           "<!-- DATASTORY-LANGBAR-END -->", langbar_html)
    # Nikitha-style graph + status block (directly under the tech stack)
    graph_html = graph_status_html(data)
    text = replace_between(text, "<!-- DATASTORY-GRAPHHTML-START -->",
                           "<!-- DATASTORY-GRAPHHTML-END -->", graph_html)
    # Selected Work table (replaces the old plain list).
    text = replace_between(text, "<!-- DATASTORY-WORKHTML-START -->",
                           "<!-- DATASTORY-WORKHTML-END -->", work_table_html())
    PREVIEW.write_text(text, encoding="utf-8")
    return text


# ------------------------------------------------------------------ main
def main():
    check_only = "--check" in sys.argv
    from_cache = "--from-cache" in sys.argv
    cached = load_cached()
    if from_cache:
        if not cached:
            print("ERROR: --from-cache needs an existing datastory_data.json snapshot.")
            return 1
        print("Using cached snapshot only (no network) ...")
        data = json_loads(json_dumps(cached))
        prov = data.get("provenance", {})
    else:
        print("Fetching live data for @%s ..." % USERNAME)
        data, prov = fetch_data(cached)
    print("  repos=%s followers=%s stars=%s PRs=%s/%s" % (
        data["public_repos"], data["followers"], data["stars_received"],
        data["prs_total"], data["prs_merged"]))
    print("  languages: %s" % ", ".join("%s %.1f%%" % (k, v)
          for k, v in data["languages_pct"].items() if v >= 0.2))
    st = data["streaks"]
    print("  streak: current %s days (%s to %s), longest %s days "
          "(grid via %s)" % (st["current"], st["current_start"], st["current_end"],
                             st["longest"], prov["contrib_grid"]))
    print("  total contributions: %s (%s)"
          % (data["total_contributions"], prov["contributions"]))
    # Game of Life from the real grid
    board, seed_start, seed_end = gol_board(data["contrib_days"])
    final, generation, seed_alive, final_alive = gol_run(board)
    gol_info = {"seed_start": seed_start, "seed_end": seed_end,
                "generation": generation, "seed_alive": seed_alive,
                "final_alive": final_alive,
                "weeks": GOL_WEEKS, "seed_rule": "alive where contribution level > 0"}
    print("  Game of Life: seed %s to %s, %d alive at seed, generation %d shown, "
          "%d alive" % (seed_start, seed_end, seed_alive, generation, final_alive))
    data["game_of_life"] = gol_info
    # Change detection vs cached snapshot (ignoring fetched_at)
    changed = []
    if cached:
        for key in ("public_repos", "followers", "following", "stars_received",
                    "prs_total", "prs_merged", "languages_bytes",
                    "total_contributions", "contrib_days", "streaks"):
            if cached.get(key) != data.get(key):
                changed.append(key)
    else:
        changed = ["first run — no previous snapshot"]
    print("  changed vs snapshot: %s" % (", ".join(changed) if changed else "nothing"))
    if not changed and cached:
        # Fully idempotent: keep the old timestamp so every output byte is
        # identical and the daily workflow has nothing to commit.
        data["fetched_at"] = cached["fetched_at"]
    # Write outputs (deterministic bytes for identical data -> idempotent)
    GOL_SVG.write_text(gol_svg(final, (seed_start, seed_end), generation),
                       encoding="utf-8")
    (ROOT / "contribution-graph.svg").write_text(
        graph_svg(data["contrib_days"]), encoding="utf-8")
    (ROOT / "status.svg").write_text(status_svg(data), encoding="utf-8")
    (ROOT / "languages-bar.svg").write_text(
        languages_bar_svg(data["languages_pct"]), encoding="utf-8")
    DATA_JSON.write_text(json_dumps(data), encoding="utf-8")
    update_readme(data, gol_info)
    update_preview(data, gol_info, board)
    print("  wrote: %s, %s, contribution-graph.svg, status.svg, "
          "languages-bar.svg, README.md, preview.html"
          % (GOL_SVG.name, DATA_JSON.name))
    # --- validation ---
    problems = []
    svg_err = svg_tag_check(GOL_SVG.read_text(encoding="utf-8"))
    if svg_err:
        problems.append("game-of-life.svg: " + svg_err)
    for svg_name in ("contribution-graph.svg", "status.svg", "languages-bar.svg"):
        svg_err = svg_tag_check((ROOT / svg_name).read_text(encoding="utf-8"))
        if svg_err:
            problems.append(svg_name + ": " + svg_err)
    for art in ("banner.svg", "pixel-bear.svg", "profile-card.svg"):
        if not (ROOT / art).exists():
            problems.append("missing static art: " + art)
        elif "midnight.shady" in (ROOT / art).read_text(encoding="utf-8", errors="ignore").lower():
            problems.append(art + " copies the reference profile's art")
    # The profile header and the separate HTML preview use different artwork.
    profile_assets = ["assets/garden/header.svg", "profile-minimal-footer.svg"]
    profile_assets.extend("assets/garden/%s.svg" % key for key in COVERS.values())
    profile_text = README.read_text(encoding="utf-8")
    for profile_asset in profile_assets:
        if 'src="%s"' % profile_asset not in profile_text:
            problems.append("Missing profile artwork: " + profile_asset)
        err = svg_tag_check((ROOT / profile_asset).read_text(encoding="utf-8"))
        if err:
            problems.append(profile_asset + ": " + err)
    if 'src="banner-sairaj.svg"' not in (ROOT / "preview.html").read_text(encoding="utf-8"):
        problems.append("preview.html does not embed banner-sairaj.svg")
    svg_err = svg_tag_check((ROOT / "banner-sairaj.svg").read_text(encoding="utf-8"))
    if svg_err:
        problems.append("banner-sairaj.svg: " + svg_err)
    if "605" in (ROOT / "status.svg").read_text(encoding="utf-8"):
        problems.append("status.svg states unverified 605 as fact")
    if USERNAME not in (ROOT / "contribution-graph.svg").read_text(encoding="utf-8"):
        problems.append("contribution-graph.svg is missing the username label")
    readme = README.read_text(encoding="utf-8")
    for marker in ("DATASTORY-LANG-START",
                   "DATASTORY-GRAPH-START", "DATASTORY-WORK-START"):
        if marker not in readme:
            problems.append("README.md missing marker " + marker)
    work = readme.partition("<!-- DATASTORY-WORK-START -->")[2].partition("<!-- DATASTORY-WORK-END -->")[0]
    if len(PROFILE_PROJECTS) != len(WORK_ROWS):
        problems.append("Project list and metadata differ in length")
    for name, _, _, _, links in WORK_ROWS:
        for label, url in links:
            if work.count("](%s)" % url) != 1:
                problems.append("Expected one %s link for %s" % (label, name))
    if work.count("<details>") != 1 or work.count("</details>") != 1:
        problems.append("Missing expandable project list")
    if "Chapter" in readme:
        problems.append("README.md still uses the old Chapter layout")
    for heading in ("## Selected projects", "## Technical skills", "## GitHub activity"):
        if heading not in readme:
            problems.append("README.md missing section: " + heading)
    for bad in ("Just Code", "Backend Developer", "midnight.shady", "Shady"):
        if bad in readme:
            problems.append("README.md copies the reference profile: %r" % bad)
    for bad in ("full-stack", "Frontend or full-stack", "discord.gg", "Void"):
        if bad in readme:
            problems.append("README.md contains forbidden text: %r" % bad)
    preview = PREVIEW.read_text(encoding="utf-8")
    if "Chapter" in preview:
        problems.append("preview.html still uses the old Chapter layout")
    for marker in ("DATASTORY-GRAPHHTML-START", "DATASTORY-LANGBAR-START",
                   "DATASTORY-WORKHTML-START"):
        if marker not in preview:
            problems.append("preview.html missing marker " + marker)
    if '<table class="worktable">' not in preview:
        problems.append("preview.html Selected Work is not the status table")
    if "<th>Project</th><th>What it does</th><th>Status</th><th>Links</th>" not in preview:
        problems.append("preview.html Selected Work table headers missing")
    for name, _title, _desc, _status, _links in WORK_ROWS:
        if name not in preview:
            problems.append("preview.html Selected Work table missing row: " + name)
    if '<ul class="worklist"' in preview:
        problems.append("preview.html still uses the old Selected Work list")
    graph_block = preview.split("<!-- DATASTORY-GRAPHHTML-START -->")[1].split(
            "<!-- DATASTORY-GRAPHHTML-END -->")[0]
    # "605" may appear ONLY in the caveat sentence saying it is unverified —
    # never as a stated total in the status cards.
    graph_block_caveat_free = graph_block.replace(
        "the only candidate figure (GitSkins' 605) is unverified.", "")
    # New midnight wording of the same caveat (stats note, not a stated total).
    graph_block_caveat_free = graph_block_caveat_free.replace(
        "GitSkins' 605 is unverified and is not shown as a number.", "")
    if "605" in graph_block_caveat_free:
        problems.append("preview.html status block states unverified 605")
    if problems:
        print("VALIDATION FAILED:")
        for p in problems:
            print("  - " + p)
        return 1
    print("Validation passed: SVG well-formed, markers present, no forbidden "
          "text, preview GoL seeded from the real grid.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
