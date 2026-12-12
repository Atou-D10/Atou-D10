#!/usr/bin/env python3
"""Generate the GitHub statistics cards shown in the profile README.

Writes four SVG cards (plus the raw numbers as JSON) to assets/stats/:
  stats.svg          totals: contributions, commits, PRs, issues, repos, stars
  languages.svg      top languages by code size across owned public repos
  streak.svg         total contributions, current streak, longest streak
  contributions.svg  contribution heatmap for the last 12 months

Data source: the official GitHub GraphQL API, authenticated with the token in
the GITHUB_TOKEN environment variable (the workflow passes the built-in Actions
token, or the optional STATS_TOKEN secret when it is set).

Without a token (local preview only) it falls back to the public REST API and
the public contribution calendar page, which are rate limited and less precise.

Standard library only: no dependency to install.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

LOGIN = os.environ.get("GH_LOGIN", "Atou-D10")
TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
OUT = Path(__file__).resolve().parent.parent / "assets" / "stats"
# Repos left out of the language breakdown (this profile repo only holds the README and its visuals).
EXCLUDE_FROM_LANGUAGES = {LOGIN.lower()}
TOP_LANGUAGES = 8

# Design tokens, matching the README (dark surface, cyan accent).
BG = "#0b0d12"
BORDER = "#1e293b"
ACCENT = "#22d3ee"
TEXT = "#c9d1d9"
STRONG = "#e6edf3"
MUTED = "#8b949e"
TRACK = "#1e293b"
EMPTY_CELL = "#161b22"
HEAT = ["#0e4a5a", "#0e7490", "#06b6d4", "#67e8f9"]  # sequential: one hue, dark -> bright
SANS = "-apple-system, 'Segoe UI', Ubuntu, 'Helvetica Neue', Arial, sans-serif"

UA = {"User-Agent": f"{LOGIN}-profile-stats"}


# --------------------------------------------------------------------------- data

def _request(url: str, data: bytes | None = None, headers: dict | None = None) -> bytes:
    req = urllib.request.Request(url, data=data, headers={**UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read()


def graphql(query: str, variables: dict) -> dict:
    body = json.dumps({"query": query, "variables": variables}).encode()
    raw = _request("https://api.github.com/graphql", body,
                   {"Authorization": f"bearer {TOKEN}", "Content-Type": "application/json"})
    payload = json.loads(raw)
    if payload.get("errors"):
        raise RuntimeError(f"GraphQL error: {payload['errors']}")
    return payload["data"]


Q_PROFILE = """
query($login: String!, $cursor: String) {
  user(login: $login) {
    name
    login
    createdAt
    repositories(first: 100, after: $cursor, ownerAffiliations: OWNER, privacy: PUBLIC) {
      totalCount
      pageInfo { hasNextPage endCursor }
      nodes {
        name
        isFork
        stargazerCount
        languages(first: 20, orderBy: {field: SIZE, direction: DESC}) {
          edges { size node { name } }
        }
      }
    }
  }
}"""

Q_YEAR = """
query($login: String!, $from: DateTime!, $to: DateTime!) {
  user(login: $login) {
    contributionsCollection(from: $from, to: $to) {
      totalCommitContributions
      totalPullRequestContributions
      totalIssueContributions
      contributionCalendar {
        weeks { contributionDays { date contributionCount } }
      }
    }
  }
}"""


def fetch_graphql() -> dict:
    repos, cursor, user = [], None, None
    while True:
        user = graphql(Q_PROFILE, {"login": LOGIN, "cursor": cursor})["user"]
        page = user["repositories"]
        repos += page["nodes"]
        if not page["pageInfo"]["hasNextPage"]:
            break
        cursor = page["pageInfo"]["endCursor"]

    created = dt.datetime.fromisoformat(user["createdAt"].replace("Z", "+00:00"))
    now = dt.datetime.now(dt.timezone.utc)
    days: dict[str, int] = {}
    commits = prs = issues = 0
    # contributionsCollection spans at most one year: query one calendar year at a time.
    for year in range(created.year, now.year + 1):
        start = max(created, dt.datetime(year, 1, 1, tzinfo=dt.timezone.utc))
        end = min(now, dt.datetime(year, 12, 31, 23, 59, 59, tzinfo=dt.timezone.utc))
        cc = graphql(Q_YEAR, {"login": LOGIN, "from": start.isoformat(), "to": end.isoformat()})["user"]["contributionsCollection"]
        commits += cc["totalCommitContributions"]
        prs += cc["totalPullRequestContributions"]
        issues += cc["totalIssueContributions"]
        # The calendar is returned in whole weeks and may include days outside the
        # requested range: keep only in-range days so one year never overwrites another.
        first, last = start.date().isoformat(), end.date().isoformat()
        for week in cc["contributionCalendar"]["weeks"]:
            for d in week["contributionDays"]:
                if first <= d["date"] <= last:
                    days[d["date"]] = d["contributionCount"]

    languages: dict[str, int] = {}
    for r in repos:
        if r["isFork"] or r["name"].lower() in EXCLUDE_FROM_LANGUAGES:
            continue
        for e in r["languages"]["edges"]:
            languages[e["node"]["name"]] = languages.get(e["node"]["name"], 0) + e["size"]

    return {
        "source": "graphql",
        "name": user["name"] or user["login"],
        "created_at": created.date().isoformat(),
        "public_repos": user["repositories"]["totalCount"],
        "stars": sum(r["stargazerCount"] for r in repos if not r["isFork"]),
        "commits": commits,
        "pull_requests": prs,
        "issues": issues,
        "languages": languages,
        "days": days,
    }


def fetch_public() -> dict:
    """Token-less fallback, for local previews only."""
    rest = lambda path: json.loads(_request(f"https://api.github.com{path}"))
    user = rest(f"/users/{LOGIN}")
    repos = rest(f"/users/{LOGIN}/repos?per_page=100&type=owner")
    languages: dict[str, int] = {}
    for r in repos:
        if r["fork"] or r["name"].lower() in EXCLUDE_FROM_LANGUAGES:
            continue
        for lang, size in rest(f"/repos/{LOGIN}/{r['name']}/languages").items():
            languages[lang] = languages.get(lang, 0) + size
    count = lambda q: rest(f"/search/{q}")["total_count"]

    created = dt.date.fromisoformat(user["created_at"][:10])
    days: dict[str, int] = {}
    for year in range(created.year, dt.date.today().year + 1):
        page = _request(f"https://github.com/users/{LOGIN}/contributions?from={year}-01-01&to={year}-12-31").decode()
        ids = dict(re.findall(r'data-date="(\d{4}-\d{2}-\d{2})"[^>]*?id="([^"]+)"', page))
        ids = {v: k for k, v in ids.items()}
        for cid, text in re.findall(r'<tool-tip[^>]*for="([^"]+)"[^>]*>([^<]*)</tool-tip>', page):
            if cid in ids:
                m = re.match(r"\s*(\d+) contribution", text)
                days[ids[cid]] = int(m.group(1)) if m else 0
    return {
        "source": "public-fallback",
        "name": user["name"] or LOGIN,
        "created_at": created.isoformat(),
        "public_repos": user["public_repos"],
        "stars": sum(r["stargazers_count"] for r in repos if not r["fork"]),
        "commits": count(f"commits?q=author:{LOGIN}"),
        "pull_requests": count(f"issues?q=author:{LOGIN}+type:pr"),
        "issues": count(f"issues?q=author:{LOGIN}+type:issue"),
        "languages": languages,
        "days": days,
    }


# ----------------------------------------------------------------------- analysis

def streaks(days: dict[str, int], today: dt.date) -> dict:
    """Current and longest streaks of consecutive days with >= 1 contribution.

    The current streak is still alive if today has no contribution yet but
    yesterday had one (the day is not over).
    """
    active = {dt.date.fromisoformat(d) for d, n in days.items() if n > 0}
    longest = (0, None, None)
    run_start = None
    for d in sorted(active):
        if run_start is None or (d - prev).days != 1:
            run_start = d
        prev = d
        length = (d - run_start).days + 1
        if length > longest[0]:
            longest = (length, run_start, d)

    end = today if today in active else today - dt.timedelta(days=1)
    current, start = 0, None
    d = end
    while d in active:
        current, start = current + 1, d
        d -= dt.timedelta(days=1)
    return {
        "current": current, "current_start": start, "current_end": end if current else None,
        "longest": longest[0], "longest_start": longest[1], "longest_end": longest[2],
    }


# ------------------------------------------------------------------------ drawing

def esc(s) -> str:
    return html.escape(str(s), quote=True)


def fmt(n: int) -> str:
    return f"{n:,}"


def fdate(d: dt.date | None, today: dt.date | None = None) -> str:
    """'Dec 11' within the current year, 'Dec 11, 2025' otherwise (or when today is None)."""
    if d is None:
        return ""
    return f"{d:%b} {d.day}" if today and d.year == today.year else f"{d:%b} {d.day}, {d.year}"


def card(width: int, height: int, title: str, body: str, desc: str) -> str:
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-labelledby="t d">
<title id="t">{esc(title)}</title><desc id="d">{esc(desc)}</desc>
<style>
  text {{ font-family: {SANS}; }}
  .title {{ font-size: 18px; font-weight: 600; fill: {ACCENT}; }}
  .label {{ font-size: 13.5px; fill: {TEXT}; }}
  .value {{ font-size: 13.5px; font-weight: 700; fill: {STRONG}; }}
  .muted {{ font-size: 11.5px; fill: {MUTED}; }}
</style>
<rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="10" fill="{BG}" stroke="{BORDER}"/>
{body}
</svg>
"""


def stats_svg(d: dict, last_year: int) -> str:
    rows = [
        ("Total contributions", fmt(d["total_contributions"])),
        ("Commits", fmt(d["commits"])),
        ("Pull requests", fmt(d["pull_requests"])),
        ("Issues", fmt(d["issues"])),
        ("Public repositories", fmt(d["public_repos"])),
        ("Stars earned", fmt(d["stars"])),
    ]
    body = [f'<text x="25" y="38" class="title">{esc(d["name"])} · GitHub Stats</text>']
    for i, (label, value) in enumerate(rows):
        y = 66 + i * 20
        body.append(f'<rect x="25" y="{y - 9}" width="3" height="10" rx="1.5" fill="{ACCENT}"/>')
        body.append(f'<text x="38" y="{y}" class="label">{label}</text>')
        body.append(f'<text x="250" y="{y}" class="value" text-anchor="end">{value}</text>')
    # ring: share of the last 12 months among all contributions
    cx, cy, r = 395, 92, 44
    share = last_year / d["total_contributions"] if d["total_contributions"] else 0
    circ = 2 * 3.14159265 * r
    body.append(f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="{TRACK}" stroke-width="7"/>')
    body.append(f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="{ACCENT}" stroke-width="7" stroke-linecap="round" '
                f'stroke-dasharray="{circ * share:.1f} {circ:.1f}" transform="rotate(-90 {cx} {cy})"/>')
    body.append(f'<text x="{cx}" y="{cy + 8}" text-anchor="middle" style="font-size:22px;font-weight:700;fill:{STRONG}">{fmt(last_year)}</text>')
    body.append(f'<text x="{cx}" y="{cy + r + 24}" text-anchor="middle" class="muted">contributions · last 12 months</text>')
    body.append(f'<text x="25" y="182" class="muted">All-time counts since {esc(fdate(dt.date.fromisoformat(d["created_at"])))}</text>')
    desc = "; ".join(f"{a}: {b}" for a, b in rows) + f"; contributions in the last 12 months: {last_year}"
    return card(495, 195, "GitHub stats", "\n".join(body), desc)


def languages_svg(langs: dict[str, int]) -> str:
    total = sum(langs.values()) or 1
    top = sorted(langs.items(), key=lambda kv: -kv[1])[:TOP_LANGUAGES]
    body = ['<text x="25" y="38" class="title">Most Used Languages</text>']
    col_w = 210
    max_share = top[0][1] / total if top else 1
    for i, (name, size) in enumerate(top):
        col, row = divmod(i, 4)
        x, y = 25 + col * (col_w + 25), 68 + row * 30
        share = size / total
        body.append(f'<text x="{x}" y="{y}" class="label">{esc(name)}</text>')
        body.append(f'<text x="{x + col_w}" y="{y}" class="value" text-anchor="end">{share * 100:.1f}%</text>')
        body.append(f'<rect x="{x}" y="{y + 6}" width="{col_w}" height="5" rx="2.5" fill="{TRACK}"/>')
        body.append(f'<rect x="{x}" y="{y + 6}" width="{max(5, col_w * share / max_share):.1f}" height="5" rx="2.5" fill="{ACCENT}"/>')
    body.append('<text x="25" y="182" class="muted">Share of code size in owned public repositories (forks excluded)</text>')
    desc = "; ".join(f"{n}: {s / total * 100:.1f}%" for n, s in top)
    return card(495, 195, "Most used languages", "\n".join(body), desc)


def streak_svg(d: dict, s: dict, today: dt.date) -> str:
    def column(x, value, label, sub, hot=False):
        out = []
        if hot:
            r = 40
            out.append(f'<circle cx="{x}" cy="88" r="{r}" fill="none" stroke="{ACCENT}" stroke-width="5"/>')
            out.append(f'<text x="{x}" y="99" text-anchor="middle" style="font-size:30px;font-weight:700;fill:{STRONG}">{value}</text>')
            out.append(f'<text x="{x}" y="152" text-anchor="middle" style="font-size:14px;font-weight:700;fill:{ACCENT}">{label}</text>')
            out.append(f'<text x="{x}" y="173" text-anchor="middle" class="muted">{esc(sub)}</text>')
        else:
            out.append(f'<text x="{x}" y="99" text-anchor="middle" style="font-size:28px;font-weight:700;fill:{STRONG}">{value}</text>')
            out.append(f'<text x="{x}" y="130" text-anchor="middle" class="label">{label}</text>')
            out.append(f'<text x="{x}" y="152" text-anchor="middle" class="muted">{esc(sub)}</text>')
        return out

    rng = lambda a, b: f"{fdate(a, today)} – {fdate(b, today)}" if a else "No streak yet"
    body = []
    body += column(82, fmt(d["total_contributions"]), "Total Contributions",
                   f"{fdate(dt.date.fromisoformat(d['created_at']))} – Present")
    body += column(247, s["current"], "Current Streak", rng(s["current_start"], s["current_end"]), hot=True)
    body += column(412, s["longest"], "Longest Streak", rng(s["longest_start"], s["longest_end"]))
    body.append(f'<line x1="165" y1="40" x2="165" y2="160" stroke="{BORDER}"/>')
    body.append(f'<line x1="330" y1="40" x2="330" y2="160" stroke="{BORDER}"/>')
    desc = (f"Total contributions: {d['total_contributions']}; current streak: {s['current']} days; "
            f"longest streak: {s['longest']} days")
    return card(495, 195, "Contribution streaks", "\n".join(body), desc)


def contributions_svg(days: dict[str, int], today: dt.date) -> tuple[str, int]:
    cell, gap, left, top = 12, 3, 40, 58
    # 53 columns of weeks starting on Sunday, ending with the current week.
    start = today - dt.timedelta(days=(today.weekday() + 1) % 7) - dt.timedelta(weeks=52)
    window = [start + dt.timedelta(days=i) for i in range((today - start).days + 1)]
    counts = [days.get(d.isoformat(), 0) for d in window]
    last_year_total = sum(days.get((today - dt.timedelta(days=i)).isoformat(), 0) for i in range(365))
    nonzero = sorted(c for c in counts if c > 0)
    # quartile thresholds on active days, so the scale adapts to the activity level
    q = [nonzero[int(len(nonzero) * f)] for f in (0.25, 0.5, 0.75)] if nonzero else [1, 2, 3]

    def color(c):
        if c == 0:
            return EMPTY_CELL
        return HEAT[sum(c > t for t in q)]

    width = left + 53 * (cell + gap) + 20
    height = top + 7 * (cell + gap) + 44
    body = [f'<text x="25" y="34" class="title">Contribution Activity</text>',
            f'<text x="{width - 25}" y="34" class="label" text-anchor="end"><tspan class="value">{fmt(last_year_total)}</tspan> contributions in the last 12 months</text>']
    seen_months = set()
    for i, d in enumerate(window):
        col, row = divmod(i, 7)
        x, y = left + col * (cell + gap), top + row * (cell + gap)
        if d.day <= 7 and row == 0 and (d.year, d.month) not in seen_months and col < 52:
            seen_months.add((d.year, d.month))
            body.append(f'<text x="{x}" y="{top - 8}" class="muted">{d.strftime("%b")}</text>')
        n = counts[i]
        body.append(f'<rect x="{x}" y="{y}" width="{cell}" height="{cell}" rx="2.5" fill="{color(n)}">'
                    f'<title>{d.isoformat()}: {n} contribution{"s" if n != 1 else ""}</title></rect>')
    for row, label in ((1, "Mon"), (3, "Wed"), (5, "Fri")):
        body.append(f'<text x="{left - 8}" y="{top + row * (cell + gap) + 10}" class="muted" text-anchor="end">{label}</text>')
    ly = top + 7 * (cell + gap) + 22
    lx = width - 25 - 5 * (cell + gap) - 34
    body.append(f'<text x="{lx - 8}" y="{ly + 10}" class="muted" text-anchor="end">Less</text>')
    for i, c in enumerate([EMPTY_CELL] + HEAT):
        body.append(f'<rect x="{lx + i * (cell + gap)}" y="{ly}" width="{cell}" height="{cell}" rx="2.5" fill="{c}"/>')
    body.append(f'<text x="{lx + 5 * (cell + gap) + 4}" y="{ly + 10}" class="muted">More</text>')
    body.append(f'<text x="{left}" y="{ly + 10}" class="muted">Updated {today.isoformat()} (UTC) · daily via GitHub Actions</text>')
    desc = f"Contribution heatmap from {window[0]} to {today}; {last_year_total} contributions in the last 365 days"
    return card(width, height, "Contribution activity", "\n".join(body), desc), last_year_total


# --------------------------------------------------------------------------- main

def main() -> int:
    try:
        data = fetch_graphql() if TOKEN else fetch_public()
    except (urllib.error.URLError, RuntimeError, KeyError, TypeError) as exc:
        # Leave the existing cards untouched; the workflow run fails visibly.
        print(f"Could not fetch GitHub data: {exc}", file=sys.stderr)
        return 1
    if not data["days"]:
        print("No contribution data returned; keeping the existing cards.", file=sys.stderr)
        return 1

    today = dt.datetime.now(dt.timezone.utc).date()
    data["total_contributions"] = sum(data["days"].values())
    s = streaks(data["days"], today)
    contrib, last_year = contributions_svg(data["days"], today)
    files = {
        "stats.svg": stats_svg(data, last_year),
        "languages.svg": languages_svg(data["languages"]),
        "streak.svg": streak_svg(data, s, today),
        "contributions.svg": contrib,
    }
    summary = {k: v for k, v in data.items() if k != "days"}
    summary.update(generated_on=today.isoformat(), contributions_last_12_months=last_year,
                   **{k: (v.isoformat() if isinstance(v, dt.date) else v) for k, v in s.items()})
    files["stats.json"] = json.dumps(summary, indent=2, ensure_ascii=False) + "\n"

    OUT.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (OUT / name).write_text(content, encoding="utf-8", newline="\n")
    print(json.dumps({k: summary[k] for k in ("source", "total_contributions", "contributions_last_12_months",
                                             "current", "longest", "public_repos")}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
