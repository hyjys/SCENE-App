# FFmpeg binary, corresponding source and build instructions

SCENE App v1.2 includes the unmodified **TAS-FFMPEG win64 shared** build of
FFmpeg 9.0.2, release `v9.0.2-1`. It is built with `--enable-gpl` and without
`--enable-nonfree`.

| Item | Pinned value |
| --- | --- |
| Upstream binary release | [v9.0.2-1](https://github.com/NevermindNilas/TAS-FFMPEG/releases/tag/v9.0.2-1) |
| Upstream ZIP | `tas-ffmpeg-9.0.2-win64.zip` (35,589,460 bytes) |
| ZIP SHA-256 | `02c6b86f35b0988e3428169d80b3da54da1cea9e45f86ddb1518a33d86fd2651` |
| FFmpeg source | tag [`n9.0.2`](https://github.com/FFmpeg/FFmpeg/tree/n9.0.2), commit `946fcce07b6dcd0331c8cc609192aeff5e1924f8` |
| Build system | commit [`ea69e257ac0cb15bf6e7502cc010d3597497de14`](https://github.com/NevermindNilas/TAS-FFMPEG/tree/v9.0.2-1) |
| Corresponding source | [`tas-ffmpeg-9.0.2-corresponding-source.tar.xz`](https://github.com/NevermindNilas/TAS-FFMPEG/releases/download/v9.0.2-1/tas-ffmpeg-9.0.2-corresponding-source.tar.xz) (377,175,092 bytes) |
| Corresponding source SHA-256 | `a444e6d26f8ab52ecc8e8831021e095410456703ef76eebe3221914cc28900f8` |
| License | GPL-2.0-or-later as a whole; see `licenses/FFmpeg/LICENSING.md` |

`vendor/ffmpeg.json` pins the size and SHA-256 of `ffmpeg.exe` and each of its DLLs.
`tools/fetch_ffmpeg.py` downloads the ZIP, checks these values and prepares
`vendor/ffmpeg/`; it never replaces a file that does not match.

## Source

The corresponding source archive is supplied with every SCENE App release that
includes this binary. According to upstream it holds the FFmpeg release tarball,
the exact commit of every library linked into the binaries, the patches applied to
FFmpeg, x264, x265 and libvpl, and the complete build system. A copy is made by

```powershell
.\.venv\Scripts\python.exe tools\package_dependency_sources.py
```

which writes the verified archive and its `.sha256` to `dist/`.

## Building

Extract the corresponding source archive and follow the build instructions in it.
The configure command of the shipped build is in
`licenses/FFmpeg/configure-command.txt` (`vendor/ffmpeg/share/tas-ffmpeg/` in a
source checkout), and `ffmpeg.exe -buildconf` reports it as well. SCENE App uses
the binary as published; it has not rebuilt it, and byte-for-byte identical output
is not claimed.
