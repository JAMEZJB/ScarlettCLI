# SPDX-License-Identifier: GPL-2.0-only
"""Build the standalone downloads of Scarlett CLI for the system this runs on.

    python packaging/build.py [--libusb PATH] [--universal2] [--no-installer]

Run it with a Python that has the build tools installed:

    pip install --require-hashes -r requirements.txt -r requirements-build.lock   (+ requirements-windows.txt on Windows)

Output in dist/release/ (names without a version, so "latest" download links always work):

    macOS    scarlettcli-macos-universal2.tar.gz (or -arm64 / -x86_64)   ScarlettCLI-macOS.pkg
    Linux    scarlettcli-linux-x86_64.tar.gz                              scarlettcli-linux-amd64.deb
    Windows  scarlettcli-windows-x64.zip                                  ScarlettCLI-Windows-x64-setup.exe

Each archive holds one folder, scarlettcli/, with the program, the libraries it needs and the licence
notices. libusb is a separate file inside it (scarlettcli/_internal/libusb/), so it can be replaced.
PyInstaller cannot cross-compile: build each system on that system.
"""

from __future__ import annotations

import argparse
import os
import platform
import plistlib
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGING = ROOT / "packaging"
BUILD = ROOT / "build" / "release"
DIST = ROOT / "dist"
OUT = DIST / "release"
NAME = "scarlettcli"
BUNDLE_ID = "io.github.jamezjb.scarlettcli"

sys.path.insert(0, str(ROOT))
from scarlett_cli import __version__  # noqa: E402
from scarlett_cli.usb_transport import BUNDLED_LIBUSB_DIR  # noqa: E402


def run(*cmd, **kw) -> None:
    print("+", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def system() -> str:
    return {"darwin": "macos", "win32": "windows"}.get(sys.platform, "linux")


def default_libusb() -> Path:
    if sys.platform == "win32":
        import libusb_package

        return Path(libusb_package.get_library_path())
    if sys.platform == "darwin":
        for candidate in ("/opt/homebrew/lib/libusb-1.0.dylib", "/usr/local/lib/libusb-1.0.dylib"):
            if Path(candidate).exists():
                return Path(candidate)
    else:
        for candidate in ("/lib/x86_64-linux-gnu/libusb-1.0.so.0", "/usr/lib/x86_64-linux-gnu/libusb-1.0.so.0",
                          "/usr/lib64/libusb-1.0.so.0", "/usr/lib/libusb-1.0.so.0"):
            if Path(candidate).exists():
                return Path(candidate)
    raise SystemExit("libusb not found: pass --libusb PATH")


def bundled_libusb_name() -> str:
    return {"macos": "libusb-1.0.dylib", "windows": "libusb-1.0.dll"}.get(system(), "libusb-1.0.so.0")


def arch_label(universal2: bool) -> str:
    if system() == "macos":
        return "universal2" if universal2 else platform.machine()
    if system() == "windows":
        return "x64"
    return platform.machine()


def build_program(libusb: Path, universal2: bool) -> Path:
    """PyInstaller, one folder: dist/scarlettcli/ with the program and _internal/."""
    shutil.rmtree(BUILD, ignore_errors=True)
    shutil.rmtree(DIST / NAME, ignore_errors=True)
    BUILD.mkdir(parents=True)
    lib_copy = BUILD / "lib" / bundled_libusb_name()
    lib_copy.parent.mkdir(parents=True)
    shutil.copy2(libusb.resolve(), lib_copy)
    sep = os.pathsep
    cmd = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--console", "--onedir",
        "--name", NAME, "--specpath", BUILD, "--workpath", BUILD / "work", "--distpath", DIST,
        "--paths", ROOT, "--collect-submodules", "scarlett_cli", "--additional-hooks-dir", PACKAGING / "hooks",
        "--exclude-module", "libusb_package", "--exclude-module", "tkinter",
        "--add-binary", f"{lib_copy}{sep}{BUNDLED_LIBUSB_DIR}",
        "--add-data", f"{ROOT / 'LICENSE'}{sep}.",
        "--add-data", f"{ROOT / 'THIRD-PARTY-NOTICES.md'}{sep}.",
    ]
    if system() == "macos":
        cmd += ["--osx-bundle-identifier", BUNDLE_ID]
        if universal2:
            cmd += ["--target-arch", "universal2"]
    cmd.append(PACKAGING / "entry.py")
    run(*cmd)
    folder = DIST / NAME
    exe = folder / (NAME + (".exe" if system() == "windows" else ""))
    # Smoke test: it starts, and it finds its own libusb. Sends the device nothing.
    out = subprocess.run([str(exe), "--version"], check=True, capture_output=True, text=True).stdout.strip()
    if out != f"{NAME} {__version__}":
        raise SystemExit(f"unexpected --version output: {out!r}")
    probe = subprocess.run(
        [str(exe), "doctor"], capture_output=True, text=True, env={**os.environ, "SCARLETT_CLI_NO_USB": "1"}
    )
    print(probe.stdout + probe.stderr)
    for extra in ("LICENSE", "THIRD-PARTY-NOTICES.md"):  # beside the program too, where people look
        shutil.copy2(ROOT / extra, folder / extra)
    licenses = folder / "licenses"
    shutil.copytree(PACKAGING / "licenses", licenses)
    copy_build_licenses(licenses)
    return folder


def copy_build_licenses(licenses: Path) -> None:
    """Python's and PyInstaller's own licences, from the exact copies this build bundled."""
    import PyInstaller

    base = Path(sys.base_prefix)
    candidates = [base / "LICENSE.txt",
                  base / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "LICENSE.txt"]
    python_license = next((c for c in candidates if c.is_file()), None)
    if python_license is None:
        raise SystemExit("could not find Python's LICENSE.txt to bundle")
    shutil.copy2(python_license, licenses / "Python-LICENSE.txt")
    pyi = Path(PyInstaller.__file__).parent
    pyi_license = next((c for c in (pyi / "COPYING.txt", pyi.parent / "COPYING.txt") if c.is_file()), None)
    if pyi_license is None:
        dist = next(pyi.parent.glob("pyinstaller-*.dist-info"), None)
        found = list(dist.rglob("COPYING*")) if dist else []
        pyi_license = found[0] if found else None
    if pyi_license is None:
        raise SystemExit("could not find PyInstaller's COPYING.txt to bundle")
    shutil.copy2(pyi_license, licenses / "PyInstaller-COPYING.txt")


def archive(folder: Path, label: str) -> Path:
    OUT.mkdir(parents=True, exist_ok=True)
    if system() == "windows":
        path = OUT / f"{NAME}-windows-{label}.zip"
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            for file in sorted(folder.rglob("*")):
                z.write(file, Path(NAME) / file.relative_to(folder))
    else:
        path = OUT / f"{NAME}-{system()}-{label}.tar.gz"
        with tarfile.open(path, "w:gz") as t:
            t.add(folder, arcname=NAME)
    print("wrote", path)
    return path


def macos_pkg(folder: Path) -> Path:
    """A double-click installer: the program in /usr/local/lib/scarlettcli, a link in /usr/local/bin."""
    root = BUILD / "pkgroot"
    target = root / "usr" / "local" / "lib" / NAME
    shutil.copytree(folder, target, symlinks=True)
    run("xattr", "-cr", root)  # extended attributes would become "._" files in the package
    scripts = BUILD / "pkgscripts"
    scripts.mkdir()
    shutil.copy2(PACKAGING / "macos" / "postinstall", scripts / "postinstall")
    os.chmod(scripts / "postinstall", 0o755)
    # Without this, Installer may "relocate" the bundled Python.framework to wherever another copy with the
    # same identifier lives on the Mac, instead of installing it where the program expects it.
    components = BUILD / "components.plist"
    run("pkgbuild", "--analyze", "--root", root, components)
    with components.open("rb") as f:
        entries = plistlib.load(f)
    for entry in entries:
        entry["BundleIsRelocatable"] = False
    with components.open("wb") as f:
        plistlib.dump(entries, f)
    path = OUT / "ScarlettCLI-macOS.pkg"
    run("pkgbuild", "--root", root, "--component-plist", components, "--identifier", BUNDLE_ID,
        "--version", __version__, "--install-location", "/", "--scripts", scripts, path,
        env={**os.environ, "COPYFILE_DISABLE": "1"})
    return path


def linux_deb(folder: Path) -> Path:
    """A double-click installer: /usr/lib/scarlettcli, /usr/bin/scarlettcli and the udev rule for USB access."""
    root = BUILD / "debroot"
    shutil.copytree(folder, root / "usr" / "lib" / NAME, symlinks=True)
    (root / "usr" / "bin").mkdir(parents=True)
    os.symlink(f"../lib/{NAME}/{NAME}", root / "usr" / "bin" / NAME)
    rules = root / "usr" / "lib" / "udev" / "rules.d"
    rules.mkdir(parents=True)
    shutil.copy2(PACKAGING / "linux" / "60-scarlett-cli.rules", rules)
    doc = root / "usr" / "share" / "doc" / NAME
    doc.mkdir(parents=True)
    shutil.copy2(PACKAGING / "linux" / "scarlett-cli.conf", doc)  # the kernel-driver step stays the user's choice
    shutil.copy2(ROOT / "LICENSE", doc / "copyright")
    shutil.copy2(ROOT / "THIRD-PARTY-NOTICES.md", doc)
    debian = root / "DEBIAN"
    debian.mkdir()
    size_kb = sum(f.stat().st_size for f in root.rglob("*") if f.is_file() and not f.is_symlink()) // 1024
    control = (PACKAGING / "linux" / "control.in").read_text().format(version=__version__, size=size_kb)
    (debian / "control").write_text(control)
    for script in ("postinst", "postrm"):
        shutil.copy2(PACKAGING / "linux" / script, debian / script)
        os.chmod(debian / script, 0o755)
    path = OUT / f"{NAME}-linux-amd64.deb"
    run("dpkg-deb", "--root-owner-group", "--build", root, path)
    return path


def windows_setup(folder: Path) -> Path | None:
    """A double-click installer for the current user (no admin): installs and adds itself to PATH."""
    places = [Path(os.environ.get(v, "")) / "Inno Setup 6" / "ISCC.exe" for v in ("ProgramFiles(x86)", "ProgramFiles")]
    places.append(Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Inno Setup 6" / "ISCC.exe")
    iscc = os.environ.get("ISCC") or shutil.which("iscc") or next((p for p in places if p.is_file()), None)
    if not iscc:
        print("Inno Setup (iscc) not found: no setup.exe built")
        return None
    run(iscc, f"/DAppVersion={__version__}", f"/DSourceDir={folder}", f"/DOutputDir={OUT}",
        PACKAGING / "windows" / "scarlettcli.iss")
    return OUT / "ScarlettCLI-Windows-x64-setup.exe"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--libusb", type=Path, help="the libusb library file to bundle")
    parser.add_argument("--universal2", action="store_true", help="macOS: one program for Intel and Apple Silicon")
    parser.add_argument("--no-installer", action="store_true", help="only the archive, no .pkg/.deb/setup.exe")
    args = parser.parse_args()
    folder = build_program(args.libusb or default_libusb(), args.universal2)
    archive(folder, arch_label(args.universal2))
    if not args.no_installer:
        {"macos": macos_pkg, "linux": linux_deb, "windows": windows_setup}[system()](folder)
    return 0


if __name__ == "__main__":
    sys.exit(main())
