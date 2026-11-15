# Cypress on CPU, on macOS

edaroute builds Cypress from [loopfarmer/Cypress](https://github.com/loopfarmer/Cypress), our fork of NVlabs/Cypress. Upstream targets Linux, CUDA, PyTorch 1.x and Python 3.7–3.8, and hasn't moved since its 2025 release. The fork builds and runs on PyTorch 2, Python 3.11+, NumPy 2 and C++20, and CPU-only on macOS, including Apple silicon. It's tested on PyTorch 2.15; on macOS, PyTorch 2.5 doesn't load the ops, because its OpenMP runtime lacks a symbol Homebrew's OpenMP headers call. On macOS the ops use PyTorch's own OpenMP runtime, so only one is ever loaded. Its CPU pin-position and net-crossing ops are caught up with the CUDA ones. Its README and commit messages give each change and the reason for it.

Limbo comes from [loopfarmer/Limbo](https://github.com/loopfarmer/Limbo), branch `cypress`. That's the commit Cypress pinned, plus three fixes:
- a CMake 4 policy fix;
- gzstream's `version` file renamed, because on a case-insensitive filesystem it shadows the C++17 `<version>` header;
- lemon constructing through `std::allocator_traits`, which C++20 requires.

```bash
brew install cmake boost bison flex libomp cairo
scripts/fetch_third_party.sh
scripts/build_cypress_cpu.sh
scripts/run_cypress.sh third_party/Cypress/benchmarks/small-1/small-1.aux
.venv/bin/edaroute score third_party/Cypress/benchmarks/small-1/small-1.aux --pl results/cypress/small-1/small-1.gp.pl
```

There are two caveats on CPU:
- **Rotation is on in this config** (`enable_rotation` 1). When global placement ends, each part takes whichever quarter turn gives its nets the least wirelength. On the 20 released benchmarks, one thread, that cut wirelength by 3.3% on average, better on 16 and worse on 4, with every result legal. Any part may turn: there's no way yet to fix one part's orientation while others turn, so set `enable_rotation` to 0 for a board where orientations must stay as they are.
- **Runs repeat only on one thread.** With more than one thread, floating-point sums land in a different order each run.

## Failed placements

On these boards global placement often stalls above `stop_overflow` (0.07): at 0.08–0.27 after 1,000 iterations, however high the density weight climbs. Some parts can't be separated by the density force alone: small parts sit wholly inside large ones, held there by their nets, and identical parts stack at one spot, where their density forces cancel. Upstream Cypress then skips legalization, writes the design's own placement as its result and exits 0. At this config on one thread, 9 of the 20 released benchmarks did that.

`configs/cypress-cpu.json` sets the fork's `legalize_max_overflow` to 0.5, so a stalled global placement is legalized instead, and the macro legalizer resolves the overlaps. On 8 threads all 20 benchmarks now place, and no two parts on a side overlap in any result.

`scripts/run_cypress.sh` still exits 2 if placement fails, which now means global placement ended above 0.5 overflow or diverged.

Wirelength against each board's own placement, 8 threads, one run each (runs on more than one thread vary):

| | Boards |
|---|---|
| Better | small-1, 3, 4, 5, 7, 8, 9, 10, 12, 13, 18, 19: 0.29–0.94× |
| About the same | small-6: 1.00× |
| Worse | small-2 1.13×, 11 1.28×, 20 1.22×, 15 1.34×, 17 1.81×, 14 2.56×, 16 2.84× |

small-14, 15 and 17 converge without the new setting, so their wirelength comes from the config itself. small-16 was 0.77× on one thread. Upstream picks settings per board with its tuner; this is one fixed config.

## First result

On released benchmark `small-1` (67 parts, 86 nets), with `configs/cypress-cpu.json` (the PCB tuning space's defaults, 256 × 256 bins, on an M-series CPU), on PyTorch 2.15:

| | Benchmark's own `.pl` | Cypress, 8 threads (5 runs) | Cypress, 1 thread |
|---|---|---|---|
| Time, end to end | — | about 4 s | about 4 s |
| HPWL | 267.1 mm | 139.8–200.8 mm | 231.9 mm |
| Net crossings | 29 | 16–49 | 51 |

These are edaroute's own metrics, with lengths at the assumed 0.1 mm per unit.

**Single-threaded runs repeat exactly.** Three runs gave the same placement, byte for byte. With more than one thread they don't, because floating-point atomics across threads add in a different order each run, and the spread is wide. One further 8-thread run scored exactly the benchmark's own placement: it was a failed placement (see above). For comparisons that must repeat, set `num_threads` to 1 in the config. `OMP_NUM_THREADS` has no effect: the ops take their thread count from `num_threads`.
