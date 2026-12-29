# Boot ROM source and rebuild kit

This kit contains the firmware source, the exact staged runtime source, the build
script, and the SDCC 4.6.0 and 4.1.0 source archives. The sibling
`bootrom-manifest.json` records SHA-256 hashes for every file in this directory
and the expected 8192-byte ROM. Keep the directory and manifest together.
The staged `mmc.s` has its SDCC calling-convention metadata adjusted to match
the stack ABI used by the build; the original firmware sources are otherwise
preserved. SDCC runtime files are extracted from the included source archives.

To reproduce the pinned ROM, use an Apple Silicon Mac with Python 3.12 or
newer and network access, and run from the directory containing `bootrom` and
`bootrom-manifest.json`:

    python3 bootrom/build_player_bootrom.py --kit --output /tmp/bootrom-build

The script checks the complete source tree against the sibling manifest,
downloads the hash-pinned Apple Silicon Homebrew SDCC 4.6.0 bottle, builds
outside the source tree, and checks `nextboot.rom` against the manifest. The
output path must be outside the kit. Omit `--output` for a temporary directory.
The pinned ROM was reproduced on Apple Silicon with this compiler; other
compiler builds or platforms are not established as byte-reproducible.

Windows and Intel Mac distributions include the same source kit. Transfer it
and its sibling manifest to an Apple Silicon Mac to use the supported rebuild
above. Alternatively, use the included SDCC source archives to build a suitable
SDCC toolchain and adapt the build commands in `build_player_bootrom.py` for
your host. That alternative is not a verified byte-identical rebuild and the
included Apple Silicon compiler bottle cannot execute natively on those hosts.
The script uses SDCC's stack ABI (`--sdcccall 0`) and the explicitly supplied
runtime sources. See the source headers and license files for their notices.
