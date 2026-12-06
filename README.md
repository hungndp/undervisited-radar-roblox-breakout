# Undervisited Radar — Roblox Breakout Forecaster

[![make.fun · u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4](https://make.fun/badge/u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4.svg)](https://make.fun/bounty/u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4?utm_source=github&utm_medium=readme&utm_campaign=u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4)
[![rank](https://make.fun/badge/u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4/hungndp/undervisited-radar-roblox-breakout/rank.svg)](https://make.fun/bounty/u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4)
[![reward](https://make.fun/badge/u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4/hungndp/undervisited-radar-roblox-breakout/reward.svg)](https://make.fun/bounty/u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4?utm_source=github&utm_medium=readme&utm_campaign=u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4)

A make.fun bounty entry for [Undervisited Radar: Rank the Next Roblox Breakout](https://make.fun/bounty/u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4).

## What it does

`main.py` reads one snapshot of Roblox game records from `/input/<id>.in` and
writes a ranked shortlist of at most 10 game ids to `/output/<id>.out` — the
eligible games (under 25,000 total visits) most likely to pass 100,000 visits
within the 30 days after the snapshot, likeliest first.

## How it ranks

For each eligible game it fits a log-linear trend to the **nonzero tail** of its
14 daily visit counts (leading zeros are pre-release days; a one-day spike is
winsorized away so it cannot fake growth), damps the growth rate by fit
quality, caps it at 15%/day (18%/day for a well-estimated steep slope), and projects the next 30 days geometrically. The projection level uses the winsorized last-3-day mean, and a sharply falling recent slope zeroes the credited rate.
The score is `log10(projected / needed)` plus small favorites-share and
session-length bonuses — staying power shows, noisily, in both.

Two gates protect the score:

- **Empty-list gate:** if no game scores at least 0.65, the answer is `[]`.
  On a week where nothing broke out, any pick scores 0 and only `[]` scores 1.
- **Viral loosening:** if 6+ games score at least 0.3 the week looks viral
  (11–18 breakouts, denominator fixed at 10 ranks), so the per-pick threshold
  drops to 0.3 and the list fills up to 10. Otherwise only games above 0.65
  are listed — never padded to 10.

## Results on the 12 practice snapshots

Mean nDCG-style score **0.751** (v2; v1 scored 0.685), **11/12 pass at the 0.4 bar**, all 3
no-breakout weeks correctly answered with an empty list. The naive baseline
(top-10 eligible by last-day visits) scores 0.059 and passes 0/12. See
BUILD-NOTES.md in the competition directory for the full analysis.

## Run

```sh
python3 main.py   # reads /input/<id>.in, writes /output/<id>.out
```

Pure Python 3.13 stdlib, no network, no randomness — byte-identical output on
every run. Runs in well under 0.1 s per snapshot (2 s cap).

## License

MIT — see [LICENSE](LICENSE).

---

Built for the make.fun bounty — [Undervisited Radar: Rank the Next Roblox Breakout](https://make.fun/bounty/u-janzen-madsen-2-undervisited-radar-rank-the-next-3384a9d4?ref=ebjdb2tv)
