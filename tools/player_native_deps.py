#!/usr/bin/env python3
"""Build the native player dependencies from verified, redistributable sources.

The returned paths are build-machine paths; the caller must audit the final
binary's dependencies and copy the source kit into the distribution.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tarfile
import urllib.request


PACKAGES = {
    "sdl": ("SDL3-3.4.16.tar.gz", "https://github.com/libsdl-org/SDL/releases/download/release-3.4.16/SDL3-3.4.16.tar.gz", "7322236cd12090c3eb40b9728be4d49c76f66ad17d04369584d4ecad5cf77c68", "SDL3-3.4.16", "LICENSE.txt"),
    "zlib": ("zlib-1.3.1.tar.gz", "https://zlib.net/fossils/zlib-1.3.1.tar.gz", "9a93b2b7dfdac77ceba5a558a580e74667dd6fede4585b91eefb60f03b72df23", "zlib-1.3.1", "README"),
    "png": ("libpng-1.6.59.tar.gz", "https://download.sourceforge.net/libpng/libpng-1.6.59.tar.gz", "86a3e4b501f7f50e392c4e456ea158893e9a595b1c63eb88c7bb9f6cf8772dad", "libpng-1.6.59", "LICENSE"),
    "openssl": ("openssl-3.5.9.tar.gz", "https://www.openssl.org/source/openssl-3.5.9.tar.gz", "603f5602e2eef00d77fbd429d34dcd5822bb301757a1bc9cdb24c670f1eb859a", "openssl-3.5.9", "LICENSE.txt"),
}


def _run(*args, cwd=None, env=None, commands=None):
    """Run a native build step and optionally record its successful command for provenance."""
    print("+", *(str(a) for a in args), flush=True)
    subprocess.run([str(a) for a in args], cwd=cwd, env=env, check=True)
    if commands is not None:
        commands.append({"argv": [str(a) for a in args], "cwd": str(cwd) if cwd else None})


def _sha(path):
    """Hash large dependency archives in chunks to verify their pinned contents."""
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _extract(archive, dest, dirname):
    """Unpack a dependency under its expected root after rejecting unsafe entry types and paths."""
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar.getmembers():
            path = Path(member.name)
            if (path.is_absolute() or ".." in path.parts or not path.parts
                    or path.parts[0] != dirname or not (member.isfile() or member.isdir())):
                raise ValueError(f"Unsafe or unexpected archive entry: {member.name}")
        tar.extractall(dest)
    return dest / dirname


def _cmake(source, build, prefix, generator, options, jobs, commands):
    """Configure, compile and install a release dependency into the shared native prefix."""
    _run("cmake", "-S", source, "-B", build, "-G", generator,
         "-DCMAKE_BUILD_TYPE=Release", f"-DCMAKE_INSTALL_PREFIX={prefix}", *options, commands=commands)
    _run("cmake", "--build", build, "--parallel", str(jobs), commands=commands)
    _run("cmake", "--install", build, commands=commands)


def prepare_native_deps(root, work, system, arch, *, source_kit=None):
    """Build pinned native libraries and return the CMake inputs and source kit for JNEXT.

    Builds must run natively on macOS or Windows. Windows requires LLVM-MinGW,
    native Windows CMake and Ninja on PATH. Existing source archives in the
    source kit are reused only after their pinned hashes have been verified.
    """
    root, work = Path(root).resolve(), Path(work).resolve()
    source_kit = Path(source_kit).resolve() if source_kit else None
    if source_kit and (work == source_kit or work.is_relative_to(source_kit)):
        raise ValueError('Choose a work directory outside the distributed source kit')
    system, arch = system.lower(), arch.lower()
    if (system, arch) not in (("macos", "arm64"), ("macos", "x86_64"), ("windows", "x86_64")):
        raise ValueError(f"Unsupported native dependency target: {system}/{arch}")
    host = "macos" if sys.platform == "darwin" else "windows" if sys.platform == "win32" else "other"
    if host != system:
        raise ValueError(f"Native {system} host required; found {host}")
    if system == "windows":
        cc, cxx = shutil.which("clang"), shutil.which("clang++")
        if not cc or not cxx or not shutil.which("ninja"):
            raise ValueError("Windows requires LLVM-MinGW clang/clang++ and native Ninja on PATH")
        target = subprocess.check_output([cc, "-dumpmachine"], text=True).strip().lower()
        if not target.startswith('x86_64-') or not ('mingw' in target or 'windows-gnu' in target):
            raise ValueError(f"LLVM-MinGW x86_64 clang required; compiler reports {target}")
        generator = "Ninja"
        common = [f"-DCMAKE_C_COMPILER={cc}", f"-DCMAKE_CXX_COMPILER={cxx}"]
    else:
        generator = "Ninja" if shutil.which("ninja") else "Unix Makefiles"
        common = [f"-DCMAKE_OSX_ARCHITECTURES={arch}", '-DCMAKE_OSX_DEPLOYMENT_TARGET=15.0']
    jobs = max(1, int(os.environ.get("BUILD_JOBS", str(min(4, os.cpu_count() or 1)))))
    commands = []
    kit = work / "sources"
    archive_dir, notices = kit / "archives", kit / "licenses"
    prefix = work / "prefix"
    archive_dir.mkdir(parents=True, exist_ok=True)
    notices.mkdir(parents=True, exist_ok=True)
    selected = ["zlib", "png", "sdl"] + (["openssl"] if system == "macos" else [])
    source_dirs = {}
    records = []
    # Capture the compiler runtime notices used by the Windows static build.
    if system == 'windows':
        toolchain = Path(cc).resolve().parent.parent
        mingw_notices = toolchain / 'x86_64-w64-mingw32/share/mingw32'
        runtime_notices = {
            'llvm.txt': toolchain / 'LICENSE.TXT',
            'mingw-w64.txt': mingw_notices / 'COPYING',
            'mingw-w64-headers.txt': mingw_notices / 'COPYING.MinGW-w64.txt',
            'mingw-w64-runtime.txt': mingw_notices / 'COPYING.MinGW-w64-runtime.txt',
        }
        for filename, path in runtime_notices.items():
            if not path.is_file():
                raise ValueError(f'Use the upstream LLVM-MinGW UCRT distribution with its notices: missing {path}')
            shutil.copy2(path, notices / filename)
        records.append({'name': 'llvm-mingw', 'kind': 'toolchain-runtime', 'target': target,
                        'version': subprocess.check_output([cc, '--version'], text=True).strip(),
                        'notices': {f'licenses/{name}': _sha(notices / name) for name in runtime_notices}})
    for name in selected:
        filename, url, expected, dirname, notice = PACKAGES[name]
        archive = archive_dir / filename
        if source_kit:
            supplied = source_kit / 'archives' / filename
            if supplied.is_symlink() or not supplied.is_file() or _sha(supplied) != expected:
                raise ValueError(f'Missing or changed source kit archive: {filename}')
            shutil.copyfile(supplied, archive)
        if not archive.exists():
            temp = archive.with_suffix(archive.suffix + ".part")
            with urllib.request.urlopen(url, timeout=120) as response, temp.open("wb") as out:
                shutil.copyfileobj(response, out)
            if _sha(temp) != expected:
                raise ValueError(f"SHA256 mismatch for {url}")
            temp.replace(archive)
        if _sha(archive) != expected:
            raise ValueError(f"SHA256 mismatch for {archive}")
        source = _extract(archive, work / "unpacked", dirname)
        source_dirs[name] = source
        shutil.copy2(source / notice, notices / f"{name}.txt")
        records.append({"name": name, "archive": f"archives/{filename}", "url": url,
                        "sha256": expected, "license": f"licenses/{name}.txt"})
    shutil.copy2(Path(__file__), kit / "rebuild.py")
    (kit / "manifest.json").write_text(json.dumps({"schema": 1, "system": system, "arch": arch,
                                                   "packages": records}, indent=2) + "\n")
    readme = source_kit / 'README.md' if source_kit else Path(__file__).resolve().parents[1] / 'player/dependencies/README.md'
    shutil.copy2(readme, kit / 'README.md')
    build = work / "build"
    # Build zlib first so libpng and JNEXT resolve the same pinned archive.
    _cmake(source_dirs["zlib"], build / "zlib", prefix, generator,
           common + ["-DBUILD_SHARED_LIBS=OFF", "-DZLIB_BUILD_EXAMPLES=OFF"], jobs, commands)
    lib = prefix / "lib"
    zlib = lib / ("libzlibstatic.a" if system == "windows" else "libz.a")
    if not zlib.is_file():
        raise ValueError(f"Expected zlib static library is missing: {zlib}")
    zargs = [f"-DZLIB_LIBRARY={zlib}", f"-DZLIB_INCLUDE_DIR={prefix / 'include'}"]
    _cmake(source_dirs["png"], build / "png", prefix, generator,
           common + zargs + ["-DPNG_SHARED=OFF", "-DPNG_STATIC=ON", "-DPNG_TESTS=OFF", "-DPNG_TOOLS=OFF"], jobs, commands)
    _cmake(source_dirs["sdl"], build / "sdl", prefix, generator,
           common + ["-DSDL_SHARED=OFF", "-DSDL_STATIC=ON", "-DSDL_TEST_LIBRARY=OFF", "-DSDL_TESTS=OFF"], jobs, commands)
    args = common + [f"-DCMAKE_PREFIX_PATH={prefix}", f"-DSDL3_DIR={lib / 'cmake/SDL3'}",
                     *zargs, f"-DPNG_PNG_INCLUDE_DIR={prefix / 'include'}",
                     f"-DPNG_LIBRARY_RELEASE={lib / 'libpng16.a'}"]
    if system == 'windows':
        args.append('-DSTATIC_BUILD=ON')
    # macOS uses SDK curl and pinned OpenSSL; Windows uses WinHTTP and BCrypt.
    if system == "macos":
        ssl = source_dirs["openssl"]
        target = "darwin64-arm64-cc" if arch == "arm64" else "darwin64-x86_64-cc"
        environment = dict(os.environ, MACOSX_DEPLOYMENT_TARGET='15.0')
        _run("perl", "Configure", target, "no-shared", "no-tests", f"--prefix={prefix}", cwd=ssl, env=environment, commands=commands)
        _run("make", f"-j{jobs}", cwd=ssl, env=environment, commands=commands)
        _run("make", "install_sw", cwd=ssl, env=environment, commands=commands)
        sdk = Path(subprocess.check_output(["xcrun", "--show-sdk-path"], text=True).strip())
        curl, curl_headers = sdk / "usr/lib/libcurl.tbd", sdk / "usr/include"
        if not curl.is_file() or not (curl_headers / "curl/curl.h").is_file():
            raise ValueError("Apple SDK curl headers or library missing")
        args += [f"-DCURL_LIBRARY_RELEASE={curl}", f"-DCURL_INCLUDE_DIR={curl_headers}",
                 "-DCMAKE_DISABLE_FIND_PACKAGE_CURL=OFF", "-DCURL_NO_CURL_CMAKE=ON",
                 f"-DOPENSSL_ROOT_DIR={prefix}", f"-DOPENSSL_CRYPTO_LIBRARY={lib / 'libcrypto.a'}",
                 f"-DOPENSSL_SSL_LIBRARY={lib / 'libssl.a'}", "-DOPENSSL_USE_STATIC_LIBS=TRUE"]
        records.append({"name": "curl", "kind": "apple-sdk", "library": str(curl),
                        "headers": str(curl_headers), "sdk": str(sdk)})
    return {"prefix": prefix, "cmake_args": args, "dll_dirs": [], "records": records, "sources": kit, "build_commands": commands}


def main():
    """Expose dependency preparation for repository builds and offline distributed source kits."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--system", choices=("macos", "windows"), required=True)
    parser.add_argument("--arch", choices=("arm64", "x86_64"), required=True)
    args = parser.parse_args()
    source_kit = Path(__file__).resolve().parent if args.root is None else None
    result = prepare_native_deps(args.root or source_kit, args.work, args.system, args.arch,
                                 source_kit=source_kit)
    print(json.dumps(result, default=str, indent=2))


if __name__ == "__main__":
    main()
