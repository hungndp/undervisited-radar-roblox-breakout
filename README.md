# Undervisited Radar — Roblox Breakout Forecaster

[![make.fun · u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4](https://make.fun/badge/u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4.svg)](https://make.fun/bounty/u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4?utm_source=github&utm_medium=readme&utm_campaign=u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4)
[![rank](https://make.fun/badge/u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4/hungndp/undervisited-radar-roblox-breakout/rank.svg)](https://make.fun/bounty/u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4)
[![reward](https://make.fun/badge/u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4/hungndp/undervisited-radar-roblox-breakout/reward.svg)](https://make.fun/bounty/u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4?utm_source=github&utm_medium=readme&utm_campaign=u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4)

A make.fun bounty entry for [Undervisited Radar: Rank the Next Roblox Breakout](https://make.fun/bounty/u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4).

## What it does

`main.py` reads one snapshot of Roblox game records from `/input/<id>.in` and
writes a ranked shortlist of at most 10 game ids to `/output/<id>.out` — the
eligible games (under 25,000 total visits) it expects to pass 100,000 visits
within the 30 days after the snapshot, likeliest first. Pure Python stdlib,
deterministic, no network, ~0.05 s per snapshot.

## Method (v2)

Per game, the entry fits a log-linear trend to the winsorized nonzero tail of
`daily_visits`, projects 30 days of compounding growth, and scores by how far
the projection clears the 100,000-visit bar, with small clipped bonuses for
favorites share and session length.

Three fixes over v1, each selected by leave-one-snapshot-out (LOSO) search on
the 12 practice snapshots:

1. **Winsorized level.** The projection level is clamped to [0.5x, 2x] the
   *winsorized* last-3-day mean (each tail day capped at 3x the tail median
   before fitting). In v1 the clamp used the raw last-3-day mean, so a flat
   game that spiked to ~3,000–8,000/day in its last 3 days got a level floor
   5–7x its true level.
2. **Decay rule.** When the raw last-5-day log slope is below −0.12/day, the
   growth rate is set to 0. A spike that sits mid-tail and is already falling
   is not growth — v1 kept crediting it through the full-tail slope.
3. **Conditional rate cap.** The daily growth cap is **0.18/day** only for
   well-fitted long tails (R² ≥ 0.90 and tail length ≥ 8); otherwise it stays
   **0.15/day**. Real steep growers (slopes 0.19–0.23, R² 0.94–0.97) are no
   longer compressed, while short-tail luck stays capped — a blanket higher
   cap floods the no-breakout weeks with 4-day-old launch picks.

Unchanged from v1: launch prior 0.05/day for tails of ≤ 3 days, R² damping
below 0.5, favorites weight 0.6, session weight 0.15, empty-list gate 0.65,
pick threshold 0.65. The viral-week loosening now triggers at **6** games
scoring ≥ 0.3 (was 8): removing the spike false positives dropped one
week's strong-game count from 8 to 6, which had switched the loosening off
and thrown out two true breakouts.

## Ideas tried and rejected (LOSO, same 12 snapshots)

- Small-nz shrinkage (rate × nz/(nz+3) for nz ≤ 5): 0.631 — hurts picked
  breakouts on p02/p07/p08.
- Soft decay (rate capped at the recent raw rate): 0.671 — hurts steady
  growers whose recent window wobbles.
- Blanket higher cap (0.18–0.25 for all): 0.534–0.568 — floods the
  no-breakout weeks with steep 4-day launches.
- Launch prior 0.08: no gain; 0.12: 0.394 — floods no-breakout weeks.
- Curvature (2nd difference of log visits): no separation (breakout median
  −0.002 vs non-breakout 0.000) — the decay rule captures the only curvature
  signal that exists.
- Favorites weight 0.8 / session weight 0.30: noise-level or worse; kept
  v1's 0.6 / 0.15.

## Validation (real kit checker, per case)

LOSO mean nDCG **0.751** over p01–p12 (v1: 0.685), **12/13 pass** at the 0.4
bar. All 3 no-breakout weeks are correct (empty list). p01 scores 0.00 — its
only pickable breakout sits behind a 4-day launch that looks like clean
growth, accepted as unwinnable with this ranking.

| case | score | bar | result | picks |
|------|-------|-----|--------|-------|
| ex1  | 1.0000 | 1.0 | PASS | 1 (g114) |
| p01  | 0.0000 | 0.4 | FAIL | 1 (g60941) |
| p02  | 1.0000 | 0.4 | PASS | 2 (both breakouts) |
| p03  | 0.7654 | 0.4 | PASS | 2 (both breakouts) |
| p04  | 0.6013 | 0.4 | PASS | 6 (3 breakouts) |
| p05  | 0.4935 | 0.4 | PASS | 6 (2 breakouts) |
| p06  | 0.6479 | 0.4 | PASS | 8 (4 breakouts) |
| p07  | 0.7137 | 0.4 | PASS | 10 (8 breakouts) |
| p08  | 0.9337 | 0.4 | PASS | 10 (9 breakouts) |
| p09  | 0.8522 | 0.4 | PASS | 10 (8 breakouts) |
| p10  | 1.0000 | 0.4 | PASS | 0 (empty — correct) |
| p11  | 1.0000 | 0.4 | PASS | 0 (empty — correct) |
| p12  | 1.0000 | 0.4 | PASS | 0 (empty — correct) |

Mean over p01–p12: **0.751**. Two runs of p08 produce byte-identical output
(deterministic — no randomness, no wall-clock or dict-order dependence).
Runtime ~0.05 s per case (cap 2 s). One-day spikes are traps by design: a
flat game with a single huge last day almost never breaks out, so any rule
keyed on last-day visits scores ~0.06 mean; the naive top-10-by-last-day
baseline scores 0.059 and passes 0/12.

## Run it

```sh
python3 main.py <case-id>   # reads /input/<case-id>.in, writes /output/<case-id>.out
```
