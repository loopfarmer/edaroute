# edaroute

A PCB router that treats placement, routing and RF/EMI constraints as one problem. Its two main ideas:

- **Find problems early.** A placement is scored by what it will cost to route before any router runs.
- **Split the board into regions.** Each region routes on its own, and neighbouring regions negotiate the points where nets cross their shared boundary.

[edaloop](https://github.com/loopfarmer/edaloop) remains the authority on whether a board is right: its checks, gate and ledger. edaroute produces boards for edaloop to judge. edaloop's placement critic (`edaloop critic`, `placement.py`) is edaroute's cost function for placement.

## Why

On one five-arm RF combiner board, every expensive problem could already be seen in the pads:
- caps out of pin order left a pin that no routing order could reach;
- mixer RF lines were forced 50–100 % over their floor around other pads;
- I2C had to cross an RF line beside a limiter.

Each took an hour of routing, or a full check run after one, to discover. Freerouting couldn't finish the board at all, because it tried to fan out 486 ground pins that the pours already connect.

## Plan

1. **Testbench.** `edaroute bench` scores every Cypress PCB benchmark the same way: HPWL, spanning-tree wirelength, net crossings, RUDY. Where Cypress ships a routed board, it also reports routed length and vias. It's working now. Every later step has to move these numbers.
2. **Constraint-aware placement on Cypress.** Add edaloop's critic terms to Cypress's GPU placer (DREAMPlace) as extra cost terms:
   - RF length over floor;
   - dedicated-pin escape order;
   - nets crossing RF lines near limiters;
   - RUDY overflow.

   Cypress already handles PCB specifics: polygonal parts, two sides, rotation. Then run constrained Monte Carlo or parallel tempering over its placements, ranked by the critic.
3. **Partition.** Split the netlist into clusters (KaHyPar or TritonPart). RF chains stay whole, and a decoupling part stays with its pin. Floorplan the clusters.
4. **Coarse routing with priced boundaries.** Divide the board into regions of known capacity, as tscircuit's capacity mesh does. Assign each net its crossing points on region boundaries using PathFinder prices (McMurchie and Ebeling, 1995), which rise on any slot more than one net wants.
5. **Parallel regions.** Each region is placed and routed on its own with its boundary crossings fixed, using KiCadRoutingTools inside the region. A region that fails reports which boundary slots blocked it. Those slots' prices go up, and step 4 runs again. edaloop's checks run on each finished region.

LLM agents work at the edges of this loop, not in it: writing constraints and floorplan intent, and explaining a region that won't converge. The negotiation itself is numeric.

## Layout

| Path | What |
|---|---|
| `src/edaroute/bookshelf.py` | Reads UCLA Bookshelf placements (Cypress's benchmark format) |
| `src/edaroute/bench.py` | The testbench: placement metrics per benchmark, plus the routed baseline where one exists |
| `scripts/fetch_third_party.sh` | Clones Cypress at its pinned commit into `third_party/` (git ignores it) |
| `third_party/Cypress` | NVlabs Cypress, Apache-2.0: GPU PCB placement on DREAMPlace, and its benchmark suites |

## Use

```bash
scripts/fetch_third_party.sh
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/edaroute bench
.venv/bin/pytest
```

`edaroute bench` writes `results/baseline.json`.

## What the numbers are

- **Units are assumed.** Bookshelf coordinates are integers. They're read as 0.1 mm because an 0402 comes out as 5 × 10 units, but the files don't say so. See `UNIT_MM`.
- **The two suites are different designs under the same names.**
  - `released` is the 20 boards in `benchmarks/`.
  - `routed` is the ten in `artifacts/benchmarks/`.
  - The routed KiCad boards also carry their own, much tighter placement, so their routed length is a baseline for routing those boards. It isn't comparable with the HPWL of the `.pl` scored beside it.
- **RUDY and spanning-tree lengths read low.** They are the least wire a net can use.

## Not built yet

Cypress itself isn't built here yet. DREAMPlace builds with CMake, and its GPU path needs CUDA, which this Mac doesn't have. It can build CPU-only, or in Cypress's Dockerfile. Steps 2 to 5 are all still to do.
