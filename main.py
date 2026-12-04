"""Undervisited Radar: rank the next Roblox breakout.

Reads one snapshot JSON from /input/<id>.in and writes {"ranked": [...]} to
/output/<id>.out. The ranked list holds at most 10 eligible games (visits <
25,000) most likely to pass 100,000 visits within the 30 days after the
snapshot, likeliest first. An empty list is written when no game clears the
confidence gate (a week where nothing broke out scores 1 only for []).

Method: for each eligible game, fit a log-linear trend to the nonzero tail of
its 14 daily visit counts (leading zeros are pre-release days and must not
enter the fit; a one-day spike is winsorized away), damp the growth rate by
fit quality, cap it, project the next 30 days geometrically, and score by
log10(projected / needed) plus small favorites-share and session-length
bonuses. See BUILD-NOTES.md for the calibration on the 12 practice snapshots.
Pure stdlib, no network, no randomness: fully deterministic.
"""

import json
import math
import os

INPUT_DIR = "/input"
OUTPUT_DIR = "/output"

MAX_PICKS = 10
ELIGIBLE_VISITS = 25000
BREAKOUT_VISITS = 100000
HORIZON_DAYS = 30

# Calibrated on the 12 practice snapshots (see BUILD-NOTES.md).
RATE_CAP = 0.15        # max daily growth rate credited, per day
R2_DAMP = 0.5          # below this fit quality, shrink the rate by R2 / R2_DAMP
LAUNCH_RATE = 0.05     # prior daily growth for games with <= 3 nonzero days
LAUNCH_MAX_NZ = 3
FAV_WEIGHT = 0.6       # weight on log10(fav_ratio / 0.05), clipped to [-1, 1]
SESS_WEIGHT = 0.15     # weight on (avg_session_min - 12) / 12, clipped to [-1, 1]
GATE_SCORE = 0.65      # best score must reach this, else answer []
PICK_SCORE = 0.65      # per-pick threshold on a normal-looking week
LOOSE_SCORE = 0.3      # per-pick threshold on a viral-looking week
LOOSE_COUNT = 8        # games scoring >= LOOSE_SCORE that mark a viral week
LOOSE_MARK = 0.3       # the score level counted for the viral-week test


def _clip(value, low, high):
    if value < low:
        return low
    if value > high:
        return high
    return value


def tail_features(daily):
    """Log-linear fit over the nonzero tail of the daily counts.

    Returns (nz, slope, r2, fitted_last, last3_mean). Leading zeros are days
    before release; they carry no growth signal and would fake a steep slope.
    The tail is winsorized at 3x its median so a one-day spike cannot inflate
    the fitted level.
    """
    nz = 0
    for value in reversed(daily):
        if value > 0:
            nz += 1
        else:
            break
    if nz == 0:
        return 0, 0.0, 0.0, 0.0, 0.0
    tail = daily[len(daily) - nz:]
    ordered = sorted(tail)
    median = ordered[len(ordered) // 2]
    cap = max(3 * median, 50)
    winsorized = [value if value <= cap else cap for value in tail]
    n = len(winsorized)
    xs = list(range(n))
    ys = [math.log(value + 1) for value in winsorized]
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    var_x = sum((x - mean_x) ** 2 for x in xs)
    cov = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
    slope = cov / var_x if var_x else 0.0
    intercept = mean_y - slope * mean_x
    ss_tot = sum((y - mean_y) ** 2 for y in ys)
    ss_res = sum((y - (intercept + slope * x)) ** 2 for x, y in zip(xs, ys))
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else 0.0
    fitted_last = math.exp(intercept + slope * (n - 1)) - 1.0
    last3 = sum(tail[-3:]) / min(3, n)
    return nz, slope, r2, fitted_last, last3


def projected_visits(level, rate):
    """Visits over the next HORIZON_DAYS if daily visits keep growing at rate.

    A flat game (rate <= 0) is projected at its current level; a growing game
    compounds daily, which is what lets a ~1,000/day game reach +75k in a
    month at a sustained ~5%/day.
    """
    if rate <= 0.0:
        return level * HORIZON_DAYS
    growth = 1.0 + rate
    return level * sum(growth ** k for k in range(1, HORIZON_DAYS + 1))


def breakout_score(game):
    """Calibrated log-odds-ish score that a game breaks out in 30 days."""
    visits = game["visits"]
    daily = game["daily_visits"]
    nz, slope, r2, fitted_last, last3 = tail_features(daily)
    if nz == 0 or last3 <= 0:
        return None
    if nz <= LAUNCH_MAX_NZ:
        # Too little history to estimate a rate: use the launch prior and the
        # mean of the observed days as the level.
        rate = LAUNCH_RATE
        level = last3
    else:
        rate = math.exp(slope) - 1.0
        if r2 < R2_DAMP:
            rate *= r2 / R2_DAMP
        rate = _clip(rate, 0.0, RATE_CAP)
        level = fitted_last
        if level > 2.0 * last3:
            level = 2.0 * last3
        if level < 0.5 * last3:
            level = 0.5 * last3
    projected = projected_visits(level, rate)
    need = BREAKOUT_VISITS - visits
    score = math.log10(max(projected, 1.0) / need)
    favorites = game["favorites"]
    fav_ratio = favorites / visits if visits else 0.0
    score += FAV_WEIGHT * _clip(math.log10(max(fav_ratio, 0.005) / 0.05), -1.0, 1.0)
    score += SESS_WEIGHT * _clip((game["avg_session_min"] - 12.0) / 12.0, -1.0, 1.0)
    return score


def pick_threshold(scored):
    """Per-pick score threshold for this snapshot.

    A viral week (many games clearing LOOSE_MARK) has 11-18 breakouts, so its
    score denominator is fixed at 10 ranks and extra picks are cheap: loosen
    the threshold and fill up to 10. A normal or quiet week keeps the strict
    threshold, because every extra pick past the breakout count dilutes the
    score. The empty-list gate lives in rank_games, not here.
    """
    strong = sum(1 for score, _ in scored if score >= LOOSE_MARK)
    if strong >= LOOSE_COUNT:
        return LOOSE_SCORE
    return PICK_SCORE


def rank_games(games):
    """Return the ranked pick list for one snapshot (possibly empty)."""
    scored = []
    for game in games:
        if game["visits"] >= ELIGIBLE_VISITS:
            continue
        if not isinstance(game.get("daily_visits"), list) or not game["daily_visits"]:
            continue
        score = breakout_score(game)
        if score is None:
            continue
        scored.append((score, str(game["id"])))
    if not scored:
        return []
    # Highest score first; id breaks ties so the order is deterministic.
    scored.sort(key=lambda item: (-item[0], item[1]))
    if scored[0][0] < GATE_SCORE:
        # Nothing looks like a breakout: an empty list is the only answer
        # that can score on a week where nothing broke out.
        return []
    threshold = pick_threshold(scored)
    return [game_id for score, game_id in scored if score >= threshold][:MAX_PICKS]


def main():
    in_files = sorted(
        name for name in os.listdir(INPUT_DIR) if name.endswith(".in")
    )
    if not in_files:
        return
    in_name = in_files[0]
    case_id = in_name[: -len(".in")]
    with open(os.path.join(INPUT_DIR, in_name), "r", encoding="utf-8") as handle:
        snapshot = json.load(handle)
    ranked = rank_games(snapshot.get("games", []))
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    out_path = os.path.join(OUTPUT_DIR, case_id + ".out")
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump({"ranked": ranked}, handle)
        handle.write("\n")


if __name__ == "__main__":
    main()
