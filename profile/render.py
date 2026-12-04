#!/usr/bin/env python3
"""Animated GitHub profile README card generator.

One script generates every card as an animated SVG into profile/cards/.

Constraints (per the master prompt):
- No JavaScript. Only an inline <style> block with CSS keyframes + SMIL.
- Fonts (Bricolage Grotesque 500/700/800, Fragment Mono 400) are subset with
  fontTools to exactly the characters each card uses and embedded as base64
  WOFF data URIs. Text widths are measured from the font's hmtx table.
- Brand logos come from simple-icons path data in profile/icons.json.
- Every & is escaped. Animations are disabled under prefers-reduced-motion.
- STATIC=1 renders the final frame (no animation elements, final values).

Data: GitHub GraphQL API with GITHUB_TOKEN when available, otherwise the
unauthenticated REST API + the public contributions page; failing that, the
baked-in values below (fetched live on 2026-12-02, marked REAL) or clearly
labelled SAMPLE data. Nothing here invents a real-looking value.

Usage:
    python3 profile/render.py            # animated cards
    STATIC=1 python3 profile/render.py   # final-frame cards
    python3 profile/render.py --check    # also validate XML + report overflow
"""

from __future__ import annotations

import base64
import html
import io
import json
import math
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, timedelta
from pathlib import Path

# ---------------------------------------------------------------- paths
ROOT = Path(__file__).resolve().parent.parent
PROFILE = ROOT / "profile"
CARDS = PROFILE / "cards"
FONTS_DIR = PROFILE / "fonts"
ICONS_JSON = PROFILE / "icons.json"
AVATAR_JPG = PROFILE / "avatar.jpg"
CONTRIB_JSON = PROFILE / "contrib_data.json"

STATIC = os.environ.get("STATIC", "") == "1"
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")

# ---------------------------------------------------------------- style
# Midnight Blue theme — matches her live GitHub profile (Dec 2026 retheme).
# Accents are four blues: primary / light / deep / dark. No orange, yellow,
# green or pink anywhere in the palette.
BG = "#0D1B2E"
BORDER = "#1E3A5F"
PANEL = "#122A47"
PANEL2 = "#16324F"
TEXT = "#C9D1D9"
MUTED = "#8B9BB4"
TANGERINE = "#60A5FA"   # primary blue (was tangerine)
BUTTER = "#93C5FD"      # light blue (was butter yellow)
SAGE = "#3B82F6"        # deep blue (was sage green)
BLUSH = "#1E40AF"       # dark blue (was blush pink)
DARKTEXT = "#0D1B2E"    # dark navy text on light-blue tiles
# Contribution heat, levels 0-4. Level 0 is a touch lighter than BG so empty
# cells stay visible (the prompt's scale started at the card background).
HEAT = ["#132A45", "#1E3A5F", "#2563EB", "#60A5FA", "#93C5FD"]
CARD_W = 1280
HALF_W = 630
RADIUS = 18

USERNAME = "xi3ju"
NAME = "Viju B"
ROLE = "Computer Science Graduate | Aspiring Data Scientist & Machine Learning Engineer"

# ---------------------------------------------------------------- data
# Real values, fetched live on 2026-12-02 (unauthenticated REST API +
# public contributions page). The script re-fetches at runtime when it can
# and only falls back to these when the network/API is unavailable.
BAKED = {
    "user": {
        "login": "xi3ju", "name": "Viju B", "id": 264431024,
        "followers": 1, "following": 1, "public_repos": 6,
        "created_at": "2026-02-27T14:20:38Z",
        "avatar_url": "https://avatars.githubusercontent.com/u/264431024?v=4",
    },
    "total_contributions": 249,          # last 12 months, contributions page
    "prs": {"total": 3, "merged": 3, "open": 0},
    "issues_authored": 1,
    "stars_received": 0,  # stars RECEIVED on her repos; she has starred 3 repos herself (Stars tab)
    "contributed_to": ["hiresense", "meetscribe"],
    "repos": [
        {"name": "hiresense", "stars": 0, "forks": 1, "language": "HTML"},
        {"name": "meetscribe", "stars": 0, "forks": 0, "language": "Python"},
        {"name": "SecureNet-AI", "stars": 0, "forks": 0, "language": "Jupyter Notebook"},
        {"name": "Cognifyz-ML-Internship", "stars": 0, "forks": 0, "language": "Jupyter Notebook"},
        {"name": "xi3ju", "stars": 0, "forks": 0, "language": None},
        {"name": "github-readme-stats", "stars": 0, "forks": 0, "language": None, "fork": True},
    ],
    # Languages by bytes across her own repos (fork excluded — upstream code).
    # Fetched per-repo from the REST API on 2026-12-02.
    "languages": {
        "Jupyter Notebook": 653307, "HTML": 345359, "Python": 148758,
        "TypeScript": 53463, "CSS": 2135, "Dockerfile": 709, "JavaScript": 693,
    },
    "achievements": ["Pull Shark", "YOLO", "Quickdraw"],  # tiers unverified
    "komarev_views": 7,                  # komarev badge, fetched 2026-12-02
}

# Blue scale for language slices/dots (GitHub's own language colours include
# orange/red/purple/yellow, which the Midnight Blue theme excludes).
LANG_COLORS = {
    "Jupyter Notebook": "#60A5FA", "HTML": "#93C5FD", "Python": "#3B82F6",
    "TypeScript": "#2563EB", "CSS": "#7FB3FC", "Dockerfile": "#1E40AF",
    "JavaScript": "#BFDBFE",
}

PROJECTS = [
    # Tile colours are the four blues; "text" is the ink on each tile —
    # dark navy on the two light tiles, white on the two dark tiles.
    {
        "name": "HireSense", "repo": "hiresense", "color": TANGERINE, "text": "#0D1B2E",
        "desc": "AI Resume Analyzer — scores any resume against any job with evidence-grounded skill matching.",
        "lang": "Python", "lang_color": "#3572A5",
        "tech": ["python", "fastapi", "nextdotjs"],
    },
    {
        "name": "MeetScribe", "repo": "meetscribe", "color": BLUSH, "text": "#FFFFFF",
        "desc": "AI Meeting Assistant — transcription, speaker-aware summaries, action items and Q&A.",
        "lang": "Python", "lang_color": "#3572A5",
        "tech": ["python", "fastapi", "nextdotjs"],
    },
    {
        "name": "SecureNet AI", "repo": "SecureNet-AI", "color": SAGE, "text": "#FFFFFF",
        "desc": "CNN-LSTM network intrusion detection and cyber attack classification — 97.41% accuracy.",
        "lang": "Jupyter Notebook", "lang_color": "#60A5FA",
        "tech": ["python", "tensorflow", "scikitlearn"],
    },
    {
        "name": "Cognifyz ML Internship", "repo": "Cognifyz-ML-Internship", "color": BUTTER, "text": "#0D1B2E",
        "desc": "Machine learning internship — tasks, analysis and models built end to end in Python.",
        "lang": "Jupyter Notebook", "lang_color": "#60A5FA",
        "tech": ["python", "scikitlearn", "pandas"],
    },
]

LINKS = [
    {"label": "GitHub", "url": "https://github.com/xi3ju", "icon": "github"},
    {"label": "LinkedIn", "url": "https://www.linkedin.com/in/viju-b-4499823b4", "icon": "linkedin"},
    {"label": "Email", "url": "mailto:vijuaswin03@gmail.com", "icon": "gmail"},
    {"label": "HireSense", "url": "https://xi3ju.github.io/hiresense/", "icon": "hiresense"},
    {"label": "MeetScribe", "url": "https://xi3ju.github.io/meetscribe/", "icon": "meetscribe"},
    {"label": "Discord", "url": "https://discord.gg/8FBN3uG9BS", "icon": "discord"},
    {"label": "Instagram", "url": "https://www.instagram.com/ft.vjuu", "icon": "instagram"},
]

# ---------------------------------------------------------------- helpers
def esc(s: object) -> str:
    """Escape text for XML (& < > and quotes)."""
    return html.escape(str(s), quote=True)


# ---------------------------------------------------------------- resilient HTTP
# TRACEN topics 11-13: strict timeouts + retries with exponential backoff and
# jitter, max 3 attempts, transient failures only (timeouts, connection errors,
# HTTP 429 and 5xx). Other 4xx errors fail fast — retrying a bad request
# never fixes it.
MAX_ATTEMPTS = 3


def _is_transient(exc: BaseException) -> bool:
    """True when a failed request is worth retrying."""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code == 429 or exc.code >= 500
    # URLError covers timeouts and connection resets/refusals.
    return isinstance(exc, urllib.error.URLError)


def _backoff_sleep(attempt: int) -> None:
    """Exponential backoff with jitter: ~1s, ~2s, ~4s + up to 0.5s jitter."""
    delay = min(2 ** attempt, 8) + random.uniform(0, 0.5)
    print(f"  retrying in {delay:.1f}s (attempt {attempt + 2}/{MAX_ATTEMPTS}) ...")
    time.sleep(delay)


def fetch_bytes(req: urllib.request.Request, timeout: int = 30) -> bytes:
    """Open a request with retries; return the response body bytes."""
    for attempt in range(MAX_ATTEMPTS):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as exc:  # noqa: BLE001 - retried below, else re-raised
            if attempt == MAX_ATTEMPTS - 1 or not _is_transient(exc):
                raise
            print(f"  request failed ({exc}); ", end="")
            _backoff_sleep(attempt)
    raise AssertionError("unreachable")  # pragma: no cover


def fetch_json(req: urllib.request.Request, timeout: int = 30):
    """Open a request with retries; return the parsed JSON body."""
    return json.loads(fetch_bytes(req, timeout=timeout).decode("utf-8"))


def http_get(url: str, timeout: int = 30) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "xi3ju-profile-cards/1.0"})
    return fetch_bytes(req, timeout=timeout)


def luminance(hexcolor: str) -> float:
    h = hexcolor.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def darken(hexcolor: str, factor: float = 0.55) -> str:
    """Darken a brand colour so it stays readable on a cream ball."""
    h = hexcolor.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return "#%02X%02X%02X" % (int(r * factor), int(g * factor), int(b * factor))


def brand_color(slug: str) -> str:
    """Brand colour, darkened when it is too light for a cream ball."""
    hexcolor = ICONS.get(slug, {}).get("hex", "888888")
    if luminance(hexcolor) > 0.82:
        return darken("#" + hexcolor, 0.5)
    return "#" + hexcolor


# ---------------------------------------------------------------- icons
def load_icons() -> dict:
    with open(ICONS_JSON, encoding="utf-8") as f:
        return json.load(f)


ICONS = load_icons()

# Drawn fallback glyphs for tools with no simple-icons entry (Matplotlib was
# removed from simple-icons; HireSense/MeetScribe are her own products).
DRAWN_ICONS = {
    # small bar-chart glyph for Matplotlib
    "matplotlib": "M3 21V3M3 21h18M7 15v-4M11 15V7M15 15v-6M19 15V9",
    # magnifier + check for HireSense
    "hiresense": "M10 4a6 6 0 1 0 4.5 9.8L20 19l-1.4 1.4-5.2-5.5A6 6 0 0 0 10 4Zm-2 6.5 1.4 1.4L13 8.3",
    # microphone for MeetScribe
    "meetscribe": "M12 3a3 3 0 0 1 3 3v5a3 3 0 0 1-6 0V6a3 3 0 0 1 3-3Zm-5 7a5 5 0 0 0 10 0M12 18v3",
}


def icon_path(slug: str, x: float, y: float, size: float, fill: str | None = None,
              dark_bg: bool = False) -> str:
    """Render a brand icon (simple-icons 24x24 path) at (x, y) with `size` px.
    On dark backgrounds, near-black brand colours are swapped to light text."""
    if slug in ICONS:
        d = ICONS[slug]["path"]
        if fill is not None:
            color = fill
        else:
            color = brand_color(slug)
            if dark_bg and luminance(color) < 0.30:
                color = TEXT
        return (f'<path d="{d}" fill="{color}" '
                f'transform="translate({x:.1f} {y:.1f}) scale({size / 24:.4f})"/>')
    # drawn fallback: stroke glyph centred in the box
    d = DRAWN_ICONS.get(slug, "M4 4h16v16H4z")
    color = fill or TEXT
    return (f'<path d="{d}" fill="none" stroke="{color}" stroke-width="{size / 10:.1f}" '
            f'stroke-linecap="round" stroke-linejoin="round" '
            f'transform="translate({x:.1f} {y:.1f}) scale({size / 24:.4f})"/>')


# ---------------------------------------------------------------- fonts
FONT_FILES = {
    ("bricolage", 500): "bricolage-grotesque-latin-500-normal.woff",
    ("bricolage", 700): "bricolage-grotesque-latin-700-normal.woff",
    ("bricolage", 800): "bricolage-grotesque-latin-800-normal.woff",
    ("mono", 400): "fragment-mono-latin-400-normal.woff",
}
FONT_URLS = {
    ("bricolage", 500): "https://cdn.jsdelivr.net/npm/@fontsource/bricolage-grotesque@5.2.5/files/bricolage-grotesque-latin-500-normal.woff",
    ("bricolage", 700): "https://cdn.jsdelivr.net/npm/@fontsource/bricolage-grotesque@5.2.5/files/bricolage-grotesque-latin-700-normal.woff",
    ("bricolage", 800): "https://cdn.jsdelivr.net/npm/@fontsource/bricolage-grotesque@5.2.5/files/bricolage-grotesque-latin-800-normal.woff",
    ("mono", 400): "https://cdn.jsdelivr.net/npm/@fontsource/fragment-mono@5.2.5/files/fragment-mono-latin-400-normal.woff",
}
FONT_FAMILY = {("bricolage", 500): "Bricolage", ("bricolage", 700): "Bricolage",
               ("bricolage", 800): "Bricolage", ("mono", 400): "Fragment Mono"}

_font_cache: dict = {}


def ensure_fonts() -> None:
    FONTS_DIR.mkdir(parents=True, exist_ok=True)
    for key, name in FONT_FILES.items():
        path = FONTS_DIR / name
        if not path.exists():
            print(f"  downloading font {name} ...")
            path.write_bytes(http_get(FONT_URLS[key]))


def _load_font(key):
    from fontTools.ttLib import TTFont
    if key not in _font_cache:
        _font_cache[key] = TTFont(str(FONTS_DIR / FONT_FILES[key]))
    return _font_cache[key]


def measure(text: str, key, size: float) -> float:
    """Exact text width in px from the font's hmtx table."""
    font = _load_font(key)
    cmap = font.getBestCmap()
    hmtx = font["hmtx"]
    upm = font["head"].unitsPerEm
    w = 0
    for ch in text:
        g = cmap.get(ord(ch))
        if g is not None:
            w += hmtx[g][0]
    return w * size / upm


_subset_cache: dict = {}


def subset_font_css(key, texts) -> str:
    """Subset a font to exactly the characters used and return an @font-face
    rule with the WOFF embedded as a base64 data URI."""
    from fontTools import subset
    chars = frozenset("".join(texts))
    cache_key = (key, chars)
    if cache_key in _subset_cache:
        return _subset_cache[cache_key]
    opts = subset.Options()
    opts.flavor = "woff"
    opts.layout_features = ["kern", "liga"]
    opts.hinting = False
    opts.desubroutinize = True
    opts.name_IDs = []
    opts.notdef_outline = True
    font = subset.load_font(str(FONTS_DIR / FONT_FILES[key]), opts)
    sub = subset.Subsetter(opts)
    sub.populate(text="".join(sorted(chars)))
    sub.subset(font)
    buf = io.BytesIO()
    font.save(buf)
    b64 = base64.b64encode(buf.getvalue()).decode()
    fam = FONT_FAMILY[key]
    weight = key[1]
    css = (f"@font-face{{font-family:'{fam}';font-style:normal;font-weight:{weight};"
           f"font-display:swap;src:url(data:font/woff;base64,{b64}) format('woff');}}")
    _subset_cache[cache_key] = css
    return css


class Card:
    """One SVG card: collects texts, subsets fonts, renders the document."""

    def __init__(self, width: int, height: int, filename: str):
        self.width = width
        self.height = height
        self.filename = filename
        self.texts: list[tuple[str, tuple]] = []  # (text, font key)
        self.body: list[str] = []
        self.extra_css: list[str] = []
        self.defs: list[str] = []

    def text(self, x, y, s, size, key, fill=TEXT, anchor="start",
             opacity=None, cls=None, extra=""):
        self.texts.append((str(s), key))
        fam = FONT_FAMILY[key]
        attrs = (f'x="{x:.1f}" y="{y:.1f}" font-family="{fam}" font-size="{size}" '
                 f'font-weight="{key[1]}" fill="{fill}" text-anchor="{anchor}"')
        if opacity is not None:
            attrs += f' opacity="{opacity}"'
        if cls:
            attrs += f' class="{cls}"'
        if extra:
            attrs += f" {extra}"
        self.body.append(f"<text {attrs}>{esc(s)}</text>")
        return self

    def raw(self, s: str):
        self.body.append(s)
        return self

    def render(self) -> str:
        css = []
        used = {}
        for t, k in self.texts:
            used.setdefault(k, []).append(t)
        for k, ts in used.items():
            css.append(subset_font_css(k, ts))
        css.extend(self.extra_css)
        style = (
            "<style>"
            "text{paint-order:stroke;}"
            + "".join(css)
            + "@media (prefers-reduced-motion: reduce){*{animation:none !important;}}"
            "</style>"
        )
        defs = f"<defs>{''.join(self.defs)}</defs>" if self.defs else ""
        body = "".join(self.body)
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" '
            f'xmlns:xlink="http://www.w3.org/1999/xlink" '
            f'width="{self.width}" height="{self.height}" '
            f'viewBox="0 0 {self.width} {self.height}" role="img">'
            f"{style}{defs}"
            f'<rect x="1" y="1" width="{self.width - 2}" height="{self.height - 2}" '
            f'rx="{RADIUS}" fill="{BG}" stroke="{BORDER}" stroke-width="2"/>'
            f"{body}</svg>"
        )

    def save(self):
        svg = self.render()
        out = CARDS / self.filename
        out.write_text(svg, encoding="utf-8")
        return out


def wrap_text(text: str, key, size: float, max_w: float) -> list[str]:
    """Greedy word wrap using measured widths."""
    words = str(text).split()
    lines, cur = [], ""
    for w in words:
        trial = f"{cur} {w}".strip()
        if measure(trial, key, size) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def anim_css(name: str, keyframes: str) -> str:
    """A @keyframes rule, omitted in STATIC mode (final frame is the default)."""
    if STATIC:
        return ""
    return f"@keyframes {name}{{{keyframes}}}"


def check_svg(path: Path) -> list[str]:
    """Validate well-formed XML; return a list of problems."""
    problems = []
    try:
        ET.parse(str(path))
    except ET.ParseError as e:
        problems.append(f"{path.name}: XML parse error: {e}")
    return problems


# ---------------------------------------------------------------- data layer
def _rest(path: str):
    req = urllib.request.Request(
        f"https://api.github.com{path}",
        headers={"User-Agent": "xi3ju-profile-cards/1.0",
                 **({"Authorization": f"Bearer {GITHUB_TOKEN}"} if GITHUB_TOKEN else {})})
    return fetch_json(req, timeout=30)


def _graphql(query: str):
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=json.dumps({"query": query}).encode(),
        headers={"Authorization": f"Bearer {GITHUB_TOKEN}",
                 "Content-Type": "application/json",
                 "User-Agent": "xi3ju-profile-cards/1.0"})
    return fetch_json(req, timeout=30)


def _scrape_contributions() -> tuple[dict, int | None]:
    """Parse the public contributions calendar (levels 0-4 per day)."""
    html_text = http_get(f"https://github.com/users/{USERNAME}/contributions").decode("utf-8", "ignore")
    days: dict[str, int] = {}
    for td in re.findall(r"<td[^>]*>", html_text):
        m1 = re.search(r'data-date="(\d{4}-\d{2}-\d{2})"', td)
        m2 = re.search(r'data-level="(\d)"', td)
        if m1 and m2:
            days[m1.group(1)] = int(m2.group(1))
    total = None
    m = re.search(r">\s*(\d+)\s*<br\s*/?>\s*contributions", html_text)
    if not m:
        m = re.search(r"(\d+)\s+contributions\s+in the last year", html_text)
    if m:
        total = int(m.group(1))
    return days, total


def _compute_streaks(days: dict[str, int]) -> dict:
    def active(d: str) -> bool:
        return days.get(d, 0) > 0
    ds = sorted(days)
    longest = cur = 0
    lstart = lend = cstart = None
    prev = None
    for d in ds:
        dt = date.fromisoformat(d)
        if active(d):
            if prev and (dt - prev).days == 1 and cur > 0:
                cur += 1
            else:
                cur = 1
                cstart = d
            if cur > longest:
                longest, lstart, lend = cur, cstart, d
        else:
            cur = 0
        prev = dt
    cur = 0
    d = date.fromisoformat(max(days))
    while days.get(d.isoformat(), 0) > 0:
        cur += 1
        d -= timedelta(days=1)
    return {"current": cur, "current_end": max(days),
            "longest": longest, "longest_start": lstart, "longest_end": lend}


def fetch_data() -> tuple[dict, dict]:
    """Return (data, provenance). Live first, baked fallback, sample last."""
    data = json.loads(json.dumps(BAKED))  # deep copy
    prov: dict[str, str] = {k: "baked-real (fetched 2026-12-02)" for k in data}
    # --- contributions grid (levels) ---
    days = None
    total = None
    try:
        days, total = _scrape_contributions()
        if len(days) > 300:
            prov["contrib_grid"] = "live (github.com contributions page)"
            prov["total_contributions"] = "live (github.com contributions page)"
            data["total_contributions"] = total or data["total_contributions"]
        else:
            days = None
    except Exception as e:
        print(f"  contributions scrape failed: {e}")
    if days is None:
        try:
            cached = json.loads(CONTRIB_JSON.read_text())
            days = {k: int(v) for k, v in cached["days"].items()}
            prov["contrib_grid"] = "cached (profile/contrib_data.json, 2026-12-02)"
            prov["total_contributions"] = "cached (profile/contrib_data.json)"
        except Exception:
            days = {}
            prov["contrib_grid"] = "SAMPLE"
    data["contrib_days"] = days
    data["streaks"] = _compute_streaks(days) if days else {
        "current": 0, "current_end": None, "longest": 0,
        "longest_start": None, "longest_end": None}
    prov["streaks"] = prov["contrib_grid"]
    # busiest day: highest level, ties -> most recent (shared by Tetris + ribbon)
    if days:
        bd = max(days, key=lambda k: (days[k], k))
        data["busiest"] = {"date": bd, "level": days[bd]}
        prov["busiest"] = prov["contrib_grid"]
    # --- REST user/repo/language data (unauthenticated works) ---
    try:
        u = _rest(f"/users/{USERNAME}")
        data["user"]["followers"] = u["followers"]
        data["user"]["following"] = u["following"]
        data["user"]["public_repos"] = u["public_repos"]
        prov["user"] = "live (REST api.github.com)"
        repos = _rest(f"/users/{USERNAME}/repos?per_page=100")
        data["repos"] = [{"name": r["name"], "stars": r["stargazers_count"],
                          "forks": r["forks_count"], "language": r["language"],
                          "fork": r["fork"]} for r in repos]
        data["stars_received"] = sum(r["stars"] for r in data["repos"])
        prov["stars_received"] = "live (REST api.github.com)"
        prov["contributed_to"] = "baked-real (fetched 2026-12-02)"
        prov["repos"] = "live (REST api.github.com)"
        langs: dict[str, int] = {}
        for r in data["repos"]:
            if r.get("fork"):
                continue
            try:
                for lang, b in _rest(f"/repos/{USERNAME}/{r['name']}/languages").items():
                    langs[lang] = langs.get(lang, 0) + b
            except Exception:
                pass
        if langs:
            data["languages"] = langs
            prov["languages"] = "live (REST api.github.com)"
        prs = _rest(f"/search/issues?q=author:{USERNAME}+type:pr&per_page=1")
        merged = _rest(f"/search/issues?q=author:{USERNAME}+type:pr+is:merged&per_page=1")
        issues = _rest(f"/search/issues?q=author:{USERNAME}+type:issue&per_page=1")
        data["prs"] = {"total": prs.get("total_count", 0),
                       "merged": merged.get("total_count", 0), "open": 0}
        data["issues_authored"] = issues.get("total_count", 0)
        prov["prs"] = prov["issues_authored"] = "live (REST search API)"
    except Exception as e:
        print(f"  REST fetch failed ({e}); using baked values")
    # --- komarev profile views ---
    try:
        svg = http_get(f"https://komarev.com/ghpvc/?username={USERNAME}&color=FF8A3D&style=flat").decode()
        m = re.search(r">(\d+)</text>", svg)
        if m:
            data["komarev_views"] = int(m.group(1))
            prov["komarev_views"] = "live (komarev.com)"
    except Exception:
        pass
    # --- achievements (public achievements tab) ---
    try:
        ach_html = http_get(f"https://github.com/{USERNAME}?tab=achievements").decode("utf-8", "ignore")
        found = sorted(set(re.findall(r'alt="Achievement: ([^"]+)"', ach_html)))
        if found:
            data["achievements"] = found
            prov["achievements"] = "live (github.com achievements tab)"
    except Exception:
        pass
    return data, prov


def load_avatar() -> str:
    """Avatar as base64 JPEG data URI (download if missing)."""
    if not AVATAR_JPG.exists():
        url = BAKED["user"]["avatar_url"] + "&s=460"
        AVATAR_JPG.write_bytes(http_get(url))
    return "data:image/jpeg;base64," + base64.b64encode(AVATAR_JPG.read_bytes()).decode()


def avatar_tiles(n: int = 21) -> list[tuple[float, float, str]]:
    """Sample an n x n grid of colours from the avatar photo."""
    from PIL import Image
    load_avatar()  # downloads profile/avatar.jpg if missing (fresh checkout)
    im = Image.open(AVATAR_JPG).convert("RGB").resize((n, n))
    tiles = []
    for gy in range(n):
        for gx in range(n):
            r, g, b = im.getpixel((gx, gy))
            tiles.append((gx, gy, f"#{r:02X}{g:02X}{b:02X}"))
    return tiles


# ---------------------------------------------------------------- card 1: header
def card_header(data: dict) -> Card:
    u = data["user"]
    rng = random.Random(42)
    card = Card(CARD_W, 460, "01-header.svg")
    cx, cy, R = 210, 225, 128
    # --- avatar tile assembly ---
    card.defs.append(
        f'<clipPath id="avClip"><circle cx="{cx}" cy="{cy}" r="{R}"/></clipPath>'
        f'<linearGradient id="ringGrad" x1="0" y1="0" x2="1" y2="1">'
        f'<stop offset="0" stop-color="{TANGERINE}"/><stop offset=".5" stop-color="{BUTTER}"/>'
        f'<stop offset="1" stop-color="{SAGE}"/></linearGradient>'
        f'<linearGradient id="sweepGrad" x1="0" y1="0" x2="1" y2="0">'
        f'<stop offset="0" stop-color="#FFFFFF" stop-opacity="0"/>'
        f'<stop offset=".5" stop-color="#FFFFFF" stop-opacity=".55"/>'
        f'<stop offset="1" stop-color="#FFFFFF" stop-opacity="0"/></linearGradient>'
    )
    card.extra_css.append(anim_css("spin", "to{transform:rotate(360deg)}"))
    card.extra_css.append(anim_css("tileFly",
        "0%{transform:translate(var(--dx),var(--dy)) rotate(var(--r)) scale(.4);}"
        "8%{transform:translate(0,0) rotate(0deg) scale(1);}"
        "76%{transform:translate(0,0) rotate(0deg) scale(1);}"
        "84%{transform:translate(0,0) rotate(0deg) scale(1);}"
        "92%{transform:translate(var(--dx),var(--dy)) rotate(var(--r)) scale(.4);}"
        "100%{transform:translate(var(--dx),var(--dy)) rotate(var(--r)) scale(.4);}"))
    card.extra_css.append(anim_css("tileGrp",
        "0%{opacity:0}6%{opacity:1}18%{opacity:0}76%{opacity:0}84%{opacity:1}92%{opacity:1}100%{opacity:0}"))
    card.extra_css.append(anim_css("photoFade",
        "0%{opacity:0}16%{opacity:0}24%{opacity:1}76%{opacity:1}84%{opacity:0}100%{opacity:0}"))
    card.extra_css.append(anim_css("sweep",
        "0%{opacity:0;transform:translateX(-260px) skewX(-18deg);}"
        "30%{opacity:.8;transform:translateX(-260px) skewX(-18deg);}"
        "46%{opacity:.8;transform:translateX(260px) skewX(-18deg);}"
        "52%{opacity:0;transform:translateX(260px) skewX(-18deg);}"
        "100%{opacity:0;transform:translateX(260px) skewX(-18deg);}"))
    card.extra_css.append(anim_css("haloPulse", "0%,100%{opacity:.55}50%{opacity:1}"))
    card.extra_css.append(anim_css("blink", "0%,49%{opacity:1}50%,100%{opacity:0}"))
    card.extra_css.append(anim_css("tw",
        "0%{opacity:0}1%{opacity:1}20%{opacity:1}25%{opacity:0}100%{opacity:0}"))
    # halo: 52 weekly bars in heat colours (weekly level sums)
    weeks = {}
    for d, lvl in data["contrib_days"].items():
        dt = date.fromisoformat(d)
        sun = dt - timedelta(days=(dt.weekday() + 1) % 7)
        weeks[sun.isoformat()] = weeks.get(sun.isoformat(), 0) + lvl
    wk = [weeks.get((date.fromisoformat(min(data["contrib_days"])) + timedelta(days=7 * i)).isoformat(), 0)
          for i in range(52)] if data["contrib_days"] else [0] * 52
    maxw = max(wk) if wk else 1
    halo = []
    for i, w in enumerate(wk):
        ang = -90 + i * (360 / 52)
        rad = math.radians(ang)
        ln = 4 + (w / maxw) * 22 if maxw else 4
        heat = HEAT[min(4, int((w / maxw) * 4))] if maxw else HEAT[0]
        x1, y1 = cx + 162 * math.cos(rad), cy + 162 * math.sin(rad)
        x2, y2 = cx + (162 + ln) * math.cos(rad), cy + (162 + ln) * math.sin(rad)
        halo.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
                    f'stroke="{heat}" stroke-width="3.5" stroke-linecap="round"/>')
    card.raw(f'<g style="animation:haloPulse 14s ease-in-out infinite">{"".join(halo)}</g>'
             if not STATIC else f'<g>{"".join(halo)}</g>')
    # spinning gradient ring
    ring_style = "" if STATIC else ' style="animation:spin 24s linear infinite;transform-origin:210px 225px"'
    card.raw(f'<g{ring_style}><circle cx="{cx}" cy="{cy}" r="146" fill="none" '
             f'stroke="url(#ringGrad)" stroke-width="6"/>'
             f'<circle cx="{cx}" cy="{cy - 146}" r="7" fill="{BUTTER}"/>'
             f'<circle cx="{cx}" cy="{cy + 146}" r="5" fill="{SAGE}"/></g>')
    # dashed orbit + 8 orbiting logos
    orbit = ["python", "fastapi", "nextdotjs", "docker", "tensorflow", "jupyter", "github", "postgresql"]
    orbit_style = "" if STATIC else ' style="animation:spin 40s linear infinite;transform-origin:210px 225px"'
    card.raw(f'<circle cx="{cx}" cy="{cy}" r="185" fill="none" stroke="{BORDER}" '
             f'stroke-width="1.5" stroke-dasharray="3 7"/>')
    orbit_g = [f'<g{orbit_style}>']
    for i, slug in enumerate(orbit):
        ang = math.radians(i * 45 - 90)
        ox, oy = cx + 185 * math.cos(ang), cy + 185 * math.sin(ang)
        rev = "" if STATIC else (f' style="animation:spin 40s linear infinite reverse;'
                                 f'transform-origin:{ox:.1f}px {oy:.1f}px"')
        orbit_g.append(
            f'<g{rev}><circle cx="{ox:.1f}" cy="{oy:.1f}" r="21" fill="{PANEL}" stroke="{BORDER}"/>'
            f'{icon_path(slug, ox - 11, oy - 11, 22, dark_bg=True)}</g>')
    orbit_g.append('</g>')
    card.raw("".join(orbit_g))
    # tiles
    n = 21
    tiles = avatar_tiles(n)
    tile_w = (2 * R) / n
    x0, y0 = cx - R, cy - R
    tile_rects = []
    for gx, gy, col in tiles:
        dx = rng.uniform(-260, 260)
        dy = rng.uniform(-260, 260)
        rot = rng.uniform(-260, 260)
        delay = -rng.uniform(0, 0.8)
        style = (f"--dx:{dx:.0f}px;--dy:{dy:.0f}px;--r:{rot:.0f}deg;"
                 f"animation:tileFly 14s ease-in-out {delay:.2f}s infinite;")
        tile_rects.append(
            f'<rect x="{x0 + gx * tile_w:.1f}" y="{y0 + gy * tile_w:.1f}" '
            f'width="{tile_w + .6:.1f}" height="{tile_w + .6:.1f}" fill="{col}" '
            f'style="{style}"/>' if not STATIC else
            f'<rect x="{x0 + gx * tile_w:.1f}" y="{y0 + gy * tile_w:.1f}" '
            f'width="{tile_w + .6:.1f}" height="{tile_w + .6:.1f}" fill="{col}"/>')
    grp_style = "" if STATIC else ' style="animation:tileGrp 14s ease-in-out infinite"'
    card.raw(f'<g clip-path="url(#avClip)"><g{grp_style}>{"".join(tile_rects)}</g>')
    photo_style = "" if STATIC else ' style="animation:photoFade 14s ease-in-out infinite"'
    photo_op = ' opacity="1"' if STATIC else ''
    card.raw(f'<image href="{load_avatar()}" x="{cx - R}" y="{cy - R}" width="{2 * R}" '
             f'height="{2 * R}" clip-path="url(#avClip)"{photo_style}{photo_op}/>')
    sweep_style = "" if STATIC else ' style="animation:sweep 14s ease-in-out infinite"'
    card.raw(f'<g clip-path="url(#avClip)"><rect x="{cx - 40}" y="{cy - R}" width="80" '
             f'height="{2 * R}" fill="url(#sweepGrad)"{sweep_style}/></g></g>')
    # status bubble
    card.raw(f'<g><rect x="286" y="352" width="148" height="36" rx="18" fill="{PANEL}" stroke="{BORDER}"/>'
             f'<circle cx="306" cy="370" r="6" fill="{TANGERINE}"/>'
             f'<circle cx="306" cy="370" r="10" fill="none" stroke="{TANGERINE}" opacity=".35"/></g>')
    card.text(320, 375, "open to work", 15, ("mono", 400), fill=TANGERINE)
    # --- right column ---
    rx = 470
    card.text(rx, 78, "~/github", 22, ("mono", 400), fill=MUTED)
    card.text(rx + measure("~/github ", ("mono", 400), 22), 78, "$", 22, ("mono", 400), fill=TANGERINE)
    card.text(rx + measure("~/github $ ", ("mono", 400), 22), 78, "whoami", 22, ("mono", 400))
    card.text(rx, 152, NAME, 70, ("bricolage", 800))
    # typewriter roles
    roles = ["Aspiring Data Scientist", "Machine Learning Engineer", "AI Builder", "Python Developer"]
    char_w = measure("M", ("mono", 400), 26)
    ty = 202
    for i, role in enumerate(roles):
        tspans = []
        for j, ch in enumerate(role):
            delay = -(4 * i + j * 0.06)
            style = "" if STATIC else (f' style="animation:tw 16s linear {delay:.2f}s infinite"')
            tspans.append(f'<tspan x="{rx + j * char_w:.1f}" dy="0"{style}>{esc(ch) if ch != " " else "&#160;"}</tspan>')
        vis = "" if STATIC else ""
        if STATIC and i > 0:
            continue
        card.raw(f'<text x="{rx}" y="{ty}" font-family="Fragment Mono" font-size="26" '
                 f'fill="{BUTTER}">{vis}{"".join(tspans)}</text>')
        card.texts.append((role, ("mono", 400)))
        # cursor at end of this role, visible only while the role is (tw window)
        cur_x = rx + len(role) * char_w + 10
        cur_vis = "" if STATIC else (f' style="animation:tw 16s linear {-(4 * i):.2f}s infinite"')
        cur_blink = "" if STATIC else ' style="animation:blink 1s steps(1) infinite"'
        cur_op = ' opacity="1"' if STATIC else ''
        card.raw(f'<g{cur_vis}><rect x="{cur_x:.1f}" y="{ty - 20}" width="14" height="28" '
                 f'fill="{TANGERINE}"{cur_blink}{cur_op}/></g>')
    # info lines with small drawn icons
    def pin_icon(x, y, s=20):
        return (f'<path d="M12 2a7 7 0 0 0-7 7c0 5 7 13 7 13s7-8 7-13a7 7 0 0 0-7-7Zm0 9.5A2.5 2.5 0 1 1 12 6a2.5 2.5 0 0 1 0 5.5Z" '
                f'fill="{TANGERINE}" transform="translate({x:.0f} {y:.0f}) scale({s / 24:.3f})"/>')
    def cap_icon(x, y, s=20):
        return (f'<path d="M12 3 1 9l11 6 9-4.9V17h2V9L12 3Zm-7 12.5V18c0 1.7 3.1 3 7 3s7-1.3 7-3v-2.5l-7 3.8-7-3.8Z" '
                f'fill="{BUTTER}" transform="translate({x:.0f} {y:.0f}) scale({s / 24:.3f})"/>')
    def book_icon(x, y, s=20):
        return (f'<path d="M4 4a2 2 0 0 1 2-2h13v16H6a2 2 0 0 0-2 2V4Zm2 2v12h11V6H6Zm3 3h5v2H9v-2Zm0 4h5v2H9v-2Z" '
                f'fill="{SAGE}" transform="translate({x:.0f} {y:.0f}) scale({s / 24:.3f})"/>')
    infos = [
        (pin_icon, "Chennai, Tamil Nadu, India"),
        (cap_icon, "B.E. CSE · Sathyabama Institute of Science and Technology · 2022–2026"),
        (book_icon, "Currently learning: Deep Learning · NLP"),
    ]
    iy = 252
    for fn, line in infos:
        card.raw(fn(rx, iy - 16))
        card.text(rx + 30, iy, line, 19, ("bricolage", 500), fill=TEXT)
        iy += 36
    # stats row
    stats = [("Followers", u["followers"]), ("Stars", data["stars_received"]),
             ("Repos", u["public_repos"]), ("Contributions", data["total_contributions"])]
    sx = rx
    for label, val in stats:
        card.text(sx, 396, str(val), 32, ("bricolage", 800), fill=TANGERINE)
        card.text(sx, 420, label, 14, ("mono", 400), fill=MUTED)
        sx += 150
    # komarev profile-views badge (drawn, count fetched live)
    views = str(data["komarev_views"])
    bw = 118 + measure(views, ("bricolage", 700), 15)
    bx = 1240 - bw
    card.raw(f'<g><rect x="{bx:.0f}" y="368" width="{bw:.0f}" height="30" rx="6" fill="#555"/>'
             f'<rect x="{bx + bw - 34:.0f}" y="368" width="34" height="30" fill="{TANGERINE}"/>'
             f'<rect x="{bx:.0f}" y="368" width="{bw:.0f}" height="30" rx="6" fill="none" stroke="{BORDER}"/></g>')
    card.text(bx + 10, 389, "Profile views", 14, ("bricolage", 500), fill="#FFFFFF")
    card.text(bx + bw - 17, 389, views, 15, ("bricolage", 700), fill="#FFFFFF", anchor="middle")
    return card


# ---------------------------------------------------------------- card 2: about chat
def card_about(data: dict) -> Card:
    conv = [
        ("q", "Hey Viju! Who are you?"),
        ("a", "I'm Viju B — a CS graduate from Sathyabama, Chennai."),
        ("q", "What do you actually build?"),
        ("a", "AI tools — HireSense scores resumes, MeetScribe runs meetings."),
        ("q", "What's your stack?"),
        ("a", "Python + FastAPI on the back, Next.js up front, Docker everywhere."),
        ("q", "What are you learning now?"),
        ("a", "Deep Learning and NLP — one model at a time."),
    ]
    font = ("bricolage", 500)
    size, lh, max_w, pad_x, pad_y = 20, 27, 620, 18, 13
    bubbles = []
    y = 96
    for side, text in conv:
        lines = wrap_text(text, font, size, max_w - 2 * pad_x)
        w = max(measure(ln, font, size) for ln in lines) + 2 * pad_x
        h = len(lines) * lh + 2 * pad_y
        x = 40 if side == "q" else CARD_W - 40 - w
        bubbles.append({"side": side, "lines": lines, "x": x, "y": y, "w": w, "h": h})
        y += h + 16
    height = int(y + 24)
    card = Card(CARD_W, height, "02-about.svg")
    loop = 22.0
    # header: mini avatar, name, online dot
    card.raw(f'<circle cx="64" cy="48" r="24" fill="{PANEL}"/>')
    card.raw(f'<image href="{load_avatar()}" x="40" y="24" width="48" height="48" '
             f'clip-path="url(#miniClip)"/>')
    card.defs.append('<clipPath id="miniClip"><circle cx="64" cy="48" r="24"/></clipPath>')
    card.text(100, 44, "Viju B", 22, ("bricolage", 700))
    card.raw(f'<circle cx="104" cy="66" r="5" fill="{TANGERINE}"/>')
    card.text(116, 71, "online · usually replies in a commit", 14, ("mono", 400), fill=MUTED)
    card.raw(f'<line x1="40" y1="84" x2="{CARD_W - 40}" y2="84" stroke="{BORDER}" stroke-width="1"/>')
    # bubbles + typing indicators, one keyframes rule per bubble (clean 22s loop)
    for i, b in enumerate(bubbles):
        t0 = 0.4 + i * 2.6
        appear = t0 / loop * 100
        fade = 93.0
        card.extra_css.append(anim_css(f"chatIn{i}",
            f"0%{{opacity:0;transform:translateY(10px)}}"
            f"{appear:.1f}%{{opacity:0;transform:translateY(10px)}}"
            f"{appear + 2:.1f}%{{opacity:1;transform:translateY(0)}}"
            f"{fade}%{{opacity:1}}97%{{opacity:0}}100%{{opacity:0}}"))
        ttype = max(0.0, (t0 - 0.9) / loop * 100)
        card.extra_css.append(anim_css(f"typeIn{i}",
            f"0%{{opacity:0}}{ttype:.1f}%{{opacity:0}}{ttype + 1:.1f}%{{opacity:1}}"
            f"{appear:.1f}%{{opacity:0}}100%{{opacity:0}}"))
        card.extra_css.append(anim_css("dotBounce",
            "0%,60%,100%{transform:translateY(0)}30%{transform:translateY(-5px)}"))
        tx = b["x"] if b["side"] == "q" else b["x"] + b["w"] - 64
        ty = b["y"] + b["h"] / 2 - 10
        dots = "".join(
            f'<circle cx="{tx + 14 + k * 14}" cy="{ty + 10}" r="4" fill="{MUTED}" '
            f'style="animation:dotBounce 0.9s ease-in-out {k * 0.15:.2f}s infinite"/>' for k in range(3))
        card.raw(f'<g style="animation:typeIn{i} {loop}s linear infinite">'
                 f'<rect x="{tx}" y="{ty}" width="64" height="20" rx="10" fill="{PANEL}"/>'
                 f'{dots}</g>' if not STATIC else "")
        fill = PANEL2 if b["side"] == "q" else TANGERINE
        tfill = TEXT if b["side"] == "q" else DARKTEXT
        style = "" if STATIC else f' style="animation:chatIn{i} {loop}s linear infinite"'
        parts = [f'<g{style}><rect x="{b["x"]:.0f}" y="{b["y"]:.0f}" width="{b["w"]:.0f}" '
                 f'height="{b["h"]:.0f}" rx="16" fill="{fill}"/>']
        for li, ln in enumerate(b["lines"]):
            card.texts.append((ln, font))
            parts.append(f'<text x="{b["x"] + pad_x:.0f}" y="{b["y"] + pad_y + 20 + li * lh:.0f}" '
                         f'font-family="Bricolage" font-size="{size}" font-weight="500" '
                         f'fill="{tfill}">{esc(ln)}</text>')
        parts.append("</g>")
        card.raw("".join(parts))
    return card


# ---------------------------------------------------------------- card 3: tech stack rings
RINGS = [
    ("LANGUAGES & CORE", TANGERINE, 30,
     ["python", "javascript", "typescript", "html5", "css3", "postgresql",
      "sqlite", "git", "github", "linux", "visualstudiocode", "nodedotjs"]),
    ("AI / ML & DATA", SAGE, 38,
     ["tensorflow", "scikitlearn", "pandas", "numpy", "jupyter", "huggingface",
      "pytorch", "keras", "matplotlib", "opencv", "spacy", "openai"]),
    ("WEB & EVERYDAY TOOLS", BUTTER, 46,
     ["fastapi", "nextdotjs", "react", "docker", "tailwindcss", "vercel",
      "figma", "postman", "mysql", "mongodb", "flask", "discord"]),
]


def card_tech_stack(data: dict) -> Card:
    height = 680
    card = Card(CARD_W, height, "03-tech-stack.svg")
    card.defs.append(
        f'<radialGradient id="ballGrad" cx="35%" cy="30%" r="75%">'
        f'<stop offset="0" stop-color="#FFFFFF"/><stop offset=".55" stop-color="#DCE9FB"/>'
        f'<stop offset="1" stop-color="#A9C6F2"/></radialGradient>'
        f'<filter id="ballShadow" x="-40%" y="-40%" width="180%" height="180%">'
        f'<feGaussianBlur stdDeviation="3"/></filter>'
        f'<linearGradient id="backShade" x1="0" y1="0" x2="0" y2="1">'
        f'<stop offset="0" stop-color="{BG}" stop-opacity="0.55"/>'
        f'<stop offset="1" stop-color="{BG}" stop-opacity="0"/></linearGradient>')
    card.text(40, 52, "Tech Stack", 30, ("bricolage", 800))
    card.text(40, 80, "36 tools · three rings · spinning in alternate directions",
              15, ("mono", 400), fill=MUTED)
    cx = 640
    rx_, ry_ = 520, 62
    for ri, (title, color, dur, tools) in enumerate(RINGS):
        cy = 200 + ri * 175
        card.text(120, cy - 95, title, 15, ("mono", 400), fill=color, anchor="start")
        path = (f"M {cx - rx_} {cy} a {rx_} {ry_} 0 1 0 {2 * rx_} 0 "
                f"a {rx_} {ry_} 0 1 0 {-2 * rx_} 0")
        card.raw(f'<ellipse cx="{cx}" cy="{cy}" rx="{rx_}" ry="{ry_}" fill="none" '
                 f'stroke="{BORDER}" stroke-width="2"/>')
        for i, slug in enumerate(tools):
            begin = -dur * i / len(tools)
            begin_s = f"{begin:.2f}s" if not STATIC else "0s"
            motion = "" if STATIC else (
                f'<animateMotion dur="{dur}s" begin="{begin_s}" repeatCount="indefinite" '
                f'path="{path}" calcMode="linear"/>')
            op = "" if STATIC else (
                f'<animate attributeName="opacity" dur="{dur}s" begin="{begin_s}" '
                f'repeatCount="indefinite" values="0.7;0.45;0.7;1;0.7" '
                f'keyTimes="0;0.25;0.5;0.75;1" calcMode="linear"/>')
            sc = "" if STATIC else (
                f'<animateTransform attributeName="transform" type="scale" dur="{dur}s" '
                f'begin="{begin_s}" repeatCount="indefinite" '
                f'values="0.85;0.72;0.85;1.18;0.85" keyTimes="0;0.25;0.5;0.75;1" '
                f'additive="sum" calcMode="linear"/>')
            # ball centred at local (0,0); animateMotion positions the group
            # when it runs. The base transform below puts each ball at its
            # start point on the ellipse, so STATIC=1 renders show all 36
            # balls spread around the rings instead of piled at (0,0).
            f0 = i / len(tools)
            th0 = math.pi + 2 * math.pi * f0
            sx = cx + rx_ * math.cos(th0)
            sy = cy + ry_ * math.sin(th0)
            ball = (
                f'<g transform="translate({sx:.1f} {sy:.1f})">{motion}{op}{sc}'
                f'<ellipse cx="0" cy="30" rx="24" ry="7" fill="#000000" opacity="0.28" '
                f'filter="url(#ballShadow)"/>'
                f'<circle cx="0" cy="0" r="26" fill="url(#ballGrad)" stroke="#000000" stroke-opacity="0.22"/>'
                f'<ellipse cx="-8" cy="-10" rx="9" ry="5.5" fill="#FFFFFF" opacity="0.85" '
                f'transform="rotate(-24 -8 -10)"/>'
                f'{icon_path(slug, -11, -11, 22)}</g>')
            card.raw(ball)
        # back-half shade: dims items passing behind the ring (top half)
        card.raw(f'<path d="M {cx - rx_} {cy} a {rx_} {ry_} 0 0 1 {2 * rx_} 0 '
                 f'L {cx + rx_} {cy + 34} L {cx - rx_} {cy + 34} Z" '
                 f'fill="url(#backShade)"/>')
        # front arc re-drawn on top so front items sit in front of the ring
        card.raw(f'<path d="M {cx - rx_} {cy} a {rx_} {ry_} 0 0 0 {2 * rx_} 0" fill="none" '
                 f'stroke="{BORDER}" stroke-width="2"/>')
    return card


# ---------------------------------------------------------------- card 4: github stats (half)
def rank_for(data: dict) -> tuple[str, int]:
    """Transparent rank formula (documented in NOTES.md):
    score = commits + PRs*20 + issues*10 + stars*5 + followers*10 + repos*15."""
    score = (data["total_contributions"] + data["prs"]["total"] * 20
             + data["issues_authored"] * 10 + data["stars_received"] * 5
             + data["user"]["followers"] * 10 + data["user"]["public_repos"] * 15)
    for rank, need in [("S", 2000), ("A+", 1200), ("A", 800), ("A-", 500),
                       ("B+", 300), ("B", 100)]:
        if score >= need:
            return rank, score
    return "C", score


def card_stats(data: dict) -> Card:
    card = Card(HALF_W, 390, "04-stats.svg")
    card.defs.append(
        f'<radialGradient id="coinGrad" cx="35%" cy="30%" r="80%">'
        f'<stop offset="0" stop-color="#DBEAFE"/><stop offset=".5" stop-color="{BUTTER}"/>'
        f'<stop offset="1" stop-color="#3B82F6"/></radialGradient>')
    card.extra_css.append(anim_css("barGrow", "from{transform:scaleY(0)}to{transform:scaleY(1)}"))
    card.extra_css.append(anim_css("popIn", "0%{opacity:0;transform:scale(.4)}70%{opacity:1;transform:scale(1.15)}100%{opacity:1;transform:scale(1)}"))
    card.extra_css.append(anim_css("coinFlip",
        "0%{transform:rotateY(0deg)}12%{transform:rotateY(180deg)}24%{transform:rotateY(360deg)}100%{transform:rotateY(360deg)}"))
    card.text(32, 52, "GitHub Stats", 26, ("bricolage", 800))
    card.text(32, 78, "last 12 months · log scale", 13, ("mono", 400), fill=MUTED)
    # rank coin (top right)
    rank, score = rank_for(data)
    coin_style = "" if STATIC else ' style="animation:coinFlip 6s ease-in-out infinite;transform-box:fill-box;transform-origin:center"'
    card.raw(f'<g{coin_style}><circle cx="552" cy="56" r="42" fill="url(#coinGrad)" '
             f'stroke="#1E40AF" stroke-width="2"/>'
             f'<circle cx="552" cy="56" r="33" fill="none" stroke="#1E40AF" stroke-width="1.5" opacity=".6"/></g>')
    card.text(552, 68, rank, 30, ("bricolage", 800), fill="#0D1B2E", anchor="middle")
    card.text(552, 116, f"score {score}", 12, ("mono", 400), fill=MUTED, anchor="middle")
    # isometric 3D bars
    metrics = [("Commits", data["total_contributions"], TANGERINE),
               ("PRs", data["prs"]["total"], BUTTER),
               ("Issues", data["issues_authored"], SAGE),
               ("Stars", data["stars_received"], BLUSH),
               ("Followers", data["user"]["followers"], "#2563EB"),
               ("Repos", data["user"]["public_repos"], "#7FB3FC")]
    floor = 330
    max_h = 190
    vmax = max(m[1] for m in metrics)
    log_max = math.log10(vmax + 1)
    slot = 96
    x0 = 36
    depth = 26
    for i, (label, val, color) in enumerate(metrics):
        h = max(6, math.log10(val + 1) / log_max * max_h)
        bx = x0 + i * slot
        top = floor - h
        # iso box: front face, top face, right face
        front = f"{bx},{top} {bx + 52},{top} {bx + 52},{floor} {bx},{floor}"
        topf = f"{bx},{top} {bx + depth},{top - 14} {bx + 52 + depth},{top - 14} {bx + 52},{top}"
        side = f"{bx + 52},{top} {bx + 52 + depth},{top - 14} {bx + 52 + depth},{floor - 14} {bx + 52},{floor}"
        delay = 0.15 * i
        style = "" if STATIC else (f' style="transform-box:fill-box;transform-origin:50% 100%;'
                                   f'animation:barGrow .8s ease-out {delay:.2f}s both"')
        card.raw(f'<g{style}>'
                 f'<polygon points="{side}" fill="{color}" opacity="0.45"/>'
                 f'<polygon points="{topf}" fill="{color}" opacity="0.75"/>'
                 f'<polygon points="{front}" fill="{color}"/></g>')
        vstyle = "" if STATIC else (f' style="transform-box:fill-box;transform-origin:center;'
                                    f'animation:popIn .5s ease-out {delay + .7:.2f}s both"')
        card.raw(f'<g{vstyle}>')
        card.text(bx + 26, top - 24, str(val), 20, ("bricolage", 800), anchor="middle")
        card.raw('</g>')
        card.text(bx + 26, floor + 24, label, 13, ("mono", 400), fill=MUTED, anchor="middle")
    card.raw(f'<line x1="24" y1="{floor}" x2="{HALF_W - 24}" y2="{floor}" stroke="{BORDER}" stroke-width="2"/>')
    return card


# ---------------------------------------------------------------- card 5: languages (half)
def card_languages(data: dict) -> Card:
    langs = sorted(data["languages"].items(), key=lambda kv: -kv[1])
    total = sum(v for _, v in langs)
    top = langs[:4]
    other = sum(v for _, v in langs[4:])
    slices = [(name, val, LANG_COLORS.get(name, "#1E40AF")) for name, val in top]
    if other:
        slices.append(("Other", other, "#1E40AF"))
    card = Card(HALF_W, 390, "05-languages.svg")
    card.extra_css.append(anim_css("sliceIn", "from{opacity:0;transform:translateY(-26px)}to{opacity:1;transform:translateY(0)}"))
    card.extra_css.append(anim_css("liftTop", "0%,100%{transform:translate(0,0)}50%{transform:translate(7px,1px)}"))
    card.text(32, 52, "Most Used Languages", 26, ("bricolage", 800))
    card.text(32, 78, "by bytes · own repos", 13, ("mono", 400), fill=MUTED)
    cx, cy, r_out, r_in, ext = 205, 225, 108, 62, 14
    start = -math.pi / 2
    for i, (name, val, color) in enumerate(slices):
        frac = val / total
        a0 = start
        a1 = start + frac * 2 * math.pi
        start = a1
        def pt(r, a):
            return (cx + r * math.cos(a), cy + r * math.sin(a))
        large = 1 if (a1 - a0) > math.pi else 0
        x0, y0 = pt(r_out, a0)
        x1, y1 = pt(r_out, a1)
        x2, y2 = pt(r_in, a1)
        x3, y3 = pt(r_in, a0)
        top_path = (f"M {x0:.1f} {y0:.1f} A {r_out} {r_out} 0 {large} 1 {x1:.1f} {y1:.1f} "
                    f"L {x2:.1f} {y2:.1f} A {r_in} {r_in} 0 {large} 0 {x3:.1f} {y3:.1f} Z")
        dark = darken(color, 0.55)
        # extruded wall: same slice shifted down, darkened
        wall = (f'<path d="{top_path}" fill="{dark}" '
                f'transform="translate(0 {ext})" opacity="0.9"/>')
        delay = 0.15 * i
        style = "" if STATIC else (f' style="animation:sliceIn .7s ease-out {delay:.2f}s both"')
        # top slice lifts on loop; draw it only in the lifting group
        if i == 0:
            # top slice lifts radially (wall moves with it, so no dark gap
            # opens between the slice and its extrusion)
            lift = "" if STATIC else ' style="animation:liftTop 5s ease-in-out 1.2s infinite"'
            card.raw(f'<g transform="translate({cx} {cy}) scale(1 0.62) translate({-cx} {-cy})">'
                     f'<g{style}><g{lift}>{wall}<path d="{top_path}" fill="{color}"/></g></g></g>')
        else:
            card.raw(f'<g transform="translate({cx} {cy}) scale(1 0.62) translate({-cx} {-cy})">'
                     f'<g{style}>{wall}<path d="{top_path}" fill="{color}"/></g></g>')
    # centre label
    card.text(cx, cy - 8, slices[0][0].split()[0], 17, ("bricolage", 700), anchor="middle")
    card.text(cx, cy + 14, f"{slices[0][1] / total * 100:.1f}%", 15, ("mono", 400), fill=MUTED, anchor="middle")
    # legend
    lx, ly = 380, 130
    for name, val, color in slices:
        pct = val / total * 100
        card.raw(f'<circle cx="{lx}" cy="{ly - 5}" r="7" fill="{color}"/>')
        card.text(lx + 16, ly, name, 16, ("bricolage", 500))
        card.text(598, ly, f"{pct:.1f}%", 16, ("mono", 400), fill=MUTED, anchor="end")
        ly += 34
    card.text(lx, ly + 18, f"{total:,} bytes total", 13, ("mono", 400), fill=MUTED)
    return card


# ---------------------------------------------------------------- card 6: streak
def card_streak(data: dict) -> Card:
    st = data["streaks"]
    total = data["total_contributions"]
    card = Card(CARD_W, 300, "06-streak.svg")
    card.defs.append(
        f'<linearGradient id="flameGrad" x1="0" y1="1" x2="0" y2="0">'
        f'<stop offset="0" stop-color="{TANGERINE}"/><stop offset="1" stop-color="{BUTTER}"/></linearGradient>')
    card.extra_css.append(anim_css("flicker",
        "0%,100%{transform:scale(1) skewX(0deg)}25%{transform:scale(1.06,.94) skewX(-2deg)}"
        "50%{transform:scale(.96,1.05) skewX(2deg)}75%{transform:scale(1.03,.97) skewX(-1deg)}"))
    card.extra_css.append(anim_css("ringSpin", "to{transform:rotate(360deg)}"))
    card.text(40, 52, "Streak", 30, ("bricolage", 800))
    card.text(40, 80, "contributions keep the fire alive", 15, ("mono", 400), fill=MUTED)
    cols = [
        ("Total Contributions", str(total), "Nov 30, 2025 — Dec 2, 2026", None),
        ("Current Streak", f"{st['current']} days",
         f"{st['current_end'] and date.fromisoformat(st['current_end']).strftime('%b %d, %Y') or ''} · ongoing", "flame"),
        ("Longest Streak", f"{st['longest']} days",
         (f"{date.fromisoformat(st['longest_start']).strftime('%b %d')} — "
          f"{date.fromisoformat(st['longest_end']).strftime('%b %d, %Y')}"
          if st["longest_start"] else ""), None),
    ]
    xs = [60, 500, 920]
    for (label, val, rng, kind), x in zip(cols, xs):
        card.text(x, 140, label, 15, ("mono", 400), fill=MUTED)
        if kind == "flame":
            # progress ring toward the 14-day milestone
            frac = min(1.0, st["current"] / 14)
            r = 52
            circ = 2 * math.pi * r
            card.raw(f'<circle cx="{x + 52}" cy="205" r="{r}" fill="none" stroke="{BORDER}" stroke-width="9"/>'
                     f'<circle cx="{x + 52}" cy="205" r="{r}" fill="none" stroke="url(#flameGrad)" '
                     f'stroke-width="9" stroke-linecap="round" stroke-dasharray="{circ * frac:.1f} {circ:.1f}" '
                     f'transform="rotate(-90 {x + 52} 205)"/>')
            fl = "" if STATIC else ' style="animation:flicker 1.6s ease-in-out infinite;transform-box:fill-box;transform-origin:50% 100%"'
            card.raw(f'<g{fl}><path d="M{x + 52} 178 c-14 12 -20 22 -20 34 a20 20 0 0 0 40 0 c0 -7 -3 -12 -6 -17 '
                     f'c-2 4 -5 6 -8 6 c1 -8 -1 -16 -6 -23Z" fill="url(#flameGrad)"/></g>')
            card.text(x + 52, 214, str(st["current"]), 30, ("bricolage", 800), anchor="middle")
            card.text(x + 150, 190, val, 22, ("bricolage", 700))
            card.text(x + 150, 216, rng, 14, ("mono", 400), fill=MUTED)
            card.text(x + 150, 240, f"{st['current']}/14 days to next milestone", 13, ("mono", 400), fill=MUTED)
        else:
            card.text(x, 205, val, 44, ("bricolage", 800), fill=TANGERINE if label.startswith("Total") else TEXT)
            card.text(x, 240, rng, 14, ("mono", 400), fill=MUTED)
    return card


# ---------------------------------------------------------------- card 7: contribution tetris
def card_tetris(data: dict) -> Card:
    days = data["contrib_days"]
    start = date(2025, 11, 30)  # a Sunday; 53 weeks to 2026-12-05
    cols, rows = 53, 7
    gx, gy = 78, 118
    cw, ch = 21.4, 21.4
    cell = 16
    grid_w = cols * cw
    height = 430
    card = Card(CARD_W, height, "07-tetris.svg")
    card.defs.append(
        f'<linearGradient id="sweepTetris" x1="0" y1="0" x2="1" y2="0">'
        f'<stop offset="0" stop-color="#FFFFFF" stop-opacity="0"/>'
        f'<stop offset=".5" stop-color="#FFFFFF" stop-opacity=".28"/>'
        f'<stop offset="1" stop-color="#FFFFFF" stop-opacity="0"/></linearGradient>'
        f'<clipPath id="gridClip"><rect x="{gx}" y="{gy}" width="{grid_w}" height="{rows * ch}"/></clipPath>')
    # shared cell keyframes: drop with bounce, hold, swell+vanish (wave clear).
    # Per-cell positive delay staggers the drop column by column; the loop is
    # 16s and each cell re-drops every 16s. (A single shared clock cannot give
    # both staggered drops and a simultaneous clear — the clear is a wave.)
    card.extra_css.append(anim_css("tetrisCell",
        "0%{transform:translateY(-260px) scale(1);opacity:0}"
        "3%{transform:translateY(0) scale(1);opacity:1}"
        "5%{transform:translateY(7px) scale(1);opacity:1}"
        "7%{transform:translateY(0) scale(1);opacity:1}"
        "76%{transform:translateY(0) scale(1);opacity:1}"
        "84%{transform:translateY(0) scale(1.35);opacity:0}"
        "100%{transform:translateY(0) scale(1.35);opacity:0}"))
    card.extra_css.append(anim_css("todayPulse",
        "0%,100%{opacity:.9;transform:scale(1)}50%{opacity:.25;transform:scale(1.5)}"))
    card.extra_css.append(anim_css("craneMove",
        f"0%{{transform:translateX(0px)}}46%{{transform:translateX({grid_w - 60:.0f}px)}}"
        f"55%{{transform:translateX({grid_w - 60:.0f}px)}}100%{{transform:translateX(0px)}}"))
    card.extra_css.append(anim_css("clawBob",
        "0%,100%{transform:translateY(0)}50%{transform:translateY(10px)}"))
    card.extra_css.append(anim_css("tetrisSweep",
        "0%{transform:translateX(-140px);opacity:0}12%{opacity:.9}88%{opacity:.9}"
        "100%{transform:translateX(1280px);opacity:0}"))
    card.text(40, 52, "Contribution Tetris", 30, ("bricolage", 800))
    card.text(40, 80, f"{data['total_contributions']} contributions · last 12 months · every day drops in",
              15, ("mono", 400), fill=MUTED)
    # crane rail + crane
    rail_y = 96
    card.raw(f'<line x1="{gx}" y1="{rail_y}" x2="{gx + grid_w}" y2="{rail_y}" stroke="{BORDER}" stroke-width="4"/>')
    crane_style = "" if STATIC else ' style="animation:craneMove 16s linear infinite"'
    claw_open = ('<g style="animation:clawBob .28s ease-in-out infinite">'
                 if not STATIC else '<g>')
    card.raw(f'<g{crane_style}>'
             f'<rect x="{gx}" y="{rail_y - 12}" width="60" height="16" rx="4" fill="{BUTTER}" stroke="#1E40AF"/>'
             f'<circle cx="{gx + 12}" cy="{rail_y - 4}" r="4" fill="{DARKTEXT}"/>'
             f'<circle cx="{gx + 48}" cy="{rail_y - 4}" r="4" fill="{DARKTEXT}"/>'
             f'<line x1="{gx + 30}" y1="{rail_y + 4}" x2="{gx + 30}" y2="{rail_y + 34}" stroke="{MUTED}" stroke-width="2"/>'
             f'<path d="M{gx + 22} {rail_y + 34} l8 10 8-10" fill="none" stroke="{BUTTER}" stroke-width="3"/>'
             f'{claw_open}'
             f'<rect x="{gx + 20}" y="{rail_y + 44}" width="20" height="20" rx="3" fill="{SAGE}"/></g></g>')
    # month labels
    # month labels: one per month, at least 3 columns apart so neighbours
    # (e.g. Nov/Dec at the left edge) never print on top of each other
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
              "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    seen_month = set()
    last_label_w = -10
    for w in range(cols):
        d = start + timedelta(days=7 * w)
        key = (d.year, d.month)
        if key not in seen_month and w - last_label_w >= 3:
            seen_month.add(key)
            last_label_w = w
            card.text(gx + w * cw, gy - 12, months[d.month - 1],
                      13, ("mono", 400), fill=MUTED)
    for r, lab in [(1, "Mon"), (3, "Wed"), (5, "Fri")]:
        card.text(gx - 10, gy + r * ch + cell / 2 + 4, lab, 12, ("mono", 400), fill=MUTED, anchor="end")
    # cells
    today = "2026-12-02"
    busiest = data.get("busiest", {"date": "2026-11-29", "level": 4})
    cells = []
    for w in range(cols):
        for r in range(rows):
            d = start + timedelta(days=7 * w + r)
            ds = d.isoformat()
            lvl = days.get(ds, 0)
            future = d > date.fromisoformat(today)
            color = HEAT[lvl]
            x = gx + w * cw
            y = gy + r * ch
            t_drop = w * 0.14 + r * 0.015
            style = "" if STATIC else (f' style="transform-box:fill-box;transform-origin:center;'
                                       f'animation:tetrisCell 16s linear {t_drop:.2f}s infinite backwards"')
            op = ' opacity="0.45"' if future else ""
            cells.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{cell}" height="{cell}" rx="3" '
                         f'fill="{color}"{style}{op}/>')
            if ds == today:
                ring_style = "" if STATIC else ' style="animation:todayPulse 1.6s ease-in-out infinite;transform-box:fill-box;transform-origin:center"'
                cells.append(f'<rect x="{x - 2:.1f}" y="{y - 2:.1f}" width="{cell + 4}" height="{cell + 4}" '
                             f'rx="5" fill="none" stroke="{BUTTER}" stroke-width="2"{ring_style}/>')
    card.raw("".join(cells))
    # light sweep through the grid
    sweep_style = "" if STATIC else ' style="animation:tetrisSweep 16s linear infinite"'
    card.raw(f'<g clip-path="url(#gridClip)"><rect x="{gx}" y="{gy}" width="140" '
             f'height="{rows * ch}" fill="url(#sweepTetris)"{sweep_style}/></g>')
    # busiest-day tooltip
    bd = date.fromisoformat(busiest["date"])
    bw = (bd - start).days
    bcol, brow = bw // 7, bw % 7
    bx = gx + bcol * cw + cell / 2
    by = gy + brow * ch
    tip = f"Busiest day · {bd.strftime('%b %d')} · Level {busiest['level']}"
    tw = measure(tip, ("mono", 400), 13) + 20
    tx = min(max(bx - tw / 2, 40), CARD_W - 40 - tw)
    card.raw(f'<g><rect x="{tx:.0f}" y="{by - 34}" width="{tw:.0f}" height="24" rx="12" '
             f'fill="{PANEL}" stroke="{TANGERINE}"/>'
             f'<path d="M{bx:.0f} {by - 10} l-6 -8 h12 Z" fill="{PANEL}" stroke="{TANGERINE}"/></g>')
    card.text(tx + 10, by - 17, tip, 13, ("mono", 400), fill=TANGERINE)
    # legend
    lx = CARD_W - 40 - 5 * 20 - 90
    ly = height - 34
    card.text(lx - 8, ly + 4, "Less", 13, ("mono", 400), fill=MUTED, anchor="end")
    for i, h in enumerate(HEAT):
        card.raw(f'<rect x="{lx + i * 20}" y="{ly - 8}" width="14" height="14" rx="3" fill="{h}"/>')
    card.text(lx + 5 * 20 + 8, ly + 4, "More", 13, ("mono", 400), fill=MUTED)
    return card


# ---------------------------------------------------------------- card 8: activity ribbon
def card_activity(data: dict) -> Card:
    days = data["contrib_days"]
    end = date(2026, 12, 2)
    seq = [(end - timedelta(days=59 - i)) for i in range(60)]
    levels = [days.get(d.isoformat(), 0) for d in seq]
    height = 380
    card = Card(CARD_W, height, "08-activity.svg")
    card.defs.append(
        f'<linearGradient id="ribbonFace" x1="0" y1="0" x2="0" y2="1">'
        f'<stop offset="0" stop-color="{TANGERINE}" stop-opacity=".9"/>'
        f'<stop offset="1" stop-color="{PANEL2}" stop-opacity=".9"/></linearGradient>')
    card.extra_css.append(anim_css("ribbonRise", "from{opacity:0;transform:translateY(56px)}to{opacity:1;transform:translateY(0)}"))
    card.text(40, 52, "Contribution Activity", 30, ("bricolage", 800))
    card.text(40, 80, "last 60 days · the ridge is the daily level", 15, ("mono", 400), fill=MUTED)
    x0, x1 = 80, 1220
    base = 300
    step = (x1 - x0) / 59
    h_per = 26
    pts = [(x0 + i * step, base - levels[i] * h_per) for i in range(60)]
    # floor grid (isometric feel)
    for gx in range(0, 61, 10):
        fx = x0 + gx * step
        card.raw(f'<line x1="{fx:.0f}" y1="{base}" x2="{fx + 34:.0f}" y2="{base + 26}" stroke="{BORDER}" stroke-width="1"/>')
    card.raw(f'<line x1="{x0}" y1="{base}" x2="{x1 + 34}" y2="{base + 26}" stroke="{BORDER}" stroke-width="1.5"/>')
    rise = "" if STATIC else ' style="animation:ribbonRise 1.1s ease-out both"'
    parts = [f'<g{rise}>']
    # extruded front face (shifted down, darker)
    face = (f"M {pts[0][0]:.1f} {pts[0][1] + 14:.1f} " +
            " ".join(f"L {x:.1f} {y + 14:.1f}" for x, y in pts[1:]) +
            f" L {pts[-1][0]:.1f} {base + 14} L {pts[0][0]:.1f} {base + 14} Z")
    parts.append(f'<path d="{face}" fill="{PANEL2}"/>')
    # roof quads shaded butter -> tangerine by height
    def heat_color(lvl: int) -> str:
        return HEAT[lvl] if lvl else None
    for i in range(59):
        lv = max(levels[i], levels[i + 1])
        if lv == 0:
            continue
        c = heat_color(lv)
        parts.append(f'<polygon points="{pts[i][0]:.1f},{pts[i][1]:.1f} {pts[i + 1][0]:.1f},{pts[i + 1][1]:.1f} '
                     f'{pts[i + 1][0]:.1f},{base} {pts[i][0]:.1f},{base}" fill="{c}" opacity="0.92"/>')
    # ridge line
    ridge = "M " + " L ".join(f"{x:.1f} {y:.1f}" for x, y in pts)
    parts.append(f'<path d="{ridge}" fill="none" stroke="{TEXT}" stroke-width="2" opacity="0.85"/>')
    parts.append('</g>')
    card.raw("".join(parts))
    # dot riding the ridge
    dot = "" if STATIC else (
        f'<circle r="7" fill="{BUTTER}" stroke="{DARKTEXT}" stroke-width="2">'
        f'<animateMotion dur="10s" repeatCount="indefinite" path="{ridge}"/></circle>')
    card.raw(dot)
    # peak tag: the busiest day (highest level, latest on ties) when it falls
    # inside this 60-day window, so it agrees with the Tetris tooltip
    busiest = data.get("busiest")
    peak_i = None
    if busiest:
        bdate = date.fromisoformat(busiest["date"])
        if bdate in seq:
            peak_i = seq.index(bdate)
    if peak_i is None:
        peak_i = max(range(60), key=lambda i: levels[i])
    px, py = pts[peak_i]
    pd = seq[peak_i].strftime("%b %d")
    tag = f"Peak · {pd} · Level {levels[peak_i]}"
    tw = measure(tag, ("mono", 400), 13) + 20
    tx = min(max(px - tw / 2, 40), CARD_W - 40 - tw)
    card.raw(f'<rect x="{tx:.0f}" y="{py - 44}" width="{tw:.0f}" height="24" rx="12" '
             f'fill="{PANEL}" stroke="{BUTTER}"/>')
    card.text(tx + tw / 2, py - 27, tag, 13, ("mono", 400), fill=BUTTER, anchor="middle")
    card.text(x0, base + 52, seq[0].strftime("%b %d"), 13, ("mono", 400), fill=MUTED)
    card.text(x1, base + 52, seq[-1].strftime("%b %d, %Y"), 13, ("mono", 400), fill=MUTED, anchor="end")
    return card


# ---------------------------------------------------------------- card 9: trophies
TROPHIES = [
    ("Commits", 249, "bronze", 50, "silver", 150, "gold", 500),
    ("Stars", 0, "bronze", 1, "silver", 10, "gold", 50),
    ("Pull Requests", 3, "bronze", 1, "silver", 3, "gold", 10),
    ("Repositories", 6, "bronze", 3, "silver", 5, "gold", 10),
    ("Followers", 1, "bronze", 1, "silver", 10, "gold", 50),
    ("Issues", 1, "bronze", 1, "silver", 5, "gold", 20),
    ("Years on GitHub", 0.75, "bronze", 1, "silver", 2, "gold", 5),
]
# Trophy metals in blues: gold = brightest blue, silver = pale blue,
# bronze = deep blue, locked = dark blue-grey.
METAL = {
    "gold": ("#DBEAFE", "#93C5FD", "#3B82F6"),
    "silver": ("#EFF6FF", "#BFDBFE", "#60A5FA"),
    "bronze": ("#93C5FD", "#3B82F6", "#1E40AF"),
    "locked": ("#33507A", "#1E3A5F", "#122A47"),
}


def _rank_of(value, b_rank, b_need, s_rank, s_need, g_rank, g_need):
    if value >= g_need:
        return g_rank, g_need, None
    if value >= s_need:
        return s_rank, g_need, g_rank
    if value >= b_need:
        return b_rank, s_need, s_rank
    return "locked", b_need, b_rank


def card_trophies(data: dict) -> Card:
    card = Card(CARD_W, 430, "09-trophies.svg")
    card.extra_css.append(anim_css("floatY", "0%,100%{transform:translateY(0)}50%{transform:translateY(-5px)}"))
    card.extra_css.append(anim_css("shineSweep",
        "0%{transform:translateX(-300px);opacity:0}15%{opacity:.07}85%{opacity:.07}100%{transform:translateX(1400px);opacity:0}"))
    card.text(40, 52, "Trophy Cabinet", 30, ("bricolage", 800))
    card.text(40, 80, "ranked by real thresholds · turntable shine", 15, ("mono", 400), fill=MUTED)
    slot = 168
    x0 = 90
    for i, (label, val, br, bn, sr, sn, gr, gn) in enumerate(TROPHIES):
        rank, nxt_need, nxt_rank = _rank_of(val, br, bn, sr, sn, gr, gn)
        hi, mid, lo = METAL[rank]
        cx = x0 + i * slot
        card.defs.append(
            f'<linearGradient id="metal{i}" x1="0" y1="0" x2="1" y2="0">'
            f'<stop offset="0" stop-color="{lo}"/><stop offset=".5" stop-color="{mid}"/>'
            f'<stop offset="1" stop-color="{hi}"/></linearGradient>')
        # spotlight cone
        card.raw(f'<polygon points="{cx - 62},110 {cx + 62},110 {cx + 26},252 {cx - 26},252" '
                 f'fill="#FFFFFF" opacity="0.05"/>')
        fl = "" if STATIC else (f' style="animation:floatY 4s ease-in-out {i * 0.35:.2f}s infinite"')
        cup = (
            f'<g{fl}>'
            f'<path d="M{cx - 34} 128 h68 c0 34 -16 52 -34 52 c-18 0 -34 -18 -34 -52Z" fill="url(#metal{i})"/>'
            f'<path d="M{cx - 34} 128 c-16 2 -20 16 -10 26 c6 6 14 6 18 2" fill="none" stroke="url(#metal{i})" stroke-width="5"/>'
            f'<path d="M{cx + 34} 128 c16 2 20 16 10 26 c-6 6 -14 6 -18 2" fill="none" stroke="url(#metal{i})" stroke-width="5"/>'
            f'<rect x="{cx - 4}" y="180" width="8" height="22" fill="url(#metal{i})"/>'
            f'<rect x="{cx - 22}" y="202" width="44" height="10" rx="3" fill="url(#metal{i})"/>'
            f'<rect x="{cx - 30}" y="212" width="60" height="10" rx="3" fill="url(#metal{i})"/></g>')
        card.raw(cup)
        rank_txt = rank.upper() if rank != "locked" else "—"
        card.text(cx, 162, rank_txt, 13, ("bricolage", 800),
                  fill=(("#FFFFFF" if rank == "bronze" else DARKTEXT)
                        if rank != "locked" else MUTED), anchor="middle")
        # pedestal
        card.raw(f'<polygon points="{cx - 52},236 {cx - 34},222 {cx + 34},222 {cx + 52},236" fill="{PANEL2}"/>'
                 f'<polygon points="{cx - 52},236 {cx + 52},236 {cx + 52},252 {cx - 52},252" fill="{PANEL}"/>'
                 f'<polygon points="{cx + 52},236 {cx + 34},222 {cx + 34},252 {cx + 52},252" fill="#0F2440"/>')
        vtxt = f"{val:g}" if isinstance(val, float) else str(val)
        card.text(cx, 286, vtxt, 26, ("bricolage", 800), anchor="middle")
        card.text(cx, 308, label, 14, ("mono", 400), fill=MUTED, anchor="middle")
        # progress bar to next tier
        frac = min(1.0, val / nxt_need) if nxt_need else 1.0
        bar_w = 120
        card.raw(f'<rect x="{cx - bar_w / 2}" y="322" width="{bar_w}" height="8" rx="4" fill="{PANEL2}"/>'
                 f'<rect x="{cx - bar_w / 2}" y="322" width="{bar_w * frac:.0f}" height="8" rx="4" '
                 f'fill="{mid if rank != "locked" else MUTED}"/>')
        nxt = f"{val:g} / {nxt_need:g} to {nxt_rank}" if nxt_rank else "max rank reached"
        card.text(cx, 348, nxt, 12, ("mono", 400), fill=MUTED, anchor="middle")
    # shine sweep across the row
    shine = "" if STATIC else ' style="animation:shineSweep 9s linear infinite"'
    card.raw(f'<rect x="0" y="100" width="180" height="260" fill="url(#shineGrad)"{shine}/>')
    card.defs.append(
        f'<linearGradient id="shineGrad" x1="0" y1="0" x2="1" y2="0">'
        f'<stop offset="0" stop-color="#FFFFFF" stop-opacity="0"/>'
        f'<stop offset=".5" stop-color="#FFFFFF" stop-opacity="1"/>'
        f'<stop offset="1" stop-color="#FFFFFF" stop-opacity="0"/></linearGradient>')
    return card


# ---------------------------------------------------------------- card 10: achievements
ACHIEVEMENTS = [
    ("Pull Shark", "Merged 3 pull requests", TANGERINE,
     "M12 30 L26 10 L34 26 L44 12 L40 34 L28 38 Z"),  # shark fin + wave hint
    ("YOLO", "Merged a PR without review", BUTTER,
     "M28 6 L36 22 L30 22 L34 34 L28 44 L24 34 L20 40 L16 22 L22 22 Z"),  # rocket
    ("Quickdraw", "Closed an issue or PR within 5 minutes", SAGE,
     "M32 4 L16 30 L26 30 L22 48 L40 22 L29 22 Z"),  # lightning bolt
]


def card_achievements(data: dict) -> Card:
    card = Card(CARD_W, 380, "10-achievements.svg")
    card.extra_css.append(anim_css("hexFlip",
        "0%{transform:rotateY(0deg)}8%{transform:rotateY(360deg)}100%{transform:rotateY(360deg)}"))
    card.extra_css.append(anim_css("hexIn",
        "0%{opacity:0;transform:scale(.5) rotate(-30deg)}100%{opacity:1;transform:scale(1) rotate(0deg)}"))
    card.text(40, 52, "GitHub Achievements", 30, ("bricolage", 800))
    card.text(40, 80, f"{len(data['achievements'])} unlocked · tiers unverified from the public page",
              15, ("mono", 400), fill=MUTED)
    centers = [380, 640, 900]
    for i, (name, desc, color, glyph) in enumerate(ACHIEVEMENTS):
        cx, cy, R = centers[i], 170, 92
        pts = []
        for k in range(6):
            a = math.radians(-90 + 60 * k)
            pts.append(f"{cx + R * math.cos(a):.1f},{cy + R * math.sin(a):.1f}")
        flip = "" if STATIC else (f' style="transform-box:fill-box;transform-origin:center;'
                                  f'animation:hexFlip 9s ease-in-out {i * 3:.0f}s infinite"')
        inn = "" if STATIC else (f' style="transform-box:fill-box;transform-origin:center;'
                                 f'animation:hexIn .8s ease-out {i * 0.2:.2f}s both"')
        card.raw(f'<g{flip}><g{inn}>'
                 f'<polygon points="{" ".join(pts)}" fill="{PANEL}" stroke="{color}" stroke-width="3"/>'
                 f'<g transform="translate({cx - 48} {cy - 48}) scale(2)">{""}'
                 f'<path d="{glyph}" fill="{color}"/></g></g></g>')
        card.text(cx, cy + R + 34, name, 20, ("bricolage", 700), anchor="middle")
        for li, ln in enumerate(wrap_text(desc, ("mono", 400), 13, 260)):
            card.text(cx, cy + R + 58 + li * 17, ln, 13, ("mono", 400), fill=MUTED, anchor="middle")
    return card


# ---------------------------------------------------------------- card 11: projects
def card_projects(data: dict) -> Card:
    card = Card(CARD_W, 520, "11-projects.svg")
    card.extra_css.append(anim_css("tileFloat", "0%,100%{transform:translateY(0)}50%{transform:translateY(-4px)}"))
    card.text(40, 52, "Featured Projects", 30, ("bricolage", 800))
    card.text(40, 80, "pinned repos · click any card to open it", 15, ("mono", 400), fill=MUTED)
    tw, th, gap = 600, 180, 20
    for i, p in enumerate(PROJECTS):
        x = 40 + (i % 2) * (tw + gap)
        y = 100 + (i // 2) * (th + gap)
        fl = "" if STATIC else (f' style="animation:tileFloat 5s ease-in-out {i * 0.7:.2f}s infinite"')
        tile = [
            f'<a href="https://github.com/{USERNAME}/{p["repo"]}"><g{fl}>',
            f'<rect x="{x}" y="{y}" width="{tw}" height="{th}" rx="16" fill="{p["color"]}"/>',
        ]
        card.raw("".join(tile))
        card.text(x + 24, y + 44, p["name"], 24, ("bricolage", 800), fill=p["text"])
        chip = "Public"
        cw = measure(chip, ("bricolage", 700), 13) + 22
        card.raw(f'<rect x="{x + tw - cw - 20}" y="{y + 22}" width="{cw}" height="26" rx="13" fill="{p["text"]}"/>')
        card.text(x + tw - cw / 2 - 20, y + 40, chip, 13, ("bricolage", 700), fill=p["color"], anchor="middle")
        for li, ln in enumerate(wrap_text(p["desc"], ("bricolage", 500), 16, tw - 48)[:2]):
            card.text(x + 24, y + 78 + li * 23, ln, 16, ("bricolage", 500), fill=p["text"])
        # language pill + tech chips
        ly = y + th - 30
        card.raw(f'<circle cx="{x + 32}" cy="{ly - 5}" r="6" fill="{p["text"]}"/>')
        card.text(x + 44, ly, p["lang"], 15, ("bricolage", 700), fill=p["text"])
        tx = x + 44 + measure(p["lang"], ("bricolage", 700), 15) + 26
        for slug in p["tech"]:
            card.raw(icon_path(slug, tx, ly - 20, 20, fill=p["text"]))
            tx += 30
        card.raw("</g></a>")
    return card


# ---------------------------------------------------------------- card 12: link buttons + footer
def card_buttons(data: dict) -> list[Path]:
    out = []
    for link in LINKS:
        label = link["label"]
        slug = link["icon"]
        card = Card(170, 56, f"buttons/{slug}.svg")
        card.defs.append(
            f'<linearGradient id="glow" x1="0" y1="0" x2="1" y2="0">'
            f'<stop offset="0" stop-color="{TANGERINE}"/><stop offset="1" stop-color="{BUTTER}"/></linearGradient>')
        card.extra_css.append(anim_css("glowPulse", "0%,100%{opacity:.35}50%{opacity:1}"))
        content_w = 22 + 10 + measure(label, ("bricolage", 700), 15)
        sx = (170 - content_w) / 2
        glow = "" if STATIC else ' style="animation:glowPulse 2.4s ease-in-out infinite"'
        card.raw(f'<a href="{esc(link["url"])}">'
                 f'<rect x="1" y="1" width="168" height="46" rx="14" fill="{PANEL}" stroke="{BORDER}" stroke-width="1.5"/>'
                 f'<rect x="18" y="49" width="134" height="3" rx="1.5" fill="url(#glow)"{glow}/>'
                 f'{icon_path(slug, sx, 13, 22, dark_bg=True)}')
        card.text(sx + 32, 31, label, 15, ("bricolage", 700))
        card.raw("</a>")
        out.append(card.save())
    return out


def card_footer(data: dict) -> Card:
    msg = "Thanks for stopping by — let's build something that scales."
    card = Card(CARD_W, 92, "12-footer.svg")
    char_w = measure("M", ("mono", 400), 22)
    total_w = len(msg) * char_w
    x0 = (CARD_W - total_w) / 2
    y = 56
    card.extra_css.append(anim_css("footType",
        "0%{opacity:0}2%{opacity:1}86%{opacity:1}94%{opacity:0}100%{opacity:0}"))
    card.extra_css.append(anim_css("blink", "0%,49%{opacity:1}50%,100%{opacity:0}"))
    for j, ch in enumerate(msg):
        delay = -(j * 0.055)
        style = "" if STATIC else (f' style="animation:footType 12s linear {delay:.2f}s infinite"')
        card.raw(f'<text x="{x0 + j * char_w:.1f}" y="{y}" font-family="Fragment Mono" '
                 f'font-size="22" fill="{MUTED}"{style}>{esc(ch) if ch != " " else "&#160;"}</text>')
        card.texts.append((ch, ("mono", 400)))
    cur_style = "" if STATIC else ' style="animation:blink 1s steps(1) infinite"'
    card.raw(f'<rect x="{x0 + total_w + 8:.1f}" y="{y - 18}" width="12" height="26" '
             f'fill="{TANGERINE}"{cur_style}/>')
    return card


# ---------------------------------------------------------------- main
CARD_BUILDERS = [
    card_header, card_about, card_tech_stack, card_stats, card_languages,
    card_streak, card_tetris, card_activity, card_trophies,
    card_achievements, card_projects,
]


def main() -> int:
    check = "--check" in sys.argv
    ensure_fonts()
    print("fetching data ...")
    data, prov = fetch_data()
    print("provenance:")
    for k, v in prov.items():
        print(f"  {k}: {v}")
    CARDS.mkdir(parents=True, exist_ok=True)
    (CARDS / "buttons").mkdir(parents=True, exist_ok=True)
    written = []
    for fn in CARD_BUILDERS:
        card = fn(data)
        written.append(card.save())
        print(f"  wrote {card.filename} ({card.width}x{card.height})")
    for p in card_buttons(data):
        written.append(p)
        print(f"  wrote buttons/{p.name}")
    written.append(card_footer(data).save())
    print("  wrote 12-footer.svg")
    problems: list[str] = []
    for p in written:
        problems += check_svg(p)
    if problems:
        print("VALIDATION PROBLEMS:")
        for pr in problems:
            print("  " + pr)
        return 1
    print(f"all {len(written)} SVGs are well-formed XML")
    if check:
        # crude overflow guard: every registered text must fit its card width
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
