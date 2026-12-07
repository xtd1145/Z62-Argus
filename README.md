# Z62-Argus — Nikon Z 6II C 1.70 Sideload Patch Pack

Complete source code, build & verification tools, Unicorn ROM regression suite, SD host loader, and sideloadable Z62M modules for **Nikon Z 6II C 1.70**.

## Key Features

- **Pre-Capture V3** (src/plugin/pre_capture.c)
- **Burst Sideload V4.2** (src/plugin/z62_burst.c, Fail-Closed Z62BURST.CFG)
- **AF Live / Replay v28.2** (src/plugin/z62_af_replay.h, src/plugin/z62_af_z8ui.h, f28_weights.bin)
- **SD Dynamic Host Loader** (src/host/, rtifacts/Z6_2_0170_sdhost.bin & Z6_2_0170_sdhost_flashed_v1.bin)
- **Unicorn ROM Regression Suite** (	ests/test_z62app_unicorn.py, 	est_z62burst_unicorn.py, 	est_z62af_unicorn.py)

## Documentation

- [FLASHING.md](FLASHING.md) — Host flashing, SD card deployment, read-only telemetry & 3-tier rollback
- [PACKAGING.md](PACKAGING.md) — Standalone out-of-tree build & reproducibility guide
- [README-SPEC.md](README-SPEC.md) — SIDELOAD_SPEC v1.1 & AF Live/Replay v28.2 specification
- [AGENTS.md](AGENTS.md) — Sideload-first engineering & safety invariants
- [CHECKSUMS.txt](CHECKSUMS.txt) — SHA-256 verification checksums

## Download

See [Releases](https://github.com/xtd1145/Z62-Argus/releases) for the complete Z62-Argus.zip archive.
