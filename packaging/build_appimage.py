#!/usr/bin/env python3
"""Build light and fully self-contained AppImages for x86_64 and aarch64.

Usage (from the repository root, any Python 3.9+ works)::

    python3 packaging/build_appimage.py --arch x86_64 --mode light
    python3 packaging/build_appimage.py --arch x86_64 --mode full
    python3 packaging/build_appimage.py --arch aarch64 --mode light
    python3 packaging/build_appimage.py --arch aarch64 --mode full
    python3 packaging/build_appimage.py --arch x86_64 --mode light --arch aarch64 --mode full

``light`` AppImages ship the application code and rely on the host Python
interpreter together with system GTK4/libadwaita (PyGObject) and matplotlib.
``full`` AppImages bundle Python, GTK4, libadwaita, matplotlib, fonts, the
Adwaita icon theme and static ffmpeg/ffprobe binaries, so they run on a bare
x86_64/aarch64 Linux desktop with only glibc and a display server available.

The architecture-specific pieces (AppImage runtime, packages, static ffmpeg)
are downloaded once into ``$APPIMAGE_TOOLS`` (default: sibling
``appimage-tools/`` directory) and cached under ``build/appimage/cache/``.
"""

from __future__ import annotations

import argparse
import gzip
import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = Path(os.environ.get("APPIMAGE_TOOLS", ROOT.parent / "appimage-tools"))
BUILD = ROOT / "build" / "appimage"
CACHE = BUILD / "cache"
DIST = ROOT / "dist"

APP_NAME = "AniGraph"
APP_ID = "io.github.vanielsosu.AniGraph"
FFMPEG_TARS = {
    "x86_64": "ffmpeg-amd64-static.tar.xz",
    "aarch64": "ffmpeg-arm64-static.tar.xz",
}
PACKAGE_SKIP = {
    # The host glibc is used: bundling it inside an AppImage breaks the loader.
    "glibc",
    "sh",
    "bash",
    "gcc",
}
FULL_ROOTS = [
    "python",
    "python-gobject",
    "python-cairo",
    "python-numpy",
    "python-matplotlib",
    "python-pillow",
    "gtk4",
    "libadwaita",
    "adwaita-icon-theme",
    "hicolor-icon-theme",
    "ttf-dejavu",
    "ttf-liberation",
    "librsvg",
    "gdk-pixbuf2",
    "fontconfig",
    "freetype2",
    "glib2",
    "cairo",
    "pango",
    "harfbuzz",
    "graphene",
    "libepoxy",
    "libpng",
    "zlib",
    "gcc-libs",
]
MIRRORS = {
    "x86_64": {
        "base": "https://mirror.rackspace.com/archlinux",
        "db": "{base}/{repo}/os/x86_64/{repo}.db",
        "pkg": "{base}/{repo}/os/x86_64/{filename}",
        "runtime": None,
    },
    "aarch64": {
        "base": "https://mirrors.tuna.tsinghua.edu.cn/archlinuxarm/aarch64",
        "db": "{base}/{repo}/{repo}.db",
        "pkg": "{base}/{repo}/{filename}",
        "runtime": "runtime-aarch64",
    },
}
CANONICAL = {
    # aarch64 ELF values, so AppImage conventions are honoured on both arches
    "x86_64": "x86_64",
    "aarch64": "arm_aarch64",
}
ELF_MACHINE = {"x86_64": "x86-64", "aarch64": "ARM aarch64"}


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------
def log(message: str) -> None:
    print(f"[build] {message}", flush=True)


def run(cmd, cwd=None, env=None, check=True, capture=False):
    log(" ".join(str(part) for part in cmd))
    kwargs = {"cwd": cwd, "env": env, "check": check}
    if capture:
        kwargs["capture_output"] = True
        kwargs["text"] = True
    return subprocess.run([str(part) for part in cmd], **kwargs)


def read_version() -> str:
    text = (ROOT / "animated_charts" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'__version__\s*=\s*"([^"]+)"', text)
    return match.group(1) if match else "0.0.0"


def download(url: str, dest: Path, retries: int = 4) -> Path:
    if dest.is_file() and dest.stat().st_size > 0:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    last_error = None
    for attempt in range(1, retries + 1):
        log(f"downloading {url} (attempt {attempt})")
        result = subprocess.run(
            [
                "curl",
                "-fsSL",
                "--retry",
                "2",
                "--connect-timeout",
                "30",
                "--max-time",
                "900",
                "-o",
                str(tmp),
                url,
            ],
            capture_output=True,
            text=True,
        )
        if result.returncode == 0 and tmp.is_file() and tmp.stat().st_size > 0:
            tmp.replace(dest)
            return dest
        last_error = (result.stderr or "").strip()[-300:] or f"curl exit {result.returncode}"
        tmp.unlink(missing_ok=True)
        time.sleep(2 * attempt)
    raise RuntimeError(f"could not download {url}: {last_error}")


# --------------------------------------------------------------------------
# Arch package database + closure resolution
# --------------------------------------------------------------------------
class PackageDB:
    def __init__(self, arch: str, repos=("core", "extra")):
        self.arch = arch
        self.mirror = MIRRORS[arch]
        self.packages: dict[str, dict] = {}
        self.providers: dict[str, list[str]] = {}
        for repo in repos:
            self._load_repo(repo)

    def _load_repo(self, repo: str) -> None:
        url = self.mirror["db"].format(base=self.mirror["base"], repo=repo)
        dest = CACHE / self.arch / f"{repo}.db"
        download(url, dest)
        # Arch's x86_64 sync databases keep dependencies inside ``desc`` files;
        # the Arch Linux ARM databases still use the older layout with separate
        # ``depends`` (and ``desc``) members per package, so both are merged.
        raw: dict[str, dict[str, str]] = {}
        with tarfile.open(dest, "r:gz") as archive:
            for member in archive.getmembers():
                if not member.isfile():
                    continue
                parts = member.name.split("/")
                if len(parts) != 2 or parts[1] not in {"desc", "depends", "provides"}:
                    continue
                raw.setdefault(parts[0], {})[parts[1]] = archive.extractfile(
                    member
                ).read().decode("utf-8", "replace")
        for _, members in raw.items():
            fields = parse_desc(members.get("desc", ""))
            name = scalar(fields, "NAME")
            if not name:
                continue
            if not fields.get("DEPENDS") and members.get("depends"):
                fields["DEPENDS"] = parse_desc(members["depends"]).get("DEPENDS", [])
            if not fields.get("PROVIDES") and members.get("provides"):
                fields["PROVIDES"] = parse_desc(members["provides"]).get("PROVIDES", [])
            fields["REPO"] = repo
            self.packages[name] = fields
            for provided in fields.get("PROVIDES", []):
                clean = re.split(r"[<>=]", provided, 1)[0].strip()
                if clean:
                    self.providers.setdefault(clean, []).append(name)

    def find(self, name: str) -> dict | None:
        if name in self.packages:
            return self.packages[name]
        candidates = self.providers.get(name)
        if candidates:
            for candidate in candidates:
                if candidate in self.packages:
                    return self.packages[candidate]
        return None

    def resolve(self, roots) -> list[dict]:
        resolved: dict[str, dict] = {}
        queue = list(roots)
        missing = set()
        while queue:
            name = queue.pop(0)
            clean = re.split(r"[<>=]", name, 1)[0].strip()
            if not clean or clean in PACKAGE_SKIP or clean in resolved:
                continue
            package = self.find(clean)
            if package is None:
                missing.add(clean)
                continue
            resolved[clean] = package
            for dep in package.get("DEPENDS", []):
                dep_clean = re.split(r"[<>=]", dep, 1)[0].strip()
                if (
                    dep_clean
                    and dep_clean not in PACKAGE_SKIP
                    and dep_clean not in resolved
                ):
                    queue.append(dep_clean)
        if missing:
            log(f"warning: unresolved dependencies: {sorted(missing)}")
        return [resolved[name] for name in sorted(resolved)]

    def download_package(self, package: dict) -> Path:
        filename = scalar(package, "FILENAME")
        repo = package["REPO"]
        url = self.mirror["pkg"].format(
            base=self.mirror["base"], repo=repo, filename=filename
        )
        return download(url, CACHE / self.arch / filename)





def scalar(fields: dict, key: str) -> str:
    """Return a single-valued package field as a string."""
    values = fields.get(key) or []
    if isinstance(values, str):
        return values
    return values[0] if values else ""


def parse_desc(text: str) -> dict:
    fields: dict[str, list[str]] = {}
    current = None
    for line in text.splitlines():
        if line.startswith("%") and line.endswith("%"):
            current = line.strip("%")
            fields[current] = []
        elif current is not None:
            fields[current].append(line)
    return {key: values for key, values in fields.items()}


# --------------------------------------------------------------------------
# AppDir content
# --------------------------------------------------------------------------
def fresh_appdir(arch: str, mode: str) -> Path:
    appdir = BUILD / f"AppDir-{arch}-{mode}"
    if appdir.exists():
        shutil.rmtree(appdir)
    appdir.mkdir(parents=True)
    return appdir


def copy_project(appdir: Path) -> Path:
    target = appdir / "usr" / "lib" / "animated-charts"
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    shutil.copytree(
        ROOT / "animated_charts",
        target / "animated_charts",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    shutil.copytree(ROOT / "locale", target / "locale")
    shutil.copytree(ROOT / "scripts", target / "scripts")
    docs = appdir / "usr" / "share" / "doc" / "anigraph"
    docs.mkdir(parents=True, exist_ok=True)
    for name in ("README.md", "SPEC.md", "SPEC_V2.md", "requirements.txt"):
        source = ROOT / name
        if source.is_file():
            shutil.copy2(source, docs / name)
    return target


def copy_desktop_entry(appdir: Path, version: str) -> None:
    desktop = appdir / f"{APP_ID}.desktop"
    desktop.write_text(
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={APP_NAME}\n"
        "GenericName=Chart Animation Studio\n"
        "Comment=Create animated charts with matplotlib and ffmpeg\n"
        "Exec=AniGraph\n"
        f"Icon={APP_ID}\n"
        "Terminal=false\n"
        "Categories=Graphics;Education;\n"
        "Keywords=chart;animation;matplotlib;ffmpeg;graph;\n"
        "StartupNotify=true\n"
        f"X-AppImage-Version={version}\n",
        encoding="utf-8",
    )
    icon = appdir / f"{APP_ID}.png"
    shutil.copy2(ROOT / "packaging" / "anigraph.png", icon)
    shutil.copy2(icon, appdir / ".DirIcon")


def write_light_apprun(appdir: Path) -> None:
    apprun = appdir / "AppRun"
    apprun.write_text(
        """#!/bin/sh
# AniGraph - light AppImage.
# Runs the bundled application code with the system Python 3 + PyGObject
# (GTK4/libadwaita) + matplotlib.  Use the "full" AppImage when these are
# not installed on the target system.
set -eu
HERE="$(dirname "$(readlink -f "$0")")"
export PYTHONPATH="$HERE/usr/lib/animated-charts${PYTHONPATH:+:$PYTHONPATH}"
CACHE_DIR="${XDG_CACHE_HOME:-$HOME/.cache}/anigraph"
if ! mkdir -p "$CACHE_DIR" 2>/dev/null; then
    CACHE_DIR="${TMPDIR:-/tmp}/anigraph-cache-${UID:-0}"
    mkdir -p "$CACHE_DIR"
fi
export MPLCONFIGDIR="$CACHE_DIR/matplotlib"
mkdir -p "$MPLCONFIGDIR" 2>/dev/null || true
PY="${ANIMATED_CHARTS_PYTHON:-python3}"
if ! command -v "$PY" >/dev/null 2>&1; then
    echo "anigraph: system python3 was not found." >&2
    echo "This is the light build; install Python 3, GTK4, libadwaita and matplotlib," >&2
    echo "or use the fully self-contained AppImage." >&2
    exit 1
fi
if ! "$PY" -c "import gi, matplotlib, numpy" >/dev/null 2>&1; then
    echo "anigraph: missing runtime Python modules (gi/matplotlib/numpy)." >&2
    echo "Install PyGObject with GTK4 + libadwaita and matplotlib," >&2
    echo "or use the fully self-contained AppImage." >&2
    exit 1
fi
exec "$PY" -m animated_charts "$@"
""",
        encoding="utf-8",
    )
    apprun.chmod(0o755)
    (appdir / f"{APP_ID}.desktop").write_text(
        (
            appdir / f"{APP_ID}.desktop"
        ).read_text(encoding="utf-8").replace("Exec=AniGraph", "Exec=AppRun"),
        encoding="utf-8",
    )


def write_full_apprun(appdir: Path) -> None:
    apprun = appdir / "AppRun"
    apprun.write_text(
        """#!/bin/sh
# AniGraph - fully self-contained AppImage.
# Bundles Python, GTK4/libadwaita, matplotlib, fonts, icons and ffmpeg.
set -eu
HERE="$(dirname "$(readlink -f "$0")")"
APPDIR="$HERE"
export APPDIR
export PYTHONHOME="$APPDIR/usr"
export PYTHONPATH="$APPDIR/usr/lib/animated-charts:$APPDIR/usr/lib/python3.14/site-packages${PYTHONPATH:+:$PYTHONPATH}"
export LD_LIBRARY_PATH="$APPDIR/usr/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export GI_TYPELIB_PATH="$APPDIR/usr/lib/girepository-1.0"
export XDG_DATA_DIRS="$APPDIR/usr/share${XDG_DATA_DIRS:+:$XDG_DATA_DIRS}"
export GSETTINGS_SCHEMA_DIR="$APPDIR/usr/share/glib-2.0/schemas"
export PATH="$APPDIR/usr/bin:$PATH"
CACHE_DIR="${XDG_CACHE_HOME:-$HOME/.cache}/anigraph"
if ! mkdir -p "$CACHE_DIR" 2>/dev/null; then
    CACHE_DIR="${TMPDIR:-/tmp}/anigraph-cache-${UID:-0}"
    mkdir -p "$CACHE_DIR"
fi
export MPLCONFIGDIR="$CACHE_DIR/matplotlib"
mkdir -p "$MPLCONFIGDIR" 2>/dev/null || true

# fontconfig: relocatable configuration, user fonts from the host are still read
if [ -f "$APPDIR/etc/fonts/appimage-fonts.conf" ]; then
    sed "s|@APPDIR@|$APPDIR|g; s|@CACHE@|$CACHE_DIR|g" \
        "$APPDIR/etc/fonts/appimage-fonts.conf" > "$CACHE_DIR/fonts.conf" 2>/dev/null || true
    export FONTCONFIG_FILE="$CACHE_DIR/fonts.conf"
    export FONTCONFIG_PATH="$APPDIR/etc/fonts"
fi

# gdk-pixbuf loaders cache contains absolute build paths; rewrite on first run
if [ -f "$APPDIR/usr/lib/gdk-pixbuf-2.0/2.10.0/loaders.cache.template" ]; then
    sed "s|@APPDIR@|$APPDIR|g" \
        "$APPDIR/usr/lib/gdk-pixbuf-2.0/2.10.0/loaders.cache.template" \
        > "$CACHE_DIR/loaders.cache" 2>/dev/null || true
    export GDK_PIXBUF_MODULE_FILE="$CACHE_DIR/loaders.cache"
    export GDK_PIXBUF_MODULEDIR="$APPDIR/usr/lib/gdk-pixbuf-2.0/2.10.0/loaders"
fi

exec "$APPDIR/usr/bin/python3.14" -m animated_charts "$@"
""",
        encoding="utf-8",
    )
    apprun.chmod(0o755)
    (appdir / f"{APP_ID}.desktop").write_text(
        (
            appdir / f"{APP_ID}.desktop"
        ).read_text(encoding="utf-8").replace("Exec=AniGraph", "Exec=AppRun"),
        encoding="utf-8",
    )


def add_ffmpeg(appdir: Path, arch: str) -> None:
    tar_path = TOOLS / FFMPEG_TARS[arch]
    extract_dir = CACHE / arch / "ffmpeg"
    if not (extract_dir / "ffmpeg").is_file():
        extract_dir.mkdir(parents=True, exist_ok=True)
        run(["tar", "-xJf", tar_path, "-C", extract_dir, "--strip-components=1"])
    bin_dir = appdir / "usr" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    for name in ("ffmpeg", "ffprobe"):
        source = extract_dir / name
        if source.is_file():
            shutil.copy2(source, bin_dir / name)
            (bin_dir / name).chmod(0o755)
        else:
            log(f"warning: {name} missing from {tar_path}")


def prune_tree(appdir: Path) -> None:
    patterns = [
        "usr/include",
        "usr/share/man",
        "usr/share/doc",
        "usr/share/gtk-doc",
        "usr/share/gir-1.0",
        "usr/share/vala",
        "usr/share/aclocal",
        "usr/share/bash-completion",
        "usr/share/zsh",
        "usr/share/cmake",
        "usr/lib/cmake",
        "usr/lib/pkgconfig",
        "usr/share/pkgconfig",
        "usr/share/emacs",
        "usr/share/locale",
        "usr/share/i18n",
        "usr/share/help",
        "usr/share/gtk-doc",
        "usr/lib/systemd",
        "usr/share/dbus-1",
        "usr/share/polkit-1",
    ]
    for pattern in patterns:
        for path in appdir.glob(pattern):
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
    removed = 0
    for path in appdir.rglob("*"):
        if not path.is_file():
            continue
        if (
            path.suffix in {".a", ".la", ".pyc"}
            or "pkgconfig" in path.parts
            or "__pycache__" in path.parts
        ):
            path.unlink(missing_ok=True)
            removed += 1
    if removed:
        log(f"pruned {removed} unneeded files")


def compile_schemas(appdir: Path) -> None:
    schemas = appdir / "usr" / "share" / "glib-2.0" / "schemas"
    if not schemas.is_dir():
        return
    if shutil.which("glib-compile-schemas") is None:
        log("warning: glib-compile-schemas not available; schemas not compiled")
        return
    run(["glib-compile-schemas", str(schemas)])


def make_pixbuf_cache(appdir: Path, arch: str) -> None:
    loaders = appdir / "usr" / "lib" / "gdk-pixbuf-2.0" / "2.10.0" / "loaders"
    if not loaders.is_dir():
        log("warning: no gdk-pixbuf loaders found")
        return
    query = appdir / "usr" / "bin" / "gdk-pixbuf-query-loaders"
    template = loaders / "loaders.cache.template"
    native = arch == "x86_64"
    if native and query.is_file():
        env = dict(os.environ)
        env["LD_LIBRARY_PATH"] = f"{appdir / 'usr' / 'lib'}:{env.get('LD_LIBRARY_PATH', '')}"
        result = subprocess.run(
            [str(query), *sorted(str(path) for path in loaders.glob("*.so"))],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            template.write_text(result.stdout, encoding="utf-8")
            log("gdk-pixbuf loaders cache generated with the bundled query tool")
            return
        log(f"bundled gdk-pixbuf-query-loaders failed: {result.stderr.strip()[:300]}")
    host_cache = Path("/usr/lib/gdk-pixbuf-2.0/2.10.0/loaders.cache")
    if host_cache.is_file():
        text = host_cache.read_text(encoding="utf-8", errors="replace")
        text = text.replace("/usr/lib/gdk-pixbuf-2.0", "@APPDIR@/usr/lib/gdk-pixbuf-2.0")
        template.write_text(text, encoding="utf-8")
        log("gdk-pixbuf loaders cache generated from the host (paths made relocatable)")
    else:
        log("warning: could not create gdk-pixbuf loaders cache")


def write_fontconfig(appdir: Path) -> None:
    conf_dir = appdir / "etc" / "fonts"
    conf_dir.mkdir(parents=True, exist_ok=True)
    (conf_dir / "appimage-fonts.conf").write_text(
        '<?xml version="1.0"?>\n'
        '<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">\n'
        "<fontconfig>\n"
        '  <include ignore_missing="yes">/etc/fonts/fonts.conf</include>\n'
        "  <dir>@APPDIR@/usr/share/fonts</dir>\n"
        "  <cachedir>@CACHE@/fontconfig</cachedir>\n"
        "</fontconfig>\n",
        encoding="utf-8",
    )


def build_full(appdir: Path, arch: str, version: str) -> None:
    db = PackageDB(arch)
    log("resolving package closure ...")
    packages = db.resolve(FULL_ROOTS)
    log(f"{len(packages)} packages in closure")
    for index, package in enumerate(packages, 1):
        path = db.download_package(package)
        log(
            f"[{index}/{len(packages)}] extract {scalar(package, 'NAME')} "
            f"{scalar(package, 'VERSION') or '?'}"
        )
        result = subprocess.run(
            [
                "bsdtar",
                "-xf",
                str(path),
                "-C",
                str(appdir),
                "--no-same-owner",
                "--exclude",
                ".BUILDINFO",
                "--exclude",
                ".MTREE",
                "--exclude",
                ".PKGINFO",
                "--exclude",
                ".INSTALL",
            ],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            log(f"warning: extraction of {package['NAME']} failed: {result.stderr.strip()[:300]}")
    copy_project(appdir)
    add_ffmpeg(appdir, arch)
    write_fontconfig(appdir)
    compile_schemas(appdir)
    make_pixbuf_cache(appdir, arch)
    prune_tree(appdir)
    write_full_apprun(appdir)
    copy_desktop_entry(appdir, version)
    python_bin = appdir / "usr" / "bin" / "python3.14"
    if not python_bin.is_file():
        raise SystemExit(f"bundled python interpreter missing: {python_bin}")


def build_light(appdir: Path, version: str) -> None:
    copy_project(appdir)
    copy_desktop_entry(appdir, version)
    write_light_apprun(appdir)


# --------------------------------------------------------------------------
# AppImage packaging
# --------------------------------------------------------------------------
def package_appimage(appdir: Path, arch: str, mode: str, version: str) -> Path:
    DIST.mkdir(parents=True, exist_ok=True)
    output = DIST / f"AniGraph-{version}-{arch}-{mode}.AppImage"
    if arch == "aarch64":
        # The release-13 aarch64 runtime cannot read zstd squashfs images and
        # the continuous appimagetool only bundles a zstd mksquashfs, so use the
        # AppImageKit-13 appimagetool, whose parallel mksquashfs supports gzip.
        appimagetool = TOOLS / "appimagetool-legacy-x86_64.AppImage"
    else:
        appimagetool = TOOLS / "appimagetool-x86_64.AppImage"
    if not appimagetool.is_file():
        raise SystemExit(f"appimagetool not found at {appimagetool}")
    cmd = [str(appimagetool), "--no-appstream"]
    if arch == "aarch64":
        cmd.extend(["--comp", "gzip"])
    runtime = MIRRORS[arch]["runtime"]
    if runtime:
        runtime_path = TOOLS / runtime
        if not runtime_path.is_file():
            raise SystemExit(f"AppImage runtime for {arch} not found at {runtime_path}")
        cmd.extend(["--runtime-file", str(runtime_path)])
    cmd.extend([str(appdir), str(output)])
    env = dict(os.environ)
    env["APPIMAGE_EXTRACT_AND_RUN"] = "1"
    env["ARCH"] = CANONICAL[arch]
    run(cmd, env=env, check=False)
    if not output.is_file():
        raise SystemExit(f"appimagetool did not produce {output}")
    output.chmod(0o755)
    size_mb = output.stat().st_size / (1024 * 1024)
    log(f"created {output} ({size_mb:.1f} MiB)")
    return output


def verify_native(image: Path, mode: str) -> None:
    """Run --check and, under Xvfb, --smoke against a native-architecture image."""
    env = dict(os.environ)
    env["APPIMAGE_EXTRACT_AND_RUN"] = "1"
    env["MPLCONFIGDIR"] = str(CACHE / "mpldir")
    (CACHE / "mpldir").mkdir(parents=True, exist_ok=True)
    if mode == "light":
        # The light build intentionally uses the host interpreter; on the build
        # machine the projects' sibling venv provides gi + matplotlib.
        venv_python = ROOT.parent / "animated-charts-venv" / "bin" / "python"
        if venv_python.is_file():
            env["ANIMATED_CHARTS_PYTHON"] = str(venv_python)
    log(f"verify --check: {image.name}")
    run([str(image), "--check"], env=env, check=True)
    if shutil.which("xvfb-run") is None:
        log("warning: xvfb-run not available; skipping GUI smoke test")
        return
    log(f"verify --smoke under Xvfb: {image.name}")
    env["GDK_BACKEND"] = "x11"
    smoke = subprocess.run(
        [
            "timeout",
            "90",
            "xvfb-run",
            "-a",
            "-s",
            "-screen 0 1400x1200x24",
            str(image),
            "--smoke",
        ],
        capture_output=True,
        text=True,
        env=env,
    )
    tail = (smoke.stdout or "").strip().splitlines()[-6:]
    for line in tail:
        log(f"  {line}")
    if smoke.returncode != 0:
        log(f"smoke stderr: {(smoke.stderr or '').strip()[-800:]}")
        raise SystemExit(f"GUI smoke test failed for {image.name} (exit {smoke.returncode})")
    log(f"smoke OK: {image.name}")


def verify_foreign(image: Path, arch: str) -> None:
    """Structural verification for images that cannot run on this host."""
    header = image.read_bytes()[:4096]
    if header[:4] != b"\x7fELF":
        raise SystemExit(f"{image} is not an ELF AppImage")
    e_machine = int.from_bytes(header[18:20], "little")
    expected = {"x86_64": 62, "aarch64": 183}[arch]
    if e_machine != expected:
        raise SystemExit(
            f"{image}: AppImage runtime is for ELF machine {e_machine}, expected {expected}"
        )
    log(f"AppImage runtime ELF machine {e_machine} ({ELF_MACHINE[arch]}) verified")
    log(f"image size: {image.stat().st_size / (1024 * 1024):.1f} MiB")


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--arch",
        action="append",
        choices=sorted(MIRRORS),
        help="architecture to build (repeatable; default: both)",
    )
    parser.add_argument(
        "--mode",
        action="append",
        choices=["light", "full"],
        help="build mode (repeatable; default: both)",
    )
    parser.add_argument("--no-verify", action="store_true", help="skip verification")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    arches = args.arch or ["x86_64", "aarch64"]
    modes = args.mode or ["light", "full"]
    version = read_version()
    BUILD.mkdir(parents=True, exist_ok=True)
    CACHE.mkdir(parents=True, exist_ok=True)
    log(f"AniGraph {version} - building {modes} for {arches}")
    images = []
    for arch in arches:
        for mode in modes:
            log(f"=== {arch} / {mode} ===")
            appdir = fresh_appdir(arch, mode)
            if mode == "full":
                build_full(appdir, arch, version)
            else:
                build_light(appdir, version)
            image = package_appimage(appdir, arch, mode, version)
            images.append((image, arch, mode))
    if not args.no_verify:
        for image, arch, mode in images:
            if arch == "x86_64":
                verify_native(image, mode)
            else:
                verify_foreign(image, arch)
    for image, _arch, _mode in images:
        print(f"artifact: {image}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
