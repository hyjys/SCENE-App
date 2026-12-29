# SCENE App v2.0

An application for preparing show audio and video and running it on stage, on **Windows, macOS and Linux**. Version 2.0 has a new interface built with Qt (PySide6). Repeated cues always continue without a gap, and playback moves to the new default output if a sound device disappears. Settings, tags, script orders and script cues of earlier versions are used as they are.

| System | File | Start |
| --- | --- | --- |
| Windows 10 (1809) or 11, x64 | `sceneapp-{version}-windows-x64-setup.exe`, or `scene-app.zip` without installing | Start menu, or `sceneapp.exe` in a writable folder |
| macOS 14 or later, Apple silicon | `sceneapp-{version}-macos-arm64.dmg` | Move SCENE App to Applications |
| Linux x86_64 with glibc 2.34 or later | `sceneapp-{version}-linux-x86_64.AppImage` | Make it executable (`chmod +x`) and run it |
| The same as a folder | `sceneapp-{version}-linux-x86_64.tar.xz` | `SCENE-App/sceneapp` |

FFmpeg, Deno, FluidSynth with the FluidR3 GM SoundFont and the fonts are included; keep the folders as they are distributed. The macOS app is not notarized: after the first attempt to open it, choose **System Settings → Privacy & Security → Open Anyway**.

Windows and macOS draw web pages with the system's own engine; only the Linux releases include Qt WebEngine (Chromium). Windows needs the **Microsoft Edge WebView2 Runtime**; if it is missing, follow the application's guidance to the [official download page](https://developer.microsoft.com/microsoft-edge/webview2/#download-section). Without FUSE, start the AppImage with `--appimage-extract-and-run`.

## Preparation mode

Enter a cue number and title, then download a URL or convert a local file. MP3 is the default; enable the video toggle for MP4. Audio selects the highest-bitrate audio-only format and uses libmp3lame VBR 2. Video is H.264 with MP3 VBR 2, and the default encoder `auto` uses the GPU: NVIDIA NVENC, AMD AMF or Intel Quick Sync on Windows, NVENC, VAAPI, AMF or Quick Sync on Linux, and VideoToolbox on macOS. SCENE first encodes a few frames to see what works, and uses libx264 when no GPU does or when a conversion fails. App settings show the encoder in use. GPU encoding is fast but can produce larger files; choose `libx264` (veryslow, CRF 20) when quality and size matter most. The former default, libx264 with veryslow, becomes `auto` when you update.

To audition a `.mid` or `.midi` file, choose it in **Convert a file to MP3** and click **Preview with FluidR3**. You can preview before entering a cue number or title. Click **Cancel preview** while it is preparing or **Stop preview** during playback. Changing the file, switching modes or starting conversion stops playback.

Selecting MIDI turns off MP4 output. **Convert + save MP3** uses the bundled FluidSynth and `FluidR3_GM.sf3` to synthesize the same instruments you hear in the preview, then FFmpeg encodes the MP3. Both operations work offline. Use the saved MP3 in Stage mode.

Standard MIDI Files in formats 0 and 1 with PPQN timing are supported. [FluidSynth MIDI file parser](https://github.com/FluidSynth/fluidsynth/blob/v2.6.2/src/midi/fluid_midi.c#L335-L354)

`007.50` / `Opening` produces `bgm007.50_Opening.mp3` or `.mp4` in `Downloads` beside the app on Windows, or in `SCENE App` inside your Downloads folder on macOS and Linux. Decimal numbers retain their spelling, with up to 12 digits excluding the decimal point. Duplicate names receive `(2)`, `(3)`, etc. Source files remain intact. Jobs provide progress, logs and cancellation. Network cancellation may wait for a request; site restrictions can prevent downloads. Local conversion works offline. Projector and blackout controls are provided in stage mode.

## BGM and SFX tags

Every list marks **BGM in blue and SFX in orange**. Tags are first taken from names and folders: files starting with `sfx` or `se`, and files in folders such as `SFX` or `효과음`, are SFX; other files starting with `bgm` are BGM. Anything else stays untagged. Click a tag or right-click a file to choose a tag, or return it to automatic. In Stage mode, right-click a folder name to tag everything in it. Choices are kept in `.scene-audio.json`; files are not renamed. In Preparation mode, choosing SFX saves `sfx7.5_Title.mp3`.

## Edit mode

Select the show's sound folder. Audio in subfolders is included; video is not listed.

**Cut editor.** Choose a file to see its waveform, then drag over it or type start and end times. Delete the selection, keep only the selection, silence it, or fade it in or out. Space plays or stops, Delete removes, Ctrl+Z / Ctrl+Y undo and redo, Ctrl+wheel zooms. Nothing is written until you save, either replacing the original or under another name.

You can also copy, cut and paste (Ctrl+C / X / V, also between cues), repeat a part to lengthen a short BGM, insert silence, trim silent ends, and crossfade the dashed joins with **Smooth joins**. Effects apply to the selection, or to the whole cue if nothing is selected; use **Preview** before **Apply**. They are volume (dB, with peak limiting), a three-band equalizer, independent pitch (semitones) and speed (%), noise reduction, and echo (room, hall, cave, echo, PA speaker). Noise reduction learns from the quietest half second, so it needs a part that holds only noise. However many effects you apply, MP3 encoding happens once, on saving.

**Mix tracks.** Double-click cues to stack them as tracks, or add the cue being cut or another file, including a video's sound. Drag a clip to move it in time or to another track; it snaps to other clips and the cursor. Drag its ends to change its length. Split (S), duplicate (Ctrl+D) and delete clips, set fades per clip, and volume (0–200%), mute and solo per track. **Save as new MP3** mixes what is audible and leaves the recordings unchanged. A mix lasts until the app closes, so save the result.

**Loudness matching.** Files are measured in EBU R128 loudness (LUFS) and matched **within BGM and within SFX**. The automatic target is the median of each group, or type your own. The table shows each waveform now and after matching. Untagged files are left out and files already at the target are not converted again. Peaks are limited when a file is raised a lot; one that still cannot reach the target is marked. A converted file's amplification returns to 100%, while volume and fade settings are kept. If any file fails or you cancel, the whole group is restored; a finished match can also be undone.

Results are MP3 with the same **libmp3lame VBR 2** settings as Preparation mode, so a WAV file becomes `.mp3`; script cues that name the old file find the new one. Replaced originals are kept in `.scene-originals` in the same folder. The app never clears that folder.

## Stage mode

Stage mode opens a maximized window. The left half loads audio and video from the selected folder **and its subfolders**. Files directly in the selected folder appear first. Subfolders appear below them in alphabetical/Korean name order; click **▶/▼** beside a folder name to expand or collapse it. Nested folders work the same way. Files within each folder use numeric cue order: bgm1, bgm2, bgm2.5, bgm10. Audio and video share the BGM numbering scheme. Each row and the current-track area provide play, pause, stop and fades. The current-track area includes seeking, elapsed/total time and volume.

**Script order.** Switch between **By number** and **Script order** above the list. Script order starts as the numbered list; drag **≡** or use ▲/▼ to move a cue, **Repeat** to list it again below, **+ Add** to insert cues from the folder, and **Remove** to take one off the list without touching the file. The order is saved in `.scene-order.json` in the selected folder, and a folder that has one opens with it. A missing file keeps its place, and an order survives converting a WAV to MP3 in Edit mode.

**From comments.** If the script carries Google Docs comments such as `BGM 1` or `SFX thunder`, download it as Microsoft Word (.docx) and choose **Script order → From comments**. The open DOCX script, or one you pick, is searched for cue numbers and names, and cues are listed in the order of the sentences they are attached to. Ambiguous or unknown cues wait for your choice, comments that stop a cue are left unticked, and nothing changes until you apply the result. The script is not modified.

**SFX over BGM.** Cues tagged **SFX** play without stopping the BGM and can overlap each other; pressing play again restarts one. The SFX strip at the bottom sets their volume and stops them all. The current-track area, and script cues without a target, control the BGM. BGM, untagged cues and video still play one at a time.

**Repeat.** Press **Loop** on a row, or **Repeat cue** below, to play a cue until you stop it. The choice is saved per cue and also works for SFX. Turned on during playback, it continues after the current pass; turned off, the current pass is the last. Passes follow without a gap.

**Skipping silence.** An app setting makes every cue start where its sound starts, and **Cue settings → Silence at both ends** overrides it per cue. Files are not changed. Positions, including those of seek cues, then count from the new start. Video is not affected.

Default fades are three seconds, 0→100% in and 100→0% out. Global settings define normal volume and fade duration/start/end levels. Right-click a file or use its settings button for overrides; restore global defaults to remove overrides. `.scene-audio.json` in the writable media folder stores them. Application volume does not change the system mixer.

The right half opens TXT, DOCX and PDF scripts. DOCX paragraph/table text and direct run emphasis/colors are imported, without reproducing Word pagination. PDF pages are shown one at a time in proportion, with navigation and zoom. Select text or drag a PDF rectangle to add highlighting, display color or an audio cue. PDF ink recoloring is a display effect on the selected region.

Audio cues support play, pause, stop, fade in/out, volume (%) and seeking (seconds). Targets can be cue numbers or filenames; an empty target means the current track. Use the locate button to find a cue in the script and **GO** to execute it. Opening or scrolling a script and selecting a cue do not start playback.

Notes live beside the script in files such as `Script.docx.scene.json`. The original remains intact. Keep both files in a writable folder. If the original changes, old notes are not applied to potentially wrong offsets; a later note save backs up the previous sidecar. Leaving stage mode stops audio and projector video while retaining the open script.

## Projector and blackout

Connect a secondary display and extend the desktop to it (**Win+P → Extend** on Windows; turn mirroring off on macOS). The stage screen's lower-right controls offer blackout, video selection, pause, resume and stop. Video cues in the list also play on the secondary screen and use per-file volume/fades. Video fades affect image brightness and audio. Enabling blackout stops video.

The primary monitor is not covered. On Windows the internal device DISPLAY2 is preferred among secondary displays; its name may differ from Settings display numbers. There, move the pointer over blackout and press/release Alt+F4 to remove only the cover; on macOS and Linux use Blackout OFF. Esc/clicks do not remove blackout. A disconnected blackout target is hidden until reconnection; a disconnected video target stops playback. After a click, the video window closes with Esc or Alt+F4. Closing the app clears outputs.

Blackout integrates SCENE BlackScreen 1.0 behavior. Epson PJ and DDC/CI are excluded. A black image does not physically block projector light. Actual secondary-projector playback, synchronization, scaling and disconnection still need rehearsal on performance equipment; this development environment has not verified a physical projector output.

## Independent local/web sources

Set audio and script sources independently in global settings or switch either panel locally. Web panels use Edge WebView2 on Windows, WebKit on macOS and the included Qt WebEngine (Chromium) on Linux to display Google Search, Docs, Drive and other websites. If Google restricts sign-in from embedded browsers, open the page in your own browser with the button in the panel. Missing WebView2 Runtime produces installation guidance; local features remain available.

For a Google Docs share link readable without login, the Google script import downloads plain text into the local viewer for annotations/cues. It does not synchronize notes or formatting back to Google. Download private documents through a browser, then open them locally. For local transport and script cues on Drive audio, download media into the selected folder. Web-page playback buttons do not automatically control the local cue engine.

Global configuration is `settings.json` in `%APPDATA%\SCENE App` (Windows), `~/Library/Application Support/SCENE App` (macOS) or `~/.config/SCENE App` (Linux); imported Google scripts are in its `Google 대본` subfolder. The interface follows the system's display language: Korean, or English for every other language.

### Web pages on Linux

Distributions that restrict user namespaces, such as Ubuntu 23.10 and later, keep Chromium from isolating web pages. SCENE does not turn that isolation off; it shows a notice instead. Allow it once as follows. Without it, **Open in browser** and everything else still work.

```bash
curl -fLO https://raw.githubusercontent.com/hyjys/SCENE-App/v2.0/installer/scene-app.apparmor
sudo install -m 644 scene-app.apparmor /etc/apparmor.d/scene-app
sudo apparmor_parser -r /etc/apparmor.d/scene-app
```

The profile permits user namespaces for programs named `sceneapp`.

## Updates and manual releases

Preparation mode can check GitHub's latest stable release on startup; disable this in settings if desired. The header offers check, download and an explicit close-and-install step. Update installation is blocked in stage mode. Downloads can be cancelled and installation never begins merely from a release check.

On macOS and Linux the app announces a new version and opens its release page. On Windows the updater reads `hyjys/SCENE-App` Releases and accepts `sceneapp-{version}-windows-x64.exe` and `sceneapp-{version}-windows-x64-setup.exe`. Publish numeric tags such as `v2.0` and upload the matching files manually. The official release location, declared size and available SHA-256 are checked.

`installer/sceneapp.iss` is based on the supplied v0.3 script and preserves AppId `{09594B09-BD34-4B71-90C2-2E8A1349D7B2}`, lzma2/ultra64 maximum compression, solid compression and separate LZMA process/thread settings.

## Build and sources

[uv](https://docs.astral.sh/uv/) prepares Python 3.15.3 and the dependencies pinned in `uv.lock`.

```
uv sync --group build
uv run tools/fetch_vendor.py
uv run --with cmake --with ninja tools/build_fluidsynth.py   # macOS and Linux only
uv run scene_app.py
uv run python -m unittest discover -s tests
uv run --group build tools/build.py                          # --installer on Windows with Inno Setup 7
uv run --group build tools/verify_releases.py
uv run --group build tools/package_sources.py
```

Releases are compiled with Nuitka. The **Build SCENE App** workflow does this for all three systems on `windows-latest`, `macos-latest` and a `manylinux_2_34` container on `ubuntu-latest`. Results are in `dist/` with SHA-256 files. Publish the project, Python, Qt, Qt WebEngine, MIDI, AppImage and FFmpeg sources beside the release.

From v1.1, project code is AGPL-3.0-or-later, matching the bundled PyMuPDF/MuPDF (AGPL-3.0). Releases up to v1.0 remain GPL-3.0-or-later. Fonts and dependencies retain their licenses. See LICENSE, licenses/, assets/fonts/OFL.txt and THIRD_PARTY_SOURCES.md.

[Releases](https://github.com/hyjys/SCENE-App/releases/latest) · [Project](https://github.com/hyjys/SCENE-App)
