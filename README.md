# GALDR player

The native GALDR player is based on [JNEXT](https://github.com/jorgegv/jnext), pinned as a submodule. The player modifications and build scripts are licensed GPL-3.0-or-later (Copyright 2026 Stuart Chaney). See [LICENSE](LICENSE) and [notices](player/NOTICE.txt). Upstream and dependency licenses apply independently. GALDR's guest game and artwork are separately licensed.

## System/Next setup

On first launch the player offers to download the official emulator distribution directly from `https://downloads.specnext.com/distro/26.11a/sn-emulator-26.11a.zip`. See [the player source](player/native/player.cpp#L333) and [the JNEXT provisioning modifications](tools/prepare_player_source.py). The downloader extracts and prepares a local SD card image. A user can also supply an official ZIP or image. The distribution is obtained at runtime and is not included in this repository.

## Source preparation

Clone recursively, then run `python3 -c "from tools.prepare_player_source import prepare_source; prepare_source('third_party/jnext', 'build/prepared')"` from the repository root. See [native player integration](player/native/README.md), [boot ROM rebuild](player/bootrom/README.md) and [native dependencies](player/dependencies/README.md).
