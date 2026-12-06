#!/usr/bin/env python3
"""Undervisited Radar v2 — rank the next Roblox breakout.

Reads one snapshot ({"snapshot_date": ..., "games": [...]}) from
/input/<id>.in and writes {"ranked": [...]} to /output/<id>.out:
at most 10 eligible games (visits < 25,000) expected to pass 100,000
visits within 30 days, likeliest first. Pure stdlib, deterministic.

Method (v2): per game, fit a log-linear trend to the winsorized nonzero
tail of daily visits, project 30 days of compounding growth, and score
by how far the projection clears the 100,000-visit bar, with small
bonuses for favorites share and session length. Three fixes over v1:

* the projection level is clamped against the *winsorized* last-3-day
  mean, so a one-day spike can no longer inflate a flat game's level;
* a decay rule zeroes the growth rate when the raw last-5-day log
  slope is below -0.12/day (spike-then-fade is not growth);
* the rate cap is conditional — 0.18/day only for well-fitted long
  tails (R^2 >= 0.90 and nz >= 8), else 0.15/day — so real steep
  growers are not compressed while short-tail luck stays capped.

Picking: an empty-list gate (best score < 0.65 -> []) keeps
no-breakout weeks correct, and a viral-week loosening (at least 6
games scoring >= 0.3 lowers the pick threshold to 0.3) covers weeks
with more than 10 breakouts.
"""

import json
import math
import os
import sys

# --- Tuned constants (LOSO-selected on the 12 practice snapshots) ---
MAX_VISITS = 25000          # eligibility ceiling
BREAKOUT_TARGET = 100000    # visits a breakout must reach
HORIZON_DAYS = 30           # projection horizon
GATE = 0.65                 # best-score gate for a non-empty list
PICK_THRESHOLD = 0.65       # per-pick threshold on a normal week
LOOSE_THRESHOLD = 0.3       # per-pick threshold on a viral week
VIRAL_COUNT = 6             # games scoring >= 0.3 that mark a viral week
MAX_PICKS = 10

RATE_CAP = 0.15             # default daily growth cap
RATE_CAP_STRONG = 0.18      # cap for well-fitted long tails
STRONG_R2 = 0.90            # R^2 needed for the strong cap
STRONG_NZ = 8               # tail length needed for the strong cap
LAUNCH_PRIOR = 0.05         # daily rate for launches (nz <= 3)
LAUNCH_NZ = 3               # tail length at/below which a game is a launch
DECAY_DAYS = 5              # window for the decay rule
DECAY_SLOPE = -0.12         # raw last-5 log slope below which rate is 0
WINSOR_MULT = 3.0           # winsorize each tail day at this x tail median
R2_DAMP_BELOW = 0.5         # damp the rate when R^2 falls below this
FAV_WEIGHT = 0.6
FAV_REF = 0.05
SESSION_WEIGHT = 0.15
SESSION_REF = 12.0


def clip(value, low, high):
    """Clamp value into [low, high]."""
    if value < low:
        return low
    if value > high:
        return high
    return value


def median(values):
    """Median of a non-empty list of numbers."""
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2:
        return float(ordered[mid])
    return (ordered[mid - 1] + ordered[mid]) / 2.0


def linfit(xs, ys):
    """Least-squares line y ~ a + b*x.

    Returns (slope, intercept, r_squared). A flat series has r_squared 1.0
    (the fit is exact); a two-point series is always exact too.
    """
    n = len(xs)
    sx = sum(xs)
    sy = sum(ys)
    sxx = sum(x * x for x in xs)
    sxy = sum(x * y for x, y in zip(xs, ys))
    denom = n * sxx - sx * sx
    if denom == 0:
        slope = 0.0
    else:
        slope = (n * sxy - sx * sy) / denom
    intercept = (sy - slope * sx) / n
    mean_y = sy / n
    ss_tot = sum((y - mean_y) ** 2 for y in ys)
    ss_res = sum((y - (intercept + slope * x)) ** 2 for x, y in zip(xs, ys))
    if ss_tot <= 0.0:
        r2 = 1.0
    else:
        r2 = 1.0 - ss_res / ss_tot
    return slope, intercept, r2


def nonzero_tail(daily):
    """Trailing run of days from the first nonzero day onward.

    Games released < 14 days ago have leading zeros; those are not
    data, so the fit starts at the first day with visits.
    """
    start = 0
    while start < len(daily) and daily[start] <= 0:
        start += 1
    return daily[start:]


def winsorize(tail):
    """Cap each tail day at WINSOR_MULT x the tail median.

    A single huge day (a spike that fades) must not set the level or
    bend the fitted slope.
    """
    if not tail:
        return []
    cap = WINSOR_MULT * median(tail)
    return [v if v < cap else cap for v in tail]


def decayed(tail):
    """True when the raw recent trend is already falling.

    Fits log(v+1) over the last DECAY_DAYS raw tail days; a slope below
    DECAY_SLOPE means the spike sits mid-tail and is fading, so the
    game earns no growth rate. Only meaningful once the window sits
    inside the nonzero tail.
    """
    if len(tail) < DECAY_DAYS:
        return False
    window = tail[-DECAY_DAYS:]
    xs = list(range(DECAY_DAYS))
    ys = [math.log(v + 1) for v in window]
    slope, _intercept, _r2 = linfit(xs, ys)
    return slope < DECAY_SLOPE


def project_30(level, rate):
    """Visits the next 30 days at a constant daily growth rate."""
    if rate <= 0.0:
        return level * HORIZON_DAYS
    growth = 1.0 + rate
    return level * sum(growth ** k for k in range(1, HORIZON_DAYS + 1))


def stay_bonus(game, visits):
    """Small bonuses for favorites share and session length.

    Breakout launches keep players better: median fav ratio 0.065 vs
    0.044, median session 19.5 vs 12.1 minutes. Both terms are clipped
    so neither can dominate the growth signal.
    """
    fav_ratio = (game["favorites"] / visits) if visits > 0 else 0.0
    if fav_ratio <= 0.0:
        fav_term = -1.0
    else:
        fav_term = clip(math.log10(fav_ratio / FAV_REF), -1.0, 1.0)
    session_term = clip((game["avg_session_min"] - SESSION_REF) / SESSION_REF,
                        -1.0, 1.0)
    return FAV_WEIGHT * fav_term + SESSION_WEIGHT * session_term


def score_game(game):
    """Score one eligible game, or None when it carries no signal.

    The score is log10(projected 30-day visits / visits still needed
    to reach 100,000), plus a favorites bonus and a session bonus.
    """
    visits = game["visits"]
    if visits >= MAX_VISITS:
        return None
    daily = [int(v) for v in game["daily_visits"]]
    tail = nonzero_tail(daily)
    nz = len(tail)
    if nz == 0:
        return None
    fitted = winsorize(tail)

    # Winsorized level anchor: mean of the last 3 winsorized days
    # (or fewer when the tail is short). The fitted level is clamped
    # against this anchor, never against the raw spike-prone mean.
    anchor = sum(fitted[-3:]) / len(fitted[-3:])

    if nz <= LAUNCH_NZ:
        # A launch's rate is unidentifiable from <= 3 points: use the
        # prior, and the mean of its (winsorized) nonzero days as level.
        rate = LAUNCH_PRIOR
        level = sum(fitted) / nz
    else:
        xs = list(range(nz))
        ys = [math.log(v + 1) for v in fitted]
        slope, intercept, r2 = linfit(xs, ys)
        rate = math.exp(slope) - 1.0
        if r2 < R2_DAMP_BELOW:
            rate *= r2 / R2_DAMP_BELOW
        if rate < 0.0:
            rate = 0.0
        cap = RATE_CAP_STRONG if (r2 >= STRONG_R2 and nz >= STRONG_NZ) else RATE_CAP
        if rate > cap:
            rate = cap
        # Fitted last-day level: the line's value at the final day.
        level = math.exp(intercept + slope * (nz - 1)) - 1.0
        if decayed(tail):
            rate = 0.0

    level = clip(level, 0.5 * anchor, 2.0 * anchor)
    if level <= 0.0:
        return None

    projected = project_30(level, rate)
    need = BREAKOUT_TARGET - visits
    score = math.log10(projected / need) + stay_bonus(game, visits)
    return score


def pick_threshold(scored):
    """Per-pick score threshold for this snapshot's week kind.

    A week with at least VIRAL_COUNT games scoring >= LOOSE_THRESHOLD
    looks viral (11-18 breakouts, denominator fixed at 10 ranks, so
    extra picks are cheap): loosen the threshold so the list can fill.
    """
    strong = sum(1 for score, _gid in scored if score >= LOOSE_THRESHOLD)
    if strong >= VIRAL_COUNT:
        return LOOSE_THRESHOLD
    return PICK_THRESHOLD


def rank_snapshot(snapshot):
    """Rank one snapshot's games; returns the list of picked ids."""
    scored = []
    for game in snapshot.get("games", []):
        score = score_game(game)
        if score is not None:
            scored.append((score, str(game["id"])))
    if not scored:
        return []
    best = max(score for score, _gid in scored)
    if best < GATE:
        # No game clears the gate: on a no-breakout week the empty
        # list scores 1 and any pick scores 0.
        return []
    threshold = pick_threshold(scored)
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [gid for score, gid in scored if score >= threshold][:MAX_PICKS]


def main(argv):
    """Read /input/<id>.in, write {"ranked": [...]} to /output/<id>.out."""
    if len(argv) != 2:
        sys.stderr.write("usage: main.py <case-id>\n")
        return 2
    case_id = argv[1]
    in_path = os.path.join("/input", case_id + ".in")
    out_path = os.path.join("/output", case_id + ".out")
    with open(in_path, "r", encoding="utf-8") as handle:
        snapshot = json.load(handle)
    ranked = rank_snapshot(snapshot)
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump({"ranked": ranked}, handle)
        handle.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
