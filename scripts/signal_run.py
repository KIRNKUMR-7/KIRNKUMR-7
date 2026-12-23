#!/usr/bin/env python3
"""
signal_run.py - an animated "flight" over your real contribution grid. Stdlib only.

    python scripts/signal_run.py --user KIRNKUMR-7 -o assets/signal-run.svg

A small ship, with your avatar in the cockpit, flies across the last year of
your contribution calendar and eats every day that has activity. Each bite adds
that day's contributions to the score, so it lands on the year's total, which is
also the hi-score. Below the grid: four stat tiles and your top languages as
"power-ups".

Data:
  * With $GITHUB_TOKEN (or $GH_TOKEN) the calendar comes from the GraphQL API.
  * Without one it falls back to the public github.com/users/<u>/contributions
    page, so it also runs on your own machine with no setup.

Animation is SMIL inside the SVG, which GitHub renders in an <img> tag. The
avatar is embedded as a data: URI because GitHub's image proxy blocks any
external fetch from inside an SVG.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import html
import math
import os
import re
import sys
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cards import LANG_COLOR, UA, esc, graphql, repo_total, rest  # noqa: E402

# --------------------------------------------------------------------------- #
# palette
# --------------------------------------------------------------------------- #

BG = "#070b12"
PANEL = "#0b111b"
BORDER = "#1b2636"
CELL = "#141c29"
LEVELS = ["#141c29", "#0e4429", "#006d32", "#26a641", "#39d353"]
CYAN = "#22d3ee"
AMBER = "#facc15"
TEXT = "#e6edf3"
MUTED = "#6b7a90"
MONO = "ui-monospace,SFMono-Regular,Menlo,Consolas,'Liberation Mono',monospace"

LANG_ABBR = {
    "JavaScript": "JS", "TypeScript": "TS", "Python": "PY", "HTML": "<>",
    "CSS": "#", "C++": "C+", "C": "C", "Java": "JV", "Go": "GO", "Rust": "RS",
    "Shell": "$_", "Jupyter Notebook": "NB", "Vue": "V", "PHP": "PH",
    "Ruby": "RB", "SCSS": "SC", "Svelte": "SV", "Dart": "DT", "Kotlin": "KT",
}

# --------------------------------------------------------------------------- #
# data
# --------------------------------------------------------------------------- #

CAL_QUERY = """
query($login:String!){
  user(login:$login){
    contributionsCollection{
      contributionCalendar{
        totalContributions
        weeks{ contributionDays{ date contributionCount contributionLevel weekday } }
      }
    }
  }
}
"""

LEVEL_NAMES = {"NONE": 0, "FIRST_QUARTILE": 1, "SECOND_QUARTILE": 2,
               "THIRD_QUARTILE": 3, "FOURTH_QUARTILE": 4}


def calendar_graphql(user, token):
    data = graphql(CAL_QUERY, {"login": user}, token)
    if data.get("errors"):
        raise RuntimeError(data["errors"][0].get("message"))
    weeks = data["data"]["user"]["contributionsCollection"]["contributionCalendar"]["weeks"]
    days = []
    for wi, w in enumerate(weeks):
        for d in w["contributionDays"]:
            days.append({"date": d["date"], "col": wi, "row": d["weekday"],
                         "count": d["contributionCount"],
                         "level": LEVEL_NAMES.get(d["contributionLevel"], 0)})
    return days


def calendar_public(user):
    """Scrape the public contributions fragment that github.com itself loads."""
    req = urllib.request.Request(f"https://github.com/users/{user}/contributions",
                                 headers=dict(UA))
    with urllib.request.urlopen(req, timeout=30) as r:
        page = r.read().decode()

    counts = {}
    for m in re.finditer(r'<tool-tip[^>]*for="([^"]+)"[^>]*>([^<]*)</tool-tip>', page):
        n = re.match(r"\s*(\d[\d,]*)", html.unescape(m.group(2)))
        counts[m.group(1)] = int(n.group(1).replace(",", "")) if n else 0

    days = []
    for m in re.finditer(r"<td\b[^>]*ContributionCalendar-day[^>]*>", page):
        tag = m.group(0)
        attr = dict(re.findall(r'([\w-]+)="([^"]*)"', tag))
        if "data-date" not in attr:
            continue
        cid = re.match(r"contribution-day-component-(\d+)-(\d+)", attr.get("id", ""))
        if not cid:
            continue
        level = int(attr.get("data-level", 0))
        days.append({"date": attr["data-date"], "row": int(cid.group(1)),
                     "col": int(cid.group(2)), "level": level,
                     "count": counts.get(attr.get("id"), level)})
    if not days:
        raise RuntimeError("could not parse the public contributions page")
    return days


def best_streak(days):
    best = run = 0
    for d in sorted(days, key=lambda d: d["date"]):
        run = run + 1 if d["count"] > 0 else 0
        best = max(best, run)
    return best


def languages(user, token):
    repos, page = [], 1
    while True:
        batch = rest(f"/users/{user}/repos?per_page=100&page={page}&type=owner", token)
        repos += batch
        if len(batch) < 100:
            break
        page += 1
    owned = [r for r in repos if not r["fork"]]
    langs = Counter(r["language"] for r in owned if r.get("language"))
    return [name for name, _ in langs.most_common()]


def avatar_data_uri(user, size=96):
    url = f"https://github.com/{user}.png?size={size}"
    try:
        req = urllib.request.Request(url, headers=dict(UA))
        with urllib.request.urlopen(req, timeout=30) as r:
            mime = r.headers.get_content_type() or "image/png"
            return f"data:{mime};base64," + base64.b64encode(r.read()).decode()
    except OSError as e:  # URLError and timeouts included
        print(f"  avatar unavailable ({e}), using initial", file=sys.stderr)
        return None


# --------------------------------------------------------------------------- #
# render
# --------------------------------------------------------------------------- #


def kt(t, dur):
    """seconds -> keyTime fraction, clamped and rounded for SMIL."""
    return f"{min(max(t / dur, 0.0), 1.0):.4f}"


def render(user, days, stats, langs, avatar, *, speed=120.0):
    W, H = 860, 372
    pad = 28
    cell, gap = 11, 3
    step = cell + gap
    cols = max(d["col"] for d in days) + 1
    gw = cols * step - gap
    gx = (W - gw) / 2
    gy = 76
    gh = 7 * step - gap

    def centre(d):
        return gx + d["col"] * step + cell / 2, gy + d["row"] * step + cell / 2

    # ---- flight path ------------------------------------------------------ #
    # Busy days in column order, snaking up/down inside each column so the ship
    # never doubles back across a whole column.
    busy = [d for d in days if d["count"] > 0]
    busy.sort(key=lambda d: (d["col"], d["row"] if d["col"] % 2 == 0 else -d["row"]))

    mid = gy + gh / 2
    pts = [(-40.0, mid)]
    for d in busy:
        pts.append(centre(d))
    pts.append((W + 40.0, mid))

    # Distance along the path, and arrival time, per waypoint. Short hops run at
    # `speed`; long empty stretches are cruised faster (time grows with the
    # square root of the distance), so a sparse year is not mostly dead air.
    cum, arrive = [0.0], [0.0]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        seg = math.hypot(x1 - x0, y1 - y0)
        cum.append(cum[-1] + seg)
        arrive.append(arrive[-1] + 0.12 + math.sqrt(seg) / speed * 9)
    length, fly = cum[-1], arrive[-1]
    hold = 2.2
    dur = fly + hold
    path_d = "M" + " L".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    f_end = kt(fly, dur)
    motion_points = ";".join(f"{c / length:.4f}" for c in cum) + ";1"
    motion_times = ";".join(kt(t, dur) for t in arrive) + ";1"

    total = sum(d["count"] for d in days)
    out = []
    a = out.append

    # ---- defs ------------------------------------------------------------- #
    a("<defs>"
      f'<clipPath id="cockpit"><circle cx="0" cy="0" r="9"/></clipPath>'
      f'<linearGradient id="trail" x1="1" x2="0"><stop offset="0" stop-color="{CYAN}" stop-opacity=".9"/>'
      f'<stop offset="1" stop-color="{CYAN}" stop-opacity="0"/></linearGradient>'
      f'<radialGradient id="glow"><stop offset="0" stop-color="{CYAN}" stop-opacity=".45"/>'
      f'<stop offset="1" stop-color="{CYAN}" stop-opacity="0"/></radialGradient>'
      f'<pattern id="scan" width="4" height="4" patternUnits="userSpaceOnUse">'
      f'<rect width="4" height="1" fill="#ffffff" opacity=".018"/></pattern>'
      "</defs>")

    a(f'<rect x=".5" y=".5" width="{W - 1}" height="{H - 1}" rx="14" fill="{BG}" stroke="{BORDER}"/>')

    # ---- starfield -------------------------------------------------------- #
    a(starfield(user, W, H))

    # ---- header ----------------------------------------------------------- #
    a(f'<text x="{pad}" y="40" font-size="12" letter-spacing="3" fill="{CYAN}">'
      f'SIGNAL RUN <tspan fill="{MUTED}">//</tspan> @{esc(user.upper())}</text>')
    a(f'<text x="{W - pad}" y="40" font-size="12" letter-spacing="2" fill="{AMBER}" '
      f'text-anchor="end">HI-SCORE {total}</text>')

    # live score: one <text> per value, each visible for its own time window
    sx = W - pad - 150 - len(str(total)) * 9
    a(f'<text x="{sx}" y="40" font-size="12" letter-spacing="2" fill="{MUTED}" '
      f'text-anchor="end">SCORE</text>')
    running, windows = 0, [(0, 0.0)]
    for i, d in enumerate(busy):
        running += d["count"]
        windows.append((running, arrive[i + 1]))
    for i, (val, t0) in enumerate(windows):
        t1 = windows[i + 1][1] if i + 1 < len(windows) else dur
        k0, k1 = kt(t0, dur), kt(t1, dur)
        if k0 == k1 and i + 1 < len(windows):
            continue
        vals, keys = ["0", "1", "0"], ["0", k0, k1]
        if k0 == "0.0000":
            vals, keys = ["1", "0"], ["0", k1]
        if k1 == "1.0000":
            vals, keys = vals[:-1], keys[:-1]
        a(f'<text x="{sx + 12}" y="40" font-size="12" letter-spacing="2" fill="{TEXT}" '
          f'opacity="0">{val:04d}<animate attributeName="opacity" calcMode="discrete" '
          f'values="{";".join(vals)}" keyTimes="{";".join(keys)}" dur="{dur:.2f}s" '
          f'repeatCount="indefinite"/></text>')

    # ---- grid ------------------------------------------------------------- #
    a(f'<rect x="{gx - 14}" y="{gy - 14}" width="{gw + 28}" height="{gh + 28}" rx="10" '
      f'fill="{PANEL}" stroke="{BORDER}"/>')
    order = {id(d): i for i, d in enumerate(busy)}
    for d in days:
        x, y = gx + d["col"] * step, gy + d["row"] * step
        base = LEVELS[min(d["level"], 4)] if d["count"] else CELL
        if d["count"] and d["level"] == 0:
            base = LEVELS[1]
        if id(d) in order:
            t = arrive[order[id(d)] + 1]
            k = kt(t, dur)
            a(f'<rect x="{x:.1f}" y="{y:.1f}" width="{cell}" height="{cell}" rx="2.5" fill="{base}">'
              f'<animate attributeName="fill" calcMode="discrete" values="{base};{CELL};{base}" '
              f'keyTimes="0;{k};{f_end}" dur="{dur:.2f}s" repeatCount="indefinite"/></rect>')
            # burst ring where the ship bites
            cx, cy = x + cell / 2, y + cell / 2
            k2 = kt(t + 0.45, dur)
            a(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="2" fill="none" stroke="{base}" '
              f'stroke-width="1.5" opacity="0">'
              f'<animate attributeName="r" values="2;2;11;11" keyTimes="0;{k};{k2};1" '
              f'dur="{dur:.2f}s" repeatCount="indefinite"/>'
              f'<animate attributeName="opacity" values="0;0;.9;0;0" '
              f'keyTimes="0;{k};{kt(t + 0.05, dur)};{k2};1" dur="{dur:.2f}s" repeatCount="indefinite"/>'
              f'</circle>')
        else:
            a(f'<rect x="{x:.1f}" y="{y:.1f}" width="{cell}" height="{cell}" rx="2.5" fill="{base}"/>')
    a(f'<rect x="{gx - 14}" y="{gy - 14}" width="{gw + 28}" height="{gh + 28}" rx="10" fill="url(#scan)"/>')

    # ---- ship ------------------------------------------------------------- #
    if avatar:
        pilot = (f'<image href="{avatar}" x="-9" y="-9" width="18" height="18" '
                 f'clip-path="url(#cockpit)" preserveAspectRatio="xMidYMid slice"/>')
    else:
        pilot = (f'<text x="0" y="3.5" font-size="10" font-weight="700" fill="{BG}" '
                 f'text-anchor="middle">{esc(user[:1].upper())}</text>')
    a('<g>'
      f'<circle r="26" fill="url(#glow)"/>'
      # engine streaks
      f'<rect x="-46" y="-5" width="30" height="2" rx="1" fill="url(#trail)">'
      f'<animate attributeName="width" values="30;20;30" dur=".35s" repeatCount="indefinite"/></rect>'
      f'<rect x="-40" y="3" width="24" height="2" rx="1" fill="url(#trail)">'
      f'<animate attributeName="width" values="20;28;20" dur=".3s" repeatCount="indefinite"/></rect>'
      # hull: a dart pointing right
      f'<path d="M20,0 L-6,-11 L-12,-4 L-12,4 L-6,11 Z" fill="#0f1a2a" stroke="{CYAN}" stroke-width="1.4"/>'
      f'<path d="M20,0 L8,-2.5 L8,2.5 Z" fill="{CYAN}"/>'
      f'<circle cx="0" cy="0" r="10.5" fill="{CYAN}"/>'
      f'<circle cx="0" cy="0" r="9" fill="#cbd5e1"/>'
      f'{pilot}'
      f'<animateMotion path="{path_d}" keyPoints="{motion_points}" keyTimes="{motion_times}" '
      f'calcMode="linear" dur="{dur:.2f}s" repeatCount="indefinite"/>'
      '</g>')

    # ---- stat tiles ------------------------------------------------------- #
    ty, th = gy + gh + 34, 64
    tgap = 14
    tw = (W - 2 * pad - 3 * tgap) / 4
    for i, (label, value) in enumerate(stats):
        x = pad + i * (tw + tgap)
        a(f'<rect x="{x:.1f}" y="{ty}" width="{tw:.1f}" height="{th}" rx="9" '
          f'fill="{PANEL}" stroke="{BORDER}"/>')
        a(f'<rect x="{x:.1f}" y="{ty + 14}" width="2" height="{th - 28}" fill="{CYAN}" opacity=".7"/>')
        a(f'<text x="{x + 16:.1f}" y="{ty + 22}" font-size="9.5" letter-spacing="2" '
          f'fill="{MUTED}">{esc(label.upper())}</text>')
        a(f'<text x="{x + 16:.1f}" y="{ty + 48}" font-size="22" font-weight="700" '
          f'fill="{TEXT}">{esc(value)}</text>')

    # ---- power-ups -------------------------------------------------------- #
    py = ty + th + 34
    a(f'<text x="{pad}" y="{py + 4}" font-size="10" letter-spacing="2" fill="{MUTED}">POWER-UPS</text>')
    x = pad + 96
    for i, lang in enumerate(langs[:4]):
        col = LANG_COLOR.get(lang, CYAN)
        label = lang if len(lang) <= 14 else lang[:13] + "…"
        w = 40 + len(label) * 7.2
        if x + w > W - pad:
            break
        a(f'<g opacity="0"><animate attributeName="opacity" from="0" to="1" '
          f'begin="{0.3 + i * 0.25:.2f}s" dur=".5s" fill="freeze"/>'
          f'<rect x="{x:.1f}" y="{py - 12}" width="{w:.1f}" height="26" rx="13" '
          f'fill="{col}" fill-opacity=".08" stroke="{col}" stroke-opacity=".8"/>'
          f'<rect x="{x + 7:.1f}" y="{py - 7}" width="16" height="16" rx="3" fill="{col}"/>'
          f'<text x="{x + 15:.1f}" y="{py + 4.5}" font-size="8.5" font-weight="700" '
          f'fill="{BG}" text-anchor="middle">{esc(LANG_ABBR.get(lang, lang[:2].upper()))}</text>'
          f'<text x="{x + 30:.1f}" y="{py + 5}" font-size="11.5" fill="{TEXT}">{esc(label)}</text>'
          '</g>')
        x += w + 12

    # ---- footer ----------------------------------------------------------- #
    a(f'<text x="{pad}" y="{H - 18}" font-size="10" fill="{MUTED}" opacity=".8">'
      f'// flight log: every lit cell is a day I shipped code, the ship collects them all</text>')
    a(f'<text x="{W - pad}" y="{H - 18}" font-size="10" fill="{MUTED}" opacity=".8" '
      f'text-anchor="end">{dt.date.today():%Y-%m-%d}</text>')

    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" '
            f'height="{H}" role="img" aria-label="Signal Run: a ship flies {esc(user)}\'s '
            f'contribution grid" font-family="{MONO}">' + "".join(out) + "</svg>")


def starfield(user, W, H, n=46):
    out, seed = [], sum(ord(ch) for ch in user)
    for i in range(n):
        seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
        sx = 12 + seed % (W - 24)
        seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
        sy = 12 + seed % (H - 24)
        r = 0.5 + (i % 3) * 0.35
        out.append(f'<circle cx="{sx}" cy="{sy}" r="{r:.2f}" fill="#9fb3c8" opacity=".25">'
                   f'<animate attributeName="opacity" values=".1;.55;.1" dur="{3 + i % 4}s" '
                   f'begin="{(i * 0.37) % 4:.2f}s" repeatCount="indefinite"/></circle>')
    return "".join(out)


def render_hero(user, name, location, tags, avatar):
    """Header card in the Signal Run style: avatar in a scanning ring, name, tags."""
    W, H = 860, 236
    cx, cy, r = 128, H / 2, 66
    out = []
    a = out.append
    a("<defs>"
      f'<clipPath id="hav"><circle cx="{cx}" cy="{cy}" r="{r - 6}"/></clipPath>'
      f'<radialGradient id="hglow"><stop offset="0" stop-color="{CYAN}" stop-opacity=".28"/>'
      f'<stop offset="1" stop-color="{CYAN}" stop-opacity="0"/></radialGradient>'
      f'<linearGradient id="sweep" x1="0" x2="1"><stop offset="0" stop-color="{CYAN}" stop-opacity="0"/>'
      f'<stop offset="1" stop-color="{CYAN}" stop-opacity=".55"/></linearGradient>'
      f'<pattern id="hscan" width="4" height="4" patternUnits="userSpaceOnUse">'
      f'<rect width="4" height="1" fill="#ffffff" opacity=".018"/></pattern>'
      "</defs>")
    a(f'<rect x=".5" y=".5" width="{W - 1}" height="{H - 1}" rx="14" fill="{BG}" stroke="{BORDER}"/>')
    a(starfield(user, W, H, 40))

    # avatar: glow, solid ring, counter-rotating dashed rings, radar sweep
    a(f'<circle cx="{cx}" cy="{cy}" r="{r + 26}" fill="url(#hglow)"/>')
    if avatar:
        a(f'<image href="{avatar}" x="{cx - r + 6}" y="{cy - r + 6}" width="{2 * r - 12}" '
          f'height="{2 * r - 12}" clip-path="url(#hav)" preserveAspectRatio="xMidYMid slice"/>')
    else:
        a(f'<circle cx="{cx}" cy="{cy}" r="{r - 6}" fill="{PANEL}"/>'
          f'<text x="{cx}" y="{cy + 14}" font-size="40" font-weight="700" fill="{CYAN}" '
          f'text-anchor="middle">{esc(name[:1].upper())}</text>')
    a(f'<circle cx="{cx}" cy="{cy}" r="{r - 6}" fill="none" stroke="{CYAN}" stroke-width="2"/>')
    for rr, dash, d, spin in ((r + 4, "3 7", "14s", "360"), (r + 13, "40 14 4 14", "22s", "-360")):
        a(f'<circle cx="{cx}" cy="{cy}" r="{rr}" fill="none" stroke="{CYAN}" stroke-opacity=".55" '
          f'stroke-width="1.4" stroke-dasharray="{dash}">'
          f'<animateTransform attributeName="transform" type="rotate" from="0 {cx} {cy}" '
          f'to="{spin} {cx} {cy}" dur="{d}" repeatCount="indefinite"/></circle>')
    a(f'<path d="M{cx},{cy} L{cx + r + 13},{cy} A{r + 13},{r + 13} 0 0,0 {cx + (r + 13) * 0.866:.1f},'
      f'{cy - (r + 13) * 0.5:.1f} Z" fill="url(#sweep)" opacity=".35">'
      f'<animateTransform attributeName="transform" type="rotate" from="0 {cx} {cy}" '
      f'to="360 {cx} {cy}" dur="5s" repeatCount="indefinite"/></path>')

    # text block
    x = cx + r + 52
    a(f'<text x="{x}" y="62" font-size="12" letter-spacing="3" fill="{CYAN}">'
      f'PILOT PROFILE <tspan fill="{MUTED}">//</tspan> @{esc(user.upper())}</text>')
    a(f'<text x="{x}" y="112" font-size="40" font-weight="700" letter-spacing="2" fill="{TEXT}">'
      f'{esc(name.upper())}<tspan fill="{CYAN}">_<animate attributeName="opacity" values="1;1;0;0" '
      f'keyTimes="0;.5;.5;1" dur="1.1s" repeatCount="indefinite"/></tspan></text>')

    tx, ty = x, 140
    for i, tag in enumerate(tags):
        w = 22 + len(tag) * 7.3
        if tx + w > W - 28:
            break
        a(f'<g opacity="0"><animate attributeName="opacity" from="0" to="1" begin="{0.2 + i * 0.2:.2f}s" '
          f'dur=".5s" fill="freeze"/>'
          f'<rect x="{tx:.1f}" y="{ty}" width="{w:.1f}" height="24" rx="12" fill="{CYAN}" '
          f'fill-opacity=".07" stroke="{CYAN}" stroke-opacity=".6"/>'
          f'<text x="{tx + w / 2:.1f}" y="{ty + 16}" font-size="11.5" fill="{TEXT}" '
          f'text-anchor="middle">{esc(tag)}</text></g>')
        tx += w + 10

    by = 198
    a(f'<circle cx="{x + 5}" cy="{by - 4}" r="4" fill="#39d353">'
      f'<animate attributeName="opacity" values="1;.25;1" dur="1.6s" repeatCount="indefinite"/></circle>')
    a(f'<text x="{x + 16}" y="{by}" font-size="11" letter-spacing="2" fill="#39d353">ONLINE</text>')
    if location:
        a(f'<text x="{x + 92}" y="{by}" font-size="11" letter-spacing="1" fill="{MUTED}">'
          f'LOC <tspan fill="{TEXT}">{esc(location)}</tspan></text>')
    a(f'<text x="{W - 28}" y="{by}" font-size="11" letter-spacing="2" fill="{AMBER}" '
      f'text-anchor="end">STATUS: SHIPPING</text>')
    a(f'<rect x=".5" y=".5" width="{W - 1}" height="{H - 1}" rx="14" fill="url(#hscan)"/>')

    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" '
            f'height="{H}" role="img" aria-label="{esc(name)} profile header" '
            f'font-family="{MONO}">' + "".join(out) + "</svg>")


LIME = "#d4ff3a"
# A heavy condensed face where one exists; textLength pins every word to a fixed
# width, so a fallback font changes the letterforms but never the layout.
DISPLAY = "Impact,'Anton','Oswald','Bebas Neue','Arial Narrow',sans-serif"


def sparkle(x, y, s, fill):
    """Four-point star as a path (the U+2726 glyph is missing from many fonts)."""
    k = s * 0.22
    return (f'<path d="M{x:.1f},{y - s:.1f} L{x + k:.1f},{y - k:.1f} L{x + s:.1f},{y:.1f} '
            f'L{x + k:.1f},{y + k:.1f} L{x:.1f},{y + s:.1f} L{x - k:.1f},{y + k:.1f} '
            f'L{x - s:.1f},{y:.1f} L{x - k:.1f},{y - k:.1f} Z" fill="{fill}"/>')


def render_editorial(user, name, location, langs, photo, role_lines):
    """Loud editorial header: black-and-white photo, huge name, outlined role,
    and a lime ticker of languages scrolling along the bottom."""
    W, H = 860, 430
    pw = 470  # photo panel width, fades in from the left
    out = []
    a = out.append
    a("<defs>"
      f'<clipPath id="card"><rect width="{W}" height="{H}" rx="16"/></clipPath>'
      '<linearGradient id="fadeL" x1="0" x2="1">'
      '<stop offset="0" stop-color="#fff" stop-opacity="0"/>'
      '<stop offset=".4" stop-color="#fff" stop-opacity="1"/></linearGradient>'
      f'<mask id="photoMask"><rect x="{W - pw}" y="0" width="{pw}" height="{H}" fill="url(#fadeL)"/></mask>'
      '<linearGradient id="shade" x1="0" y1="0" x2="0" y2="1">'
      '<stop offset="0" stop-color="#0a0a0a" stop-opacity=".85"/>'
      '<stop offset=".22" stop-color="#0a0a0a" stop-opacity="0"/>'
      '<stop offset=".6" stop-color="#0a0a0a" stop-opacity="0"/>'
      '<stop offset="1" stop-color="#0a0a0a" stop-opacity=".8"/></linearGradient>'
      "</defs>")
    a('<g clip-path="url(#card)">')
    a(f'<rect width="{W}" height="{H}" fill="#0a0a0a"/>')

    if photo:
        a(f'<g mask="url(#photoMask)"><image href="{photo}" x="{W - pw}" y="0" width="{pw}" '
          f'height="{pw}" preserveAspectRatio="xMidYMin slice">'
          f'<animate attributeName="opacity" from="0" to="1" dur="1.2s" fill="freeze"/></image>'
          f'<rect x="{W - pw}" y="0" width="{pw}" height="{H}" fill="url(#shade)"/></g>')

    # top rule
    a(f'<text x="32" y="44" font-family="{MONO}" font-size="11" letter-spacing="3" '
      f'font-weight="700" fill="#f2f2f2">@{esc(user.upper())}</text>')
    a(f'<text x="420" y="44" font-family="{MONO}" font-size="11" letter-spacing="3" '
      f'fill="#8a8a8a" text-anchor="middle">(PORTFOLIO)</text>')
    if location:
        a(f'<text x="{W - 32}" y="44" font-family="{MONO}" font-size="11" letter-spacing="2.5" '
          f'font-weight="700" fill="#f2f2f2" text-anchor="end">BASED IN {esc(location.upper())}</text>')
    a(f'<line x1="32" y1="58" x2="{W - 32}" y2="58" stroke="#ffffff" stroke-opacity=".18"/>')

    # HI, I'M
    a(f'<rect x="32" y="98" width="12" height="12" fill="{LIME}"/>')
    a(f'<text x="54" y="110" font-family="{MONO}" font-size="15" font-weight="700" '
      f'letter-spacing="4" fill="#f2f2f2">HI, I\'M</text>')

    # NAME. - fixed width whatever font renders it
    nm = name.upper()
    name_w = min(460, len(nm) * 40)
    a(f'<g opacity="0"><animate attributeName="opacity" from="0" to="1" begin=".15s" dur=".6s" fill="freeze"/>'
      f'<animateTransform attributeName="transform" type="translate" from="0 14" to="0 0" '
      f'begin=".15s" dur=".6s" fill="freeze"/>'
      f'<text x="32" y="196" font-family="{DISPLAY}" font-size="84" font-weight="900" '
      f'fill="#f4f4f0" textLength="{name_w}" lengthAdjust="spacingAndGlyphs">{esc(nm)}</text>'
      f'<rect x="{32 + name_w + 6}" y="180" width="15" height="15" fill="{LIME}"/></g>')

    # outlined role lines, drawn in
    for i, line in enumerate(role_lines[:2]):
        y = 262 + i * 60
        lw = min(380, len(line) * 30)
        a(f'<text x="34" y="{y}" font-family="{DISPLAY}" font-size="60" font-weight="900" '
          f'fill="none" stroke="#f4f4f0" stroke-width="1.6" textLength="{lw}" '
          f'lengthAdjust="spacingAndGlyphs" stroke-dasharray="420" stroke-dashoffset="420">'
          f'{esc(line.upper())}<animate attributeName="stroke-dashoffset" from="420" to="0" '
          f'begin="{0.5 + i * 0.35:.2f}s" dur="2.2s" fill="freeze"/></text>')

    # (SCROLL) with a bobbing arrow
    a(f'<text x="32" y="362" font-family="{MONO}" font-size="10" letter-spacing="3" '
      f'fill="#8a8a8a">(SCROLL)</text>')
    a(f'<path d="M108,353 v10 m-4,-4 l4,4 l4,-4" fill="none" stroke="{LIME}" stroke-width="1.6">'
      f'<animateTransform attributeName="transform" type="translate" values="0 0;0 4;0 0" '
      f'dur="1.4s" repeatCount="indefinite"/></path>')

    # lime language ticker, one period scrolls left and loops seamlessly
    ty, th = 382, 48
    a(f'<rect x="0" y="{ty}" width="{W}" height="{th}" fill="{LIME}"/>')
    items = [l.upper() for l in langs] or ["CODE"]
    seq, x = [], 0.0
    for it in items:
        w = len(it) * 13.5
        seq.append((x, it, w))
        x += w + 46
    period = x
    parts = []
    for r in range(int(W // period) + 2):
        for sx, it, w in seq:
            px = 24 + r * period + sx
            parts.append(f'<text x="{px:.1f}" y="{ty + 33}" font-family="{DISPLAY}" font-size="24" '
                         f'font-weight="900" fill="#0a0a0a" textLength="{w:.1f}" '
                         f'lengthAdjust="spacingAndGlyphs">{esc(it)}</text>')
            parts.append(sparkle(px + w + 23, ty + th / 2, 8, "#0a0a0a"))
    a(f'<g>{"".join(parts)}<animateTransform attributeName="transform" type="translate" '
      f'from="0 0" to="{-period:.1f} 0" dur="{max(8.0, period / 45):.1f}s" '
      f'repeatCount="indefinite"/></g>')

    a("</g>")
    a(f'<rect x=".5" y=".5" width="{W - 1}" height="{H - 1}" rx="16" fill="none" '
      f'stroke="#ffffff" stroke-opacity=".08"/>')
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" '
            f'height="{H}" role="img" aria-label="Hi, I\'m {esc(name)}, '
            f'{esc(" ".join(role_lines))}">' + "".join(out) + "</svg>")


def file_data_uri(path):
    if not path or not Path(path).exists():
        print(f"  no photo at {path}, editorial header renders without one", file=sys.stderr)
        return None
    mime = "image/png" if str(path).lower().endswith(".png") else "image/jpeg"
    return f"data:{mime};base64," + base64.b64encode(Path(path).read_bytes()).decode()


# --------------------------------------------------------------------------- #


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--user", required=True)
    p.add_argument("-o", "--out", type=Path, default=Path("assets/signal-run.svg"))
    p.add_argument("--speed", type=float, default=120.0, help="ship speed in px/s")
    p.add_argument("--hero", type=Path, help="also write the header card here")
    p.add_argument("--tags", help="comma-separated header tags (default: from your bio)")
    p.add_argument("--editorial", type=Path, help="also write the editorial header here")
    p.add_argument("--photo", type=Path, default=Path("assets/hero-photo.jpg"),
                   help="black-and-white photo for the editorial header")
    p.add_argument("--role", default="Creative|Developer",
                   help="editorial role, two lines split by |")
    args = p.parse_args(argv)

    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")

    days = None
    if token:
        try:
            days = calendar_graphql(args.user, token)
        except (OSError, RuntimeError, KeyError, TypeError) as e:
            print(f"  graphql calendar failed ({e}), using public page", file=sys.stderr)
    if days is None:
        days = calendar_public(args.user)

    user = rest(f"/users/{args.user}", token)
    langs = languages(args.user, token)
    stats = [
        ("Level", f"{dt.date.today().year}"),
        ("Repositories", f"{repo_total(args.user, token, user['public_repos'])}"),
        ("Best streak", f"{best_streak(days)} days"),
        ("Languages", f"{len(langs)}"),
    ]

    svg = render(args.user, days, stats, langs, avatar_data_uri(args.user), speed=args.speed)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(svg, encoding="utf-8")
    loc = re.sub(r"\s*,\s*", ", ", (user.get("location") or "").strip())
    if args.editorial:
        ed = render_editorial(args.user, user.get("name") or args.user, loc, langs,
                              file_data_uri(args.photo),
                              [r.strip() for r in args.role.split("|") if r.strip()])
        args.editorial.write_text(ed, encoding="utf-8")
        print(f"wrote {args.editorial}  ({len(ed) // 1024} KB)")
    if args.hero:
        tags = ([t.strip() for t in args.tags.split(",")] if args.tags else
                [t.strip() for t in (user.get("bio") or "").split("|") if t.strip()])
        hero = render_hero(args.user, user.get("name") or args.user, loc,
                           [t for t in tags if t], avatar_data_uri(args.user, 240))
        args.hero.write_text(hero, encoding="utf-8")
        print(f"wrote {args.hero}  ({len(hero) // 1024} KB)")
    busy = sum(1 for d in days if d["count"] > 0)
    print(f"wrote {args.out}  ({len(days)} days, {busy} busy, "
          f"{sum(d['count'] for d in days)} contributions, {len(svg) // 1024} KB)")


if __name__ == "__main__":
    main()
