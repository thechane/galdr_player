"""Rebuild the prepared GALDR player source included with a distribution."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


def build_player(source, build, options=()):
    """Build the dedicated SDL player and return its executable and commands for release auditing."""
    generator = 'Ninja' if shutil.which('ninja') else (
        'MinGW Makefiles' if sys.platform == 'win32' else 'Unix Makefiles')
    map_flag = '-Wl,-Map,player-link.map,--verbose' if sys.platform == 'win32' else '-Wl,-map,player-link.map'
    configure = ['cmake', '-S', str(source), '-B', str(build), '-G', generator,
                 '-DCMAKE_BUILD_TYPE=Release', '-DENABLE_QT_UI=OFF',
                 '-DENABLE_DEBUGGER=OFF', '-DENABLE_TESTS=OFF', '-DJNEXT_WERROR=OFF',
                 f'-DCMAKE_EXE_LINKER_FLAGS={map_flag}',
                 *options]
    compile_command = ['cmake', '--build', str(build), '--config', 'Release',
                       '--target', 'jnext', '--parallel', os.environ.get('BUILD_JOBS', str(min(4, os.cpu_count() or 1)))]
    subprocess.run(configure, check=True)
    if sys.platform == 'win32':
        # LLD's COFF map omits archive paths. Keep its input trace for the audit.
        trace = build / 'player-link-inputs.txt'
        with trace.open('wb') as log:
            result = subprocess.run(compile_command, stdout=log, stderr=subprocess.STDOUT)
        if result.returncode:
            print(f'Windows player build output: {trace}', file=sys.stderr)
            result.check_returncode()
    else:
        subprocess.run(compile_command, check=True)
    name = 'jnext.exe' if sys.platform == 'win32' else 'jnext'
    binary = next((p for p in (build / name, build / 'Release' / name) if p.is_file()), None)
    if binary is None:
        raise ValueError('Player build finished without the expected executable')
    return binary, [configure, compile_command]


def verify_arch(path, system, arch):
    """Check the executable header against the intended installer architecture."""
    with Path(path).open('rb') as handle:
        header = handle.read(64)
        if system == 'macos':
            expected = {'arm64': 0x0100000C, 'x86_64': 0x01000007}[arch]
            valid = header[:4] == b'\xcf\xfa\xed\xfe' and int.from_bytes(header[4:8], 'little') == expected
        else:
            handle.seek(int.from_bytes(header[60:64], 'little'))
            valid = header[:2] == b'MZ' and handle.read(6) == b'PE\x00\x00\x64\x86'
    if not valid:
        raise ValueError(f'{path.name} has the wrong architecture for {system}-{arch}')


def digest(path):
    """Hash a build artifact for the release provenance records."""
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def linked_archives(build, prefix, system):
    """Use linker evidence to verify the pinned static libraries and record their hashes."""
    evidence_file = 'player-link-inputs.txt' if system == 'windows' else 'player-link.map'
    evidence = (build / evidence_file).read_text(encoding='utf-8', errors='replace').replace('\\', '/')
    if system == 'windows':
        read_paths = {line.split('Reading ', 1)[1].strip().strip('"').casefold()
                      for line in evidence.splitlines() if 'Reading ' in line}
    lib = prefix / 'lib'
    archive_names = {'sdl': 'libSDL3.a', 'png': 'libpng16.a',
                     'zlib': 'libz.a' if system == 'macos' else 'libzlibstatic.a'}
    if system == 'macos':
        archive_names['openssl'] = 'libcrypto.a'
    result = {}
    for name, archive in archive_names.items():
        path = lib / archive
        if system == 'windows':
            found = path.as_posix().casefold() in read_paths and f'Loaded {archive}(' in evidence
        else:
            found = path.as_posix() in evidence
        if not path.is_file() or not found:
            raise ValueError(f'Linker evidence does not identify the pinned {name} library: {path}')
        result[name] = {'archive': archive, 'sha256': digest(path)}
    return result


def write_inventory(stage, *, target, edition, commands, components):
    """Record packaged file identities, symlink targets and build inputs for release verification."""
    files = {}
    for path in sorted(stage.rglob('*')):
        name = path.relative_to(stage).as_posix()
        if path.is_symlink():
            files[name] = {'symlink': os.readlink(path)}
        elif path.is_file():
            files[name] = {'sha256': digest(path)}
    report = {'target': target, 'edition': edition, 'build_commands': commands,
              'components': components, 'files': files}
    (stage / 'BUILD-INVENTORY.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build-dir', type=Path, required=True)
    parser.add_argument('--cmake-arg', action='append', default=[])
    args = parser.parse_args()
    binary, _ = build_player(Path(__file__).resolve().parent / 'jnext',
                             args.build_dir.resolve(), args.cmake_arg)
    print(binary)
