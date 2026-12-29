# Native player source integration

`tools.prepare_player_source.prepare_source(source, destination)` copies the pinned JNEXT checkout and applies the player changes. The packager supplies `src/galdr_edition.h` with `GALDR_DEMO`, `GALDR_DEMO_MAX_ROUNDS`, and `GALDR_DEMO_CREATURES` before building.

The packaged player enables the 8BitDo M30 profile on controller connector 1
by default. Set `GALDR_M30_PROFILE=0` in its environment to disable it. In Xbox-compatible
mode, the physical B, A, C, and Start buttons map to Select, Info, Cancel, and
End Turn respectively. Other controllers can report the same SDL identity.

On macOS, `GALDR.app/Contents/Resources` contains `GALDR.zip` and the 8192-byte `dat/system/nextboot.rom`. SDL's resource base path remains valid under App Translocation. Runtime files live in `~/Library/Application Support/GALDR/demo/` or `full/`, selected with `SDL_GetPrefPath("GALDR", edition)`. Nothing is written into or beside the app. The external `GALDR.zip` is retained for hardware and standalone emulator use.

On Windows, each launch requires `GALDR.zip` beside the executable, and runtime files live in the adjacent `dat/` directory. The boot ROM is read from `dat/system/nextboot.rom`.

A SHA-256 receipt controls refresh of the validated private extraction in `game/` within the runtime directory. First-time setup uses the JNEXT downloader with a manual ZIP or image fallback and prepares `system/next-system.img`. The running lock and `player.log` also live in the runtime directory. macOS demo and full installations have independent setup and locks. Older testing-only `dat/` directories are not migrated or deleted.

F12 and right-click open the game menu. Demo builds show the purchase dialog once per launch, before the initial game. The frontend is GPL-3.0-or-later; GALDR.zip is independent guest software.
