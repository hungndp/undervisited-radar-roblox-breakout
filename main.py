"""Undervisited Radar v2: rank the next Roblox breakout.

Reads one snapshot JSON from /input/<id>.in and writes {"ranked": [...]} to
/output/<id>.out. The ranked list holds at most 10 eligible games (visits <
25,000) most likely to pass 100,000 visits within the 30 days after the
snapshot, likeliest first. An empty list is written when no game clears the
confidence gate (a week where nothing broke out scores 1 only for []).

Method (v2 changes vs v1 are marked [v2]):
for each eligible game, fit a log-linear trend to the nonzero tail of its 14
daily visit counts (leading zeros are pre-release days and must not enter the
fit; a one-day spike is winsorized away), damp the growth rate by fit
quality, cap it, project the next 30 days geometrically, and score by
log10(projected / needed) plus small favorites-share and session-length
bonuses.

[v2] The projection level uses the WINSORIZED last-3-day mean, not the raw
one: v1 clamped the level to [0.5x, 2x] the raw last-3 mean, so a spike in
the last 3 days inflated the level up to ~7x (a flat ~200/day game that
spiked to ~5,000/day scored like a real grower). Winsorizing the level
removes those false positives without touching steady growers.

[v2] A decay rule: when the raw last-5-day log slope is strongly negative
(< -0.12/day) the growth has already turned, so the credited rate is 0
instead of the full-tail slope. This catches spike-then-decay shapes
(a mid-tail spike followed by falling days) that the full-tail fit still
credits.

[v2] A conditional rate cap: a steep slope is credited up to 0.18/day
(instead of 0.15) only when it is well estimated -- R^2 >= 0.90 over at
least 8 nonzero days. A 4-day fit can show R^2 ~0.90 by luck (the two
no-breakout weeks each have such a game), so short tails stay capped.

[v2] The viral-week test counts 6 strong games instead of 8: after the
spike fixes remove false positives, a real multi-breakout week shows
6 strong games, and 8 would re-tighten the pick threshold and throw out
true breakouts sitting just under the strict gate.

Pure stdlib, no network, no randomness: fully deterministic.

Validation on the 12 practice snapshots (kit checker, corrected nDCG):
mean 0.751, 11/12 pass at the 0.4 bar, all 3 no-breakout weeks correct
(empty list). Per case: p01 0.00 (unwinnable with this ranking -- its only
pickable breakout sits behind a 4-day launch that looks identical), p02
1.00, p03 0.77, p04 0.60, p05 0.49, p06 0.65, p07 0.71, p08 0.94, p09 0.85,
p10-p12 1.00. v1 scored 0.685 on the same set. The v2 config was selected
by leave-one-snapshot-out over a small candidate family: the chosen config
won in all 12 folds, LOSO mean 0.751, and neighbouring configs score
0.731-0.751, so this is a plateau, not a tuned spike. Runtime ~0.05 s/case.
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

# Calibrated on the 12 practice snapshots (see V2-NOTES.md).
RATE_CAP = 0.15        # max daily growth rate credited, per day
RATE_CAP_HI = 0.18     # higher cap for a well-estimated steep slope
CAP_R2 = 0.90          # fit quality needed for the higher cap
CAP_NZ_MIN = 8         # nonzero days needed for the higher cap
R2_DAMP = 0.5          # below this fit quality, shrink the rate by R2 / R2_DAMP
LAUNCH_RATE = 0.05     # prior daily growth for games with <= 3 nonzero days
LAUNCH_MAX_NZ = 3
DECAY_SLOPE = -0.12    # raw last-5-day log slope below this means growth turned
FAV_WEIGHT = 0.6       # weight on log10(fav_ratio / 0.05), clipped to [-1, 1]
SESS_WEIGHT = 0.15     # weight on (avg_session_min - 12) / 12, clipped to [-1, 1]
GATE_SCORE = 0.65      # best score must reach this, else answer []
PICK_SCORE = 0.65      # per-pick threshold on a normal-looking week
LOOSE_SCORE = 0.3      # per-pick threshold on a viral-looking week
LOOSE_COUNT = 6        # games scoring >= LOOSE_SCORE that mark a viral week
LOOSE_MARK = 0.3       # the score level counted for the viral-week test


def _clip(value, low, high):
    if value < low:
        return low
    if value > high:
        return high
    return value


def _loglin_slope(xs, ys):
    """Least-squares slope, R^2 and intercept of log counts vs day index."""
    n = len(xs)
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    var_x = sum((x - mean_x) ** 2 for x in xs)
    cov = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
    slope = cov / var_x if var_x else 0.0
    intercept = mean_y - slope * mean_x
    ss_tot = sum((y - mean_y) ** 2 for y in ys)
    ss_res = sum((y - (intercept + slope * x)) ** 2 for x, y in zip(xs, ys))
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else 0.0
    return slope, r2, intercept


def tail_features(daily):
    """Growth features from the nonzero tail of the daily counts.

    Leading zeros are days before release; they carry no growth signal and
    would fake a steep slope, so only the trailing nonzero run is fitted.
    The tail is winsorized at 3x its median so a one-day spike cannot
    inflate the fitted level or slope. Returns None for an all-zero series.
    """
    nz = 0
    for value in reversed(daily):
        if value > 0:
            nz += 1
        else:
            break
    if nz == 0:
        return None
    tail = daily[len(daily) - nz:]
    ordered = sorted(tail)
    median = ordered[len(ordered) // 2]
    cap = max(3 * median, 50)
    winsorized = [value if value <= cap else cap for value in tail]
    n = len(winsorized)
    ys = [math.log(value + 1) for value in winsorized]
    slope, r2, intercept = _loglin_slope(list(range(n)), ys)
    fitted_last = math.exp(intercept + slope * (n - 1)) - 1.0
    # Level base: the winsorized last-3 mean. Using the raw last-3 mean here
    # would let a spike in the final days set the level (see module docstring).
    last3 = sum(winsorized[-3:]) / min(3, n)
    # Raw recent slope over the last 5 days of the UNwinsorized tail: a
    # spike-then-decay shape shows up here even though winsorizing flattens
    # it out of the fitted slope.
    m = min(5, n)
    raw_ys = [math.log(value + 1) for value in tail[-m:]]
    recent_raw = _loglin_slope(list(range(m)), raw_ys)[0] if m >= 2 else slope
    return {
        "nz": nz,
        "slope": slope,
        "r2": r2,
        "fitted_last": fitted_last,
        "last3": last3,
        "recent_raw": recent_raw,
    }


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
    feats = tail_features(daily)
    if feats is None or feats["last3"] <= 0:
        return None
    nz = feats["nz"]
    last3 = feats["last3"]
    if nz <= LAUNCH_MAX_NZ:
        # Too little history to estimate a rate: use the launch prior and the
        # mean of the observed days as the level.
        rate = LAUNCH_RATE
        level = last3
    else:
        rate = math.exp(feats["slope"]) - 1.0
        if feats["r2"] < R2_DAMP:
            rate *= feats["r2"] / R2_DAMP
        # Trust a steep slope further only when it is well estimated: many
        # nonzero days and a tight fit. A short tail can look steep by luck.
        cap = RATE_CAP_HI if (feats["r2"] >= CAP_R2 and nz >= CAP_NZ_MIN) else RATE_CAP
        rate = _clip(rate, 0.0, cap)
        level = feats["fitted_last"]
        if level > 2.0 * last3:
            level = 2.0 * last3
        if level < 0.5 * last3:
            level = 0.5 * last3
        if feats["recent_raw"] < DECAY_SLOPE:
            # The last days are falling fast: whatever the full tail says,
            # this game's growth has already turned, so credit no growth.
            rate = 0.0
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
        # that can score on a week where nothing broke out. The gate is
        # deliberately kept at 0.65 even though the v2 fixes only lower
        # scores: on the practice no-breakout weeks the best v2 score is
        # 0.36-0.53, so the gate still sits in the gap, and lowering it
        # would only admit spike-shaped games on quiet weeks.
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
