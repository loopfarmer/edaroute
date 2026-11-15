# KiCad to Bookshelf and back, with net classes

`edaroute export` turns a placed `.kicad_pcb` into a Bookshelf design that Cypress can place. Each net is put in a class, and each class gets a weight Cypress uses.

```bash
.venv/bin/edaroute export board.kicad_pcb results/export/board \
    --chains chains.yaml --classes classes.yaml --fixed '^J'
scripts/run_cypress.sh results/export/board/board.aux
```

It writes `board.aux`, `.nodes`, `.nets`, `.pl`, `.scl` and `.wts`, plus `board.classes.json`. That last file records each net's class, any renamed nets or parts, the held parts, and the board origin.

## Net classes

| Class | Which nets | Default weight |
|---|---|---|
| `rf` | the chain spec's nets (edaloop's chains YAML), plus any listed under `rf` | 4 |
| `clock` | names matching the clock pattern (`clk`, `clock`, `xtal`, `osc`, `sck`, `scl`…), plus any listed under `clock` | 2 |
| `ground` | names matching the ground pattern (`GND`, `AGND`, `VSS`…): left out, since the pours connect them | — |
| `signal` | everything else | 1 |

A classes YAML can override any of it:

```yaml
rf: [LO_DIST]
clock: [ADC_SYNC]
clock_pattern: '(?i)(clk|clock|xtal)'
weights: {rf: 6, clock: 3}
```

The weights go to Cypress in the `.wts` file. A weight above 1 pulls that net shorter in Cypress's wirelength term; Cypress also multiplies in its own small pin-count weights (RISA). Weights only shorten nets. They don't keep a clock away from an RF line: that needs a crossing term between classes, which is still to do.

## Conventions

These follow Cypress's own converter (`pcb-util/bookshelf_converter.py`) and its benchmarks:
- **Units and origin.** Integer units of 0.1 mm, with the board outline's lower-left corner at the origin.
- **Rotation is baked in.** A part's size is its courtyard's box as placed, or its pads' box plus 0.25 mm where it has no courtyard. Its `.pl` orientation says only which side it's on: N on top, FN on the bottom. So in Cypress's output, W means a quarter turn from the board's own placement.
- **Pin offsets** are from the centre of the part's box.

Differences from Cypress's converter:
- **y is flipped,** since Bookshelf y points up and KiCad's down. The files show the board from the top, not its mirror image.
- **Bottom-side x offsets are negated.** Cypress mirrors an FN part's offsets in x when it reads them, so the export pre-mirrors them. Cypress's converter writes them as they are, which leaves a bottom part's pins mirrored.
- **Names are kept, not anonymized.** A name the Bookshelf lexer reads as a keyword gets a trailing `_`: the combiner's I²C clock `SCL` is the `.scl` file type. Renames are recorded in `classes.json`.
- **Some parts are held still:** locked footprints, parts with no connected pads, and any whose reference matches `--fixed`.

KiCad pad positions come from edaloop's pad transform, which was validated against pcbnew. `kicad.py` holds a copy of it.

## Checks

- **Pins:** on the combiner, read back through the Bookshelf reader, all 609 exported pins land within 0.069 mm of their KiCad pads. That residue is the rounding of positions to whole 0.1 mm units. `tests/test_export.py` checks the same on a small board with a part on each side, at 90° and 30°.
- **Weights:** Cypress reads them. The combiner's RF nets come out at 4 (up to 4.9 with RISA), its clocks at 2.6 and the rest at 1–2.2.

## The combiner, placed

The board is 278 parts: 9 connectors held with `--fixed '^J'`, 95 RF nets from `chains_full.yaml`, and 2 clocks, `DSA_CLK` and `SCL`. Cypress placed it in 5 s on 8 threads. Global placement converged at iteration 387, and rotation turned 71 parts. Every part is inside the outline, no two overlap, and the connectors didn't move.

Wirelength against the board's own placement:

| Class | Board's own | Cypress |
|---|---|---|
| RF | 640 mm | 513 mm (0.80×) |
| Clock | 355 mm | 179 mm (0.50×) |
| Signal | 2,823 mm | 1,607 mm (0.57×) |

That doesn't make the placement better for RF: Cypress knows nothing of chain order, escape, or the critic's limiter rule. The critic below shows how it falls short.

## Back to KiCad

```bash
.venv/bin/edaroute import board.kicad_pcb results/cypress/board/board.gp.pl \
    results/export/board/board.classes.json results/export/board/board_cypress.kicad_pcb
```

`import` writes a copy of the board with each moved part at its new position and turn:
- **Only placement numbers change.** For each moved part it rewrites the footprint's own `(at …)`, and for a turned part each pad's and property's angle too: KiCad stores those absolute, the footprint's rotation included. Local positions stay as they are.
- **Routing is removed** (tracks, vias and zone fills), since it no longer fits; `--keep-routing` keeps it.
- **Unmoved parts are left alone.** A part that hasn't turned and is within the export's 0.1 mm rounding of where it was isn't touched. Importing the board's own placement writes the file back byte for byte; the tests check that, and so did a run on the combiner.

It then re-reads the written board and reports the largest distance between a pad and where the placement puts its pin. On the combiner that was 62 µm, over 269 moved parts, 71 of them turned. KiCad opens the result, and its DRC finds no courtyard overlaps or clearance errors, only silkscreen findings, plus the unconnected items left by removing the routing.

## The critic on Cypress's combiner

edaloop's placement critic, with the board's `chains_full.yaml`:

| | Board's own | Cypress |
|---|---|---|
| Critic cost | 39.4 | 281.0 |
| RF length, estimated | 609 mm | 494 mm |
| RF hops over their floor | 7 of 95 | 25, plus 1 with no path |
| RF length over floor | 17 mm | 202 mm |
| Escape problems | 2 | 13 |
| RF crossings | 62 | 68 |

Cypress's RF nets are shorter, but it puts them in each other's way: IF_DL has no path once the shorter RF lines are laid. It also ignores pin order. The step attenuators' (U11, U19, U27, U35, U42) serial-input resistors and ACG capacitors land on the far side of other pins, or out of pin order, so their escapes cross. Those are the critic's terms, still to be added to Cypress's objective.

Getting the board through Cypress needed one fork fix: `PlaceDB` crashed on any design with a fixed part, and none of the benchmarks has one.
