# GALDR player

The native GALDR player is based on [JNEXT](https://github.com/jorgegv/jnext), pinned as a submodule. The player modifications and build scripts are licensed GPL-3.0-or-later (Copyright 2026 Stuart Chaney). See [LICENSE](LICENSE) and [notices](player/NOTICE.txt). Upstream and dependency licenses apply independently. GALDR's guest game and artwork are separately licensed.

## System/Next setup

On first launch the player offers to download the official emulator distribution directly from `https://downloads.specnext.com/distro/26.11a/sn-emulator-26.11a.zip`. See [the player source](player/native/player.cpp#L333) and [the JNEXT provisioning modifications](tools/prepare_player_source.py). The downloader extracts and prepares a local SD card image. A user can also supply an official ZIP or image. The distribution is obtained at runtime and is not included in this repository.

## Source preparation

Clone recursively, then run `python3 -c "from tools.prepare_player_source import prepare_source; prepare_source('third_party/jnext', 'build/prepared')"` from the repository root. See [native player integration](player/native/README.md), [boot ROM rebuild](player/bootrom/README.md) and [native dependencies](player/dependencies/README.md).

## Build the native player

On a supported macOS or Windows host, install Python 3.12+, CMake, Ninja and the platform prerequisites described in the native dependency README. From the repository root, prepare the source as above, then run:

```sh
python3 tools/player_native_deps.py --root . --work build/native --system macos --arch arm64
python3 tools/build_player_bootrom.py
```

For Intel Mac use `--arch x86_64`; for Windows use `--system windows --arch x86_64`. The native dependency command prints `cmake_args`. Pass those arguments to the following build, using the exact values reported on your machine:

```python
from pathlib import Path
from tools.player_source_kit import build_player
build_player(Path('build/prepared'), Path('build/native-player'), options=[...])
```

The executable needs a separately obtained GALDR guest ZIP and the built boot ROM in the runtime layout described in the native player integration document. The proprietary game is distributed separately. The release-specific corresponding-source and notices archive is supplied alongside released installers.

## Tests

After initializing the nested submodules, run `python3 -m unittest discover -s tests` from the repository root. The test prepares the pinned source in a temporary directory and checks the official URL and unchanged JNEXT download backends.
