#!/usr/bin/env python3
"""Build the GPL Spectrum Next loader; see docs/player_bootrom_review.md."""
import argparse
import hashlib
import json
from pathlib import Path
import platform
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
SDCC_SOURCE = 'https://downloads.sourceforge.net/project/sdcc/sdcc/4.6.0/sdcc-src-4.6.0.tar.bz2'
LEGACY_SOURCE = 'https://downloads.sourceforge.net/project/sdcc/sdcc/4.1.0/sdcc-src-4.1.0.tar.bz2'
LEGACY_HASH = '81edf776d5a2dc61a4b5c3408929db7b25874d69c46e4a71b116be1322fd533f'
SOURCE_HASH = '5fd6a93e5997ce01756868fe35e441095cfb637894a80c262514a634094973b6'
BOTTLE_HASH = '37dfb62fc92f063a5ef482b2872c2943a02db6b8101207ef27a5368cdce24c07'
BOTTLE_URL = 'https://ghcr.io/v2/homebrew/core/sdcc/blobs/sha256:' + BOTTLE_HASH
REVISION = 'c5c85992080e336c07cb24aebd7bc89976fe2a25'


def digest(path):
    """Hash a firmware or toolchain input to verify its pinned identity."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def download(path, url, expected, headers=None):
    """Reuse a verified cached archive or download it, rejecting mismatched bytes."""
    if path.exists() and digest(path) == expected:
        return
    request = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(request) as response, path.open('wb') as output:
        shutil.copyfileobj(response, output)
    if digest(path) != expected:
        path.unlink()
        raise ValueError('SHA-256 mismatch downloading ' + url)


def convert_ihx(path):
    """Convert checked Intel HEX records to the 8 KiB ROM, filling unused bytes with 0xff."""
    rom = bytearray([255] * 8192)
    written = set()
    base = 0
    eof = False
    for line in path.read_text(encoding='ascii').splitlines():
        if not line.startswith(':'):
            raise ValueError('Invalid Intel HEX record')
        raw = bytes.fromhex(line[1:])
        if len(raw) < 5 or len(raw) != raw[0] + 5 or sum(raw) & 255:
            raise ValueError('Invalid Intel HEX length or checksum')
        address = int.from_bytes(raw[1:3], 'big') + base
        kind, data = raw[3], raw[4:-1]
        if kind == 0:
            for offset, value in enumerate(data):
                pos = address + offset
                if pos >= len(rom) or pos in written:
                    raise ValueError('ROM data overlaps or exceeds 8192 bytes')
                rom[pos] = value
                written.add(pos)
        elif kind == 1:
            eof = True
            break
        elif kind == 2 and len(data) == 2:
            base = int.from_bytes(data, 'big') << 4
        elif kind == 4 and len(data) == 2:
            base = int.from_bytes(data, 'big') << 16
        else:
            raise ValueError('Unsupported Intel HEX record')
    if not eof or not written or 0 not in written:
        raise ValueError('Incomplete Intel HEX output')
    return bytes(rom)


def build_bootrom(root=ROOT, rebuild=False):
    """Stage the pinned ROM and corresponding sources, optionally rebuilding to verify reproducibility."""
    root = Path(root).resolve()
    if rebuild and (platform.system() != 'Darwin' or platform.machine() != 'arm64'):
        raise RuntimeError('Pinned SDCC binary currently supports Apple Silicon macOS only; see docs/player_bootrom_review.md')
    out = root / 'build/player/bootrom'
    cache = out / 'cache'
    sources = out / 'sources'
    obj = out / 'obj'
    for d in (cache, sources, obj):
        d.mkdir(parents=True, exist_ok=True)
    # Recreate the source tree to prevent stale files entering the package.
    shutil.rmtree(sources)
    sources.mkdir()
    source_archive = cache / 'sdcc-src-4.6.0.tar.bz2'
    download(source_archive, SDCC_SOURCE, SOURCE_HASH)
    legacy_archive = cache / 'sdcc-src-4.1.0.tar.bz2'
    download(legacy_archive, LEGACY_SOURCE, LEGACY_HASH)
    for archive in (source_archive, legacy_archive):
        shutil.copy2(archive, sources / archive.name)
    upstream = ROOT / 'player/bootrom'
    pin = json.loads((upstream / 'manifest.json').read_text(encoding='utf-8'))
    for name, expected in pin['source_files'].items():
        if digest(upstream / name) != expected:
            raise ValueError('Pinned firmware source mismatch: ' + name)
    pinned_rom = upstream / 'nextboot.rom'
    if pinned_rom.stat().st_size != 8192 or digest(pinned_rom) != pin['rom_sha256']:
        raise ValueError('Pinned boot ROM mismatch')
    staged = sources / 'tbblue-firmware'
    shutil.copytree(upstream, staged, dirs_exist_ok=True, ignore=shutil.ignore_patterns('nextboot.rom', 'manifest.json', 'README.md'))
    shutil.copy2(ROOT / 'tools/build_player_bootrom.py', sources / 'build_player_bootrom.py')
    shutil.copy2(upstream / 'README.md', sources / 'README.md')
    runtime = sources / 'runtime'
    runtime.mkdir(exist_ok=True)
    for archive_path, members in ((source_archive, {'_mullong.c': 'sdcc-4.6.0/device/lib/_mullong.c', 'crtenter.s': 'sdcc-4.6.0/device/lib/z80/crtenter.s'}), (legacy_archive, {'mul.s': 'sdcc/device/lib/z80/mul.s', 'strlen.s': 'sdcc/device/lib/z80/strlen.s'})):
        with tarfile.open(archive_path, 'r:bz2') as archive:
            for name, member in members.items():
                (runtime / name).write_bytes(archive.extractfile(member).read())
    # Match the assembly metadata to the stack ABI selected for the C compiler.
    mmc = staged / 'loader/src/mmc.s'
    mmc.write_bytes(mmc.read_bytes().replace(b'.optsdcc -mz80', b'.optsdcc -mz80 sdcccall(0)'))
    if not rebuild:
        rom = out / 'nextboot.rom'
        shutil.copy2(pinned_rom, rom)
        manifest = out / 'manifest.json'
        data = {'tbblue_revision': REVISION, 'sdcc_source_url': SDCC_SOURCE, 'sdcc_source_sha256': SOURCE_HASH, 'legacy_sdcc_source_url': LEGACY_SOURCE, 'legacy_sdcc_source_sha256': LEGACY_HASH, 'sdcc_bottle_url': BOTTLE_URL, 'sdcc_bottle_sha256': BOTTLE_HASH, 'rom_sha256': pin['rom_sha256'], 'rom_size': 8192, 'files': {p.relative_to(sources).as_posix(): digest(p) for p in sorted(sources.rglob('*')) if p.is_file()}}
        manifest.write_text(json.dumps(data, indent=2, sort_keys=True) + '\n', encoding='utf-8')
        return {'rom': rom, 'sources': sources, 'manifest': manifest, 'sha256': pin['rom_sha256']}
    rom, commands, version = rebuild_kit(sources, out, pin['rom_sha256'])
    manifest = out / 'manifest.json'
    files = {p.relative_to(sources).as_posix(): digest(p) for p in sorted(sources.rglob('*')) if p.is_file()}
    data = {'tbblue_revision': REVISION, 'tbblue_source_url': 'https://gitlab.com/thesmog358/tbblue/-/tree/' + REVISION + '/src/firmware', 'legacy_sdcc_source_url': LEGACY_SOURCE, 'legacy_sdcc_source_sha256': LEGACY_HASH, 'sdcc_source_url': SDCC_SOURCE, 'sdcc_source_sha256': SOURCE_HASH, 'sdcc_bottle_url': BOTTLE_URL, 'sdcc_bottle_sha256': BOTTLE_HASH, 'sdcc_version': version, 'rom_sha256': digest(rom), 'rom_size': rom.stat().st_size, 'files': files, 'commands': commands}
    manifest.write_text(json.dumps(data, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    return {'rom': rom, 'sources': sources, 'manifest': manifest, 'sha256': data['rom_sha256']}


def rebuild_kit(sources, out, expected):
    """Compile the staged loader with the pinned Apple Silicon SDCC and verify the ROM hash."""
    if platform.system() != 'Darwin' or platform.machine() != 'arm64':
        raise RuntimeError('The pinned compiler runs only on Apple Silicon macOS; see README.md')
    sources, out = Path(sources).resolve(), Path(out).resolve()
    if out == sources or sources in out.parents:
        raise ValueError('Build output must be outside the source kit')
    cache, obj = out / 'cache', out / 'obj'
    cache.mkdir(parents=True, exist_ok=True)
    obj.mkdir(parents=True, exist_ok=True)
    staged, runtime = sources / 'tbblue-firmware', sources / 'runtime'
    bottle = cache / 'sdcc-4.6.0_1.arm64_golden_gate.bottle.tar.gz'
    if not bottle.exists() or digest(bottle) != BOTTLE_HASH:
        with urllib.request.urlopen('https://ghcr.io/token?scope=repository:homebrew/core/sdcc:pull') as response:
            token = json.load(response)['token']
        download(bottle, BOTTLE_URL, BOTTLE_HASH, {'Authorization': 'Bearer ' + token})
    toolroot = cache / 'sdcc/4.6.0_1'
    if not (toolroot / 'bin/sdcc').exists():
        with tarfile.open(bottle, 'r:gz') as archive:
            # The authenticated, hash-pinned Homebrew archive is trusted input.
            archive.extractall(cache, filter='data')
    sdcc = toolroot / 'bin/sdcc'
    assembler = toolroot / 'bin/sdasz80'
    inc = toolroot / 'share/sdcc/include'
    commands = []
    def run(args):
        """Execute a compiler command and retain its exact arguments for the build manifest."""
        commands.append([str(x) for x in args])
        subprocess.run(commands[-1], cwd=obj, check=True)
    rels = []
    for name in ('crt0', 'main', 'mmc', 'fat', 'vdp'):
        rel = obj / (name + '.rel')
        ext = '.s' if name in ('crt0', 'mmc') else '.c'
        src = staged / 'loader/src' / (name + ext)
        if ext == '.s':
            run([assembler, '-o', rel, src])
        else:
            run([sdcc, '-mz80', '--sdcccall', '0', '--opt-code-size', '--reserve-regs-iy', '-I' + str(staged / 'loader/inc'), '-I' + str(staged), '-I' + str(inc), '-c', '-o', rel, src])
        rels.append(rel)
    # Supply the exact compatible runtime objects instead of the compiler default library.
    for name in ('strlen', '_mullong', 'crtenter', 'mul'):
        rel = obj / ('runtime_' + name + '.rel')
        src = runtime / (name + ('.s' if name in ('strlen', 'crtenter', 'mul') else '.c'))
        if src.suffix == '.s':
            run([assembler, '-o', rel, src])
        else:
            run([sdcc, '-mz80', '--sdcccall', '0', '--opt-code-size', '--reserve-regs-iy', '--nostdlib', '-I' + str(inc), '-c', '-o', rel, src])
        rels.append(rel)
    ihx = obj / 'loader.ihx'
    run([sdcc, '-mz80', '--sdcccall', '0', '--code-loc', '0x0100', '--data-loc', '0xF800', '--no-std-crt0', '--nostdlib', '-o', ihx, *rels])
    rom = out / 'nextboot.rom'
    built = convert_ihx(ihx)
    if hashlib.sha256(built).hexdigest() != expected:
        raise ValueError('Rebuilt ROM does not match pinned ROM')
    rom.write_bytes(built)
    return rom, commands, subprocess.check_output([str(sdcc), '--version'], text=True).splitlines()[0]


def standalone_kit(sources, output):
    """Verify every packaged source against its manifest before rebuilding outside the kit."""
    sources = Path(sources).resolve()
    manifest = sources.parent / 'bootrom-manifest.json'
    data = json.loads(manifest.read_text(encoding='utf-8'))
    files = {}
    for path in sources.rglob('*'):
        if path.is_symlink():
            raise ValueError('Source kit contains a symbolic link: ' + str(path))
        if path.is_file():
            files[path.relative_to(sources).as_posix()] = digest(path)
    if not files or files != data['files']:
        raise ValueError('Source kit does not exactly match sibling manifest')
    if data.get('rom_size') != 8192:
        raise ValueError('Invalid ROM size in manifest')
    rom, _, _ = rebuild_kit(sources, output, data['rom_sha256'])
    return rom


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, default=ROOT, help='workspace for build outputs')
    parser.add_argument('--rebuild', action='store_true', help='rebuild and verify with pinned Apple Silicon SDCC')
    parser.add_argument('--kit', action='store_true', help='rebuild this packaged source kit')
    parser.add_argument('--output', type=Path, help='standalone build directory outside the source kit')
    args = parser.parse_args()
    if args.kit:
        output = args.output or Path(tempfile.mkdtemp(prefix='bootrom-build-'))
        print(standalone_kit(Path(__file__).resolve().parent, output))
    else:
        if args.output:
            parser.error('--output requires --kit')
        print(json.dumps({k: str(v) for k, v in build_bootrom(root=args.root, rebuild=args.rebuild).items()}, indent=2))
