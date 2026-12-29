# Third-party source and redistribution information — v2.0

The application code is AGPL-3.0-or-later, copyright (C) 2026 hyjys.
Releases up to and including 1.0 were published under GPL-3.0-or-later.
Project source, build scripts, font assets and tests:
https://github.com/hyjys/SCENE-App/tree/v2.0
Release archives (binaries, project source and dependency source):
https://github.com/hyjys/SCENE-App/releases/tag/v2.0

External components retain their own copyright and license. Each portable ZIP
includes LICENSE, licenses/, and the original Nanum Gothic OFL notice. The
manifest records the exact component versions and distributed file hashes.
`SCENE-App-v2.0-source.zip` includes the application sources, build scripts, tests,
font assets and dependency manifests. The FFmpeg corresponding source is a separate
release file, described below.
The separately supplied Python source ZIP below contains the pinned PyPI sources.
No third-party license is replaced by the application's AGPL notice.

## Python packages

`third-party-python-sources-v2.0.zip` on the same release contains the original
source distributions for the versions below, with an upstream URL and verified
SHA-256 for each file. `tools/package_sources.py` recreates this ZIP from `uv.lock`.
Use each PyPI release page's "Download files" / source distribution for an
independent copy. Build this application using README.md, pyproject.toml and uv.lock.

| Component | Version | License | Exact release/source |
| --- | --- | --- | --- |
| yt-dlp | 2026.12.12 | Unlicense | https://pypi.org/project/yt-dlp/2026.12.12/#files |
| yt-dlp-ejs | 0.9.0 | Unlicense; bundled JS: MIT/ISC | https://pypi.org/project/yt-dlp-ejs/0.9.0/#files |
| Brotli | 1.2.1 | MIT | https://pypi.org/project/brotli/1.2.1/#files |
| certifi | 2026.11.20 | MPL-2.0 | https://pypi.org/project/certifi/2026.11.20/#files |
| charset-normalizer | 3.5.3 | MIT | https://pypi.org/project/charset-normalizer/3.5.3/#files |
| idna | 3.22 | BSD-3-Clause | https://pypi.org/project/idna/3.22/#files |
| Mutagen | 1.48.1 | GPL-2.0-or-later | https://pypi.org/project/mutagen/1.48.1/#files |
| PyCryptodome (Cryptodome namespace) | 3.24.2 | BSD/public domain | https://pypi.org/project/pycryptodomex/3.24.2/#files |
| requests | 2.34.2 | Apache-2.0 | https://pypi.org/project/requests/2.34.2/#files |
| urllib3 | 2.8.1 | MIT | https://pypi.org/project/urllib3/2.8.1/#files |
| websockets | 17.4 | BSD-3-Clause | https://pypi.org/project/websockets/17.4/#files |
| python-docx | 1.2.0 | MIT | https://pypi.org/project/python-docx/1.2.0/#files |
| lxml | 6.2.1 | BSD-3-Clause; bundled XML libraries retain their notices | https://pypi.org/project/lxml/6.2.1/#files |
| typing_extensions | 4.16.0 | PSF-2.0 | https://pypi.org/project/typing_extensions/4.16.0/#files |
| PyMuPDF | 1.28.2 | AGPL-3.0; commercial alternative not used | https://pypi.org/project/PyMuPDF/1.28.2/#files |
| Nuitka (compiler; its runtime is part of the program) | 4.4.4 | AGPL-3.0 with the Nuitka Runtime Library Exception | https://pypi.org/project/nuitka/4.4.4/#files |

Publish the ZIP beside the binaries. A PyPI source distribution alone does not
necessarily contain the sources of every native library in its wheels; the
native-source references below are also required when preparing a complete
corresponding-source release.

yt-dlp and PyMuPDF are distributed as unmodified CPython bytecode and libraries in
`packages/`; the other modules are compiled into the program.

## Qt and Qt for Python

The interface uses PySide6 6.12.1 and the Qt 6.12.1 libraries of the
`pyside6-essentials`, `pyside6-addons` and `shiboken6` wheels, unmodified, under
LGPL-3.0-only. They are separate library files in the application folder, which may
be replaced with compatible builds of your own.

`third-party-qt-sources-v2.0.zip` on the same release holds the upstream source
archives of Qt Base, Qt Declarative, Qt Multimedia, Qt SVG, Qt WebView, Qt Shader
Tools, Qt WebChannel, Qt Positioning and Qt for Python. `vendor/qt-sources.json` records their URLs, sizes and
SHA-256 values. The Qt archives contain the notices of the third-party code in Qt.

- [Qt 6.12.1 source archives](https://download.qt.io/official_releases/qt/6.12/6.12.1/submodules/)
- [Building Qt from source](https://doc.qt.io/qt-6/build-sources.html)
- [Building Qt for Python](https://doc.qt.io/qtforpython-6/building_from_source/index.html)

## System web engines

Qt WebView shows pages with the engine that belongs to the system: Microsoft Edge
WebView2 on Windows, whose Evergreen Runtime is installed separately under
[Microsoft's terms](https://developer.microsoft.com/microsoft-edge/webview2/#download-section),
and WebKit on macOS. The Windows and macOS releases contain no browser engine.

## Qt WebEngine and Chromium (Linux only)

Linux has no engine that Qt WebView could use. The Linux releases therefore contain the
unmodified Qt WebEngine 6.140.0 of the `pyside6-webengine` 6.12.1.140 wheel, with Chromium
140.0.7339.264, as separate library files. Qt WebEngine is used under LGPL-3.0-only.
Chromium is under the BSD license in `licenses/Qt/CHROMIUM-LICENSE.txt` and contains
components under other licenses, including LGPL-2.1; `licenses/Qt/sboms/` lists the packages
of the wheel, and the source archive holds every notice.

`qtwebengine-everywhere-src-6.140.0.tar.xz` on the same release is the complete upstream
source, including Chromium. `vendor/webengine.json` records its URL, size and SHA-256.

- [Qt WebEngine 6.140.0 source](https://download.qt.io/official_releases/qtwebengine/6.140/6.140.0/src/)
- [Qt WebEngine licensing](https://doc.qt.io/qt-6/qtwebengine-licensing.html)
- [Building Qt WebEngine](https://doc.qt.io/qt-6/qtwebengine-platform-notes.html)

## AppImage runtime (Linux AppImage only)

The AppImage begins with the unmodified [type2-runtime](https://github.com/AppImage/type2-runtime)
20251108, MIT. It links libfuse 3.15.0 (LGPL-2.1), squashfuse, Zstandard, zlib, mimalloc and
musl statically. Notices are in `licenses/APPIMAGE-RUNTIME-LICENSES.txt`.
`third-party-appimage-sources-v2.0.zip` holds the sources of the runtime with its build
scripts and patches, of libfuse and of squashfuse; the runtime can be rebuilt with a
changed libfuse and put in place of the first 944,632 bytes of the AppImage.
`vendor/appimage.json` and `vendor/appimage-sources.json` pin the files.

## PDF viewer and MuPDF

PyMuPDF 1.28.2 and the installed MuPDF engine report version 1.28.2. They are used
under AGPL-3.0, not a proprietary Artifex license. Their AGPL notice is in the
installed distribution's COPYING and is collected with the package licenses.
[Upstream licensing](https://pymupdf.readthedocs.io/en/latest/about.html#license-and-copyright)
describes the AGPL/commercial alternatives. The application itself is licensed
under AGPL-3.0-or-later, so the combined work is distributed under AGPLv3. Mutagen
(GPL-2.0-or-later) is used under GPLv3, whose section 13 permits this combination.

Corresponding sources and build entry points:

- [PyMuPDF 1.28.2 source](https://github.com/pymupdf/PyMuPDF/tree/1.28.2)
  and its [setup.py](https://github.com/pymupdf/PyMuPDF/blob/1.28.2/setup.py).
- [MuPDF 1.28.2 source archive](https://mupdf.com/downloads/archive/mupdf-1.28.2-source.tar.gz),
  including its third-party source material and notices.
- [MuPDF build documentation](https://mupdf.readthedocs.io/en/latest/quick-start.html).

The PyMuPDF build script fetches its MuPDF source separately at build time.
Keep that archive and the relevant build instructions with the release's
corresponding sources; do not describe the PyPI-only archive as a complete
MuPDF source archive. Byte-for-byte reconstruction of upstream wheels is not claimed.

## Python and system libraries

The programs embed CPython 3.15.3: python.org's build on Windows, and the builds of
[python-build-standalone](https://github.com/astral-sh/python-build-standalone) on
macOS and Linux. The Python license, including incorporated third-party notices, is
`licenses/PYTHON-LICENSE.txt`. CPython source and build instructions:
https://www.python.org/downloads/release/python-3153/
https://github.com/python/cpython/tree/v3.15.3
Versions, sources and build scripts of the libraries inside those builds:
https://github.com/python/cpython/blob/v3.15.3/PCbuild/get_externals.bat
https://github.com/astral-sh/python-build-standalone

The Linux releases also contain AlmaLinux 9 libraries, unmodified except for their search path, that the program
needs. `licenses/system/README.txt` names the package, version, license and source
package of each one; their sources are at https://repo.almalinux.org/vault/.

## Deno

Deno 2.9.8 for Windows x64, macOS arm64 and Linux x86_64, unmodified, MIT. Original LICENSE.md is distributed as
licenses/DENO-LICENSE.txt. Exact binary URLs and SHA-256 values are in vendor/deno.json.
Source: https://github.com/denoland/deno/tree/v2.9.8
Source archive: https://github.com/denoland/deno/archive/refs/tags/v2.9.8.tar.gz
Build instructions: https://docs.deno.com/runtime/contributing/building_from_source/
Fetch integration: tools/fetch_vendor.py.

## Nanum Gothic

Unmodified NanumGothic-Regular.ttf and NanumGothic-Bold.ttf from the user-supplied
Nanum_Gothic.zip. SIL Open Font License 1.1 and the original copyright notice are
in assets/fonts/OFL.txt. ExtraBold is not used. Font sources are included in the
project's source archive; upstream: https://github.com/google/fonts/tree/main/ofl/nanumgothic

## FFmpeg

SCENE App runs the FFmpeg in `vendor/ffmpeg/` as a separate program. It is the
unmodified shared build for win64, macos-arm64 or linux64 of [TAS-FFMPEG](https://github.com/NevermindNilas/TAS-FFMPEG)
v9.0.2-1, licensed GPL-2.0-or-later as a whole. Upstream's complete notices are in
`licenses/FFmpeg/`, and the build's configure command is
`licenses/FFmpeg/configure-command.txt`. The complete corresponding source is on the
same release as `tas-ffmpeg-9.0.2-corresponding-source.tar.xz`. Checksums, revisions
and rebuilding are described in docs/FFMPEG-SOURCES.md; vendor/ffmpeg.json and
tools/fetch_vendor.py provide a reproducible download.

## FluidSynth and Fluid (R3) GM SoundFont

SCENE App invokes the FluidSynth 2.6.2 command-line program as a subprocess. On
Windows it is upstream's official x64 program, and the applications include
`fluidsynth.exe`, `libfluidsynth-3.dll` and `sndfile.dll` in `vendor/fluidsynth/`.
FluidSynth is LGPL-2.1-or-later. Its notice is in `licenses/FLUIDSYNTH-LICENSE.txt`.
The original binary archive, source and payload SHA-256 values are pinned in
`vendor/fluidsynth.json`. `tools/fetch_vendor.py` prepares this directory.

Upstream publishes no command-line program for macOS and Linux.
`tools/build_fluidsynth.py` compiles one there, unmodified, with static libsndfile,
Ogg, Vorbis, FLAC and Opus from the sources in the MIDI source archive. The object
files can be relinked with that script and a changed FluidSynth source.

- [FluidSynth 2.6.2 release and sources](https://github.com/FluidSynth/fluidsynth/releases/tag/v2.6.2).
- [FluidSynth Windows build recipe](https://github.com/FluidSynth/fluidsynth/blob/v2.6.2/.github/workflows/windows.yml),
  which builds this archive with MSVC v143 and the C++11 OS abstraction and uses
  the [libsndfile 1.2.2 Windows x64 release](https://github.com/libsndfile/libsndfile/releases/tag/1.2.2).
  The FluidSynth sources use the GCE-Math and Signalsmith Basics submodules
  pinned by the release tag. SDL3 support is disabled in the x64 build.

The libsndfile binary contains ALAC code and statically linked Ogg, Vorbis,
FLAC, Opus, LAME and mpg123 libraries. Their upstream notices, including the
licenses for the FluidSynth submodules, are in `licenses/MIDI-DEPENDENCY-LICENSES.txt`.
The [libsndfile Windows CI recipe](https://github.com/libsndfile/libsndfile/blob/1.2.2/.github/workflows/action.yml)
configures the shared library with static dependencies. The vcpkg snapshot
in the MIDI source archive contains build recipes and patches for the codec
versions in the shipped DLL. Its revision is a matching August 2023 snapshot.
The native sources and recipes can be used to rebuild the libraries. A
byte-for-byte reproduction of the upstream DLL build has not been verified.

The app uses one copy of the original stereo Fluid (R3) GM SoundFont from
Frank Wen, copyright 2000–2002, 2008, under the MIT license. Its notice is in
`licenses/FLUIDR3-LICENSE.txt`. The original GM SF2 in the
[Debian upstream source archive](https://deb.debian.org/debian/pool/main/f/fluid-soundfont/fluid-soundfont_3.1.orig.tar.gz)
matches the SHA-256 of the provided file. The bundled `FluidR3_GM.sf3` encodes
the samples with Ogg Vorbis. The SF3 went from 148,398,306 to 26,965,698 bytes
and retains the bank, program and preset names. The conversion settings and
checksums are in `vendor/fluidsynth.json`.

`tools/package_sources.py` also creates
`third-party-midi-sources-v2.0.zip`. Publish it with the binary ZIP and installer.
It includes the unmodified upstream SoundFont and FluidSynth sources,
dependency sources, vcpkg recipes and licenses. `vendor/midi-sources.json`
records the archive URLs, lengths and SHA-256 values.
