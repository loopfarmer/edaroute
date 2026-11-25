# Refining a placement with the critic

`edaroute refine` improves a placed KiCad board by local moves, each kept only if edaloop's placement critic scores the board better. It works on the board as KiCad has it, so the critic judges exactly what will be routed.

```bash
.venv/bin/edaroute refine board.kicad_pcb [chains.yaml] refined.kicad_pcb \
    --edaloop /path/to/edaloop --fixed '^J' --budget 600 [--zones refill|strip|keep] [--strip-routing]
```

The chain spec is edaloop's; without one, refine takes `chains_board.yaml` beside `board.kicad_pcb`, which is what `edaloop build` writes, and stops (exit code 2) if that isn't there. The output must be a `.kicad_pcb`, so forgetting it can't overwrite the chain spec.

It needs edaloop's placement critic (`edaloop.placement`). Either install edaloop into the same environment (`pip install -e /path/to/edaloop`, or the `refine` extra, `pip install 'edaroute[refine]'`), put its `src` on `PYTHONPATH`, or name its repository (or `src`) with `--edaloop PATH`. Without it, refine stops before doing anything and says so, with exit code 2. It writes `refined.kicad_pcb`, plus `refined.kicad_pcb.refine.json` with the start and end costs and metrics, and every move it kept.

## The report

`refined.kicad_pcb.refine.json` holds:
- `chains`: the chain spec used.
- `start_cost`, `start`: the critic's cost and metrics on the board as given; `cost`, `metrics`: on the refined board.
- `kept`: every move kept, in order. Each has its `pass`, its `kind` (`nudge`, `turn` or `swap`), `cost_before` and `cost_after`, and its `parts`: for each part it changed, `ref`, `dx` and `dy` (mm, how far the part's outline centre moved, on the board's axes, y down), `rotation` (degrees counter-clockwise seen from the top, about that centre), and where the part ended up, `x`, `y` and `quarter_turns` from its original rotation.
- `moved` and `placements`: the parts that moved, and where each ended up.
- `zones`: what was done to the zone fills (below). `seconds`: how long it took.

The costs chain: the first move's `cost_before` is `start_cost`, each move's `cost_after` is the next one's `cost_before`, and the last one's is `cost`. The log names each move the same way (`pass 1: C9 nudge (+0.5, +0) mm: cost 20.4 -> 19.4`).

**Replaying a run.** `edaroute replay board.kicad_pcb refined.kicad_pcb.refine.json replayed.kicad_pcb` applies the kept moves to the board, one by one from its own placement, and writes the same board refine did, without running the critic. It stops if a move doesn't land where the report says, which means it's not the board that was refined.

## How it searches

Each pass takes the parts the critic's findings name, costliest kind of finding first: blocked RF hops, then hops over their floor, then escapes. An RF finding names its net, and all of that net's parts count; an escape finding names its parts. For each part it tries:
- **nudges** of 0.25, 0.5, 1 and 2 mm along each axis;
- **turns** of a quarter, a half and three-quarters about the part's centre;
- **swaps** with parts of the same footprint, on the same side, within 6 mm, which is how a row of capacitors gets back into pin order.

A move is **legal** when the part's courtyard box stays inside the board outline and overlaps no other part's courtyard on its side, or no more of them than it did before. Locked footprints and any matching `--fixed` stay put.

The legal moves are scored by the full critic, in parallel worker processes, and the best is kept if it lowers the cost. Passes repeat until one keeps nothing, or the budget runs out. The moved parts are written with the same footprint edit `import` uses, so nothing else in the file changes, except the zone fills.

**Zone fills.** A pour filled before the moves overlaps the pads that moved into it, and KiCad's DRC then reports clearance and solder-mask-bridge errors in it that a refill makes vanish (10 and 8 of them on one refined board). So refine doesn't leave old fills in its output. By default (`--zones refill`) KiCad refills every zone and saves the board, through `kicad-cli pcb drc --refill-zones --save-board`; KiCad rewrites the file in its own format as it saves. If kicad-cli is missing (set `KICAD_CLI` to point at it) or fails, the fills are stripped instead. `--zones strip` always strips them, keeping the zone outlines, and KiCad refills them when the board is opened or checked with `--refill-zones`. `--zones keep` leaves the old fills, stale. The report's `zones` entry says which happened, and why when they were stripped.

**A capped path search.** The critic's path search for an RF hop is capped at 2 million cells, and a hop that hits the cap counts as blocked. Without the cap, a blocked hop on a bad placement can take the critic hours. Below the cap it makes no difference.

## On the combiner

8 minutes each, 7 critic processes. Cypress's placement is seed 1002, single-threaded, imported with `edaroute import`.

| | Cypress | Cypress, refined | Hand placement | Hand, refined |
|---|---|---|---|---|
| Critic cost | 251.6 | **44.6** | 39.4 | **27.7** |
| RF estimate | 519 mm | 576 mm | 608 mm | — |
| RF hops over floor | 24 | 8 | 7 | 10 |
| Blocked RF hops | 1 | 0 | 0 | 0 |
| RF length over floor | 178 mm | 24 mm | 17 mm | 5 mm |
| Escape problems | 12 | 2 | 2 | 2 |
| RF crossings | 67 | 55 | 62 | 63 |
| Parts moved | | 62, over 9 passes | | 8, in 1 pass |

- **Cypress's placement ends near the hand placement's** after 8 minutes. Its blocked hop and 10 of its 12 escape problems are gone.
- **The hand placement improves too.** It moves the 4 mixers and the filter before each, cutting RF excess from 17 to 5 mm. More hops end up slightly over their floor (10 against 7): the critic only costs length beyond 5% over a hop's floor, so it trades a few small overages for less total excess.
- **KiCad's DRC** finds no courtyard or clearance errors in either refined board, only silkscreen.
- **The critic was slower on the hand placement:** about 14 s per evaluation, against 1.5 s on Cypress's. So the search finished only one pass there.

The critic judges RF paths, escapes, crossings and congestion, nothing else. Moving the mixers and filters is right by those measures. Whether it suits their supply decoupling, shielding or heat is for a person to check.
