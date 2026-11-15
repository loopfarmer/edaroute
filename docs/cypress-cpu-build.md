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
- **Rotation works, but barely searches.** `enable_rotation` runs on CPU now. Upstream's search doesn't learn, though: see the fork's README.
- **Runs repeat only on one thread.** With more than one thread, floating-point sums land in a different order each run.

## Failed placements

When global placement ends above `stop_overflow` (0.07 here), Cypress skips legalization and writes the design's own placement as its result, then exits 0. `scripts/run_cypress.sh` catches this from Cypress's log, prints the final overflow, and exits 2. With this config on one thread, 9 of the 20 released benchmarks fail this way: small-2, 3, 7, 11, 12, 13, 16, 18 and 20, ending at overflow 0.08–0.27 after 1,000 iterations. small-4 converges at iteration 531, only just. On more threads, other benchmarks can fail or not run to run.

## First result

On released benchmark `small-1` (67 parts, 86 nets), with `configs/cypress-cpu.json` (the PCB tuning space's defaults, 256 × 256 bins, on an M-series CPU), on PyTorch 2.15:

| | Benchmark's own `.pl` | Cypress, 8 threads (5 runs) | Cypress, 1 thread |
|---|---|---|---|
| Time, end to end | — | about 4 s | about 4 s |
| HPWL | 267.1 mm | 139.8–200.8 mm | 231.9 mm |
| Net crossings | 29 | 16–49 | 51 |

These are edaroute's own metrics, with lengths at the assumed 0.1 mm per unit.

**Single-threaded runs repeat exactly.** Three runs gave the same placement, byte for byte. With more than one thread they don't, because floating-point atomics across threads add in a different order each run, and the spread is wide. One further 8-thread run scored exactly the benchmark's own placement: it was a failed placement (see above). For comparisons that must repeat, set `num_threads` to 1 in the config. `OMP_NUM_THREADS` has no effect: the ops take their thread count from `num_threads`.
