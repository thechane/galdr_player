# Native dependency source kit

The manifest identifies the unmodified upstream source archives and SHA-256
pins. The licenses directory contains the notices from those exact archives.
The build recipe uses CMake and a native C/C++ toolchain; macOS also needs Perl,
make and the Apple SDK. Windows needs native CMake, Ninja and x86_64 LLVM-MinGW
on PATH. JNEXT itself does not support MSVC. The macOS build uses Apple SDK
libcurl; Windows uses WinHTTP and BCrypt instead of curl and OpenSSL.

Run `python3 rebuild.py --work <work> --system macos --arch arm64` from this
source kit. Choose a writable work directory outside the kit. Use `windows`
and `x86_64` for Windows or `x86_64` for Intel macOS. The recipe reads the
packaged archives offline and verifies their hashes before rebuilding. Pass
the reported CMake arguments to `sources/player_source_kit.py` as repeated
`--cmake-arg=<argument>` options.
