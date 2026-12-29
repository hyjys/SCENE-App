# SCENE App 작업 지침

SCENE 공연의 음원 준비·편집과 무대 진행을 위한 PySide6 앱이다. Windows x64, macOS arm64(14 이상), Linux x86_64(glibc 2.34 이상)를 지원한다. 이 파일은 Codex와 Claude Code의 공통 프로젝트 지침이다. Claude Code용 `CLAUDE.md`는 이 파일을 불러온다. 사용자 기능은 [README](README.md), 버전별 변경은 [CHANGELOG](CHANGELOG.md), 배포 소스와 라이선스는 [THIRD_PARTY_SOURCES](THIRD_PARTY_SOURCES.md)를 참고한다.

## 작업 시작

- 원격 저장소는 `hyjys/SCENE-App`이다. 기본 브랜치이자 릴리스 브랜치는 `v2`다. v1.2까지의 `main`은 `v1-legacy`로 이름을 바꿔 보존하며 새 작업을 넣지 않는다. 버전 작업은 `scene-v<버전>` 브랜치에서 하고 `v2`로 합친다. 작업 시점의 상태는 Git으로 다시 확인한다.
- `git status --short --branch`로 현재 브랜치와 변경 사항을 확인하고 `git fetch origin`을 실행한다. 새 작업은 `git switch -c <새-브랜치> origin/v2`으로 시작한다. 기존 변경이 있으면 먼저 확인하고 보존한다. 이미 해당 작업 브랜치에 있다면 그 브랜치를 이어 쓴다.
- 이 프로젝트는 한글이 든 경로와 파일명을 사용한다. 경로 비교는 정규화한 값으로 검사하고 파일 읽기·쓰기는 UTF-8을 명시한다. 요청 범위 밖의 변경이나 사용자 파일을 덮어쓰지 않는다.

## 코드 지도

| 위치 | 역할 |
| --- | --- |
| `scene_app.py`, `scene_stage.py` | 진입점과 준비 모드, 모드 전환, 무대의 좌우 패널·앱 설정·공개 Google Docs 텍스트 가져오기 |
| `backend.py`, `scene_backend.py`, `scene_video.py` | 내장 `yt_dlp.YoutubeDL`, FFmpeg 변환, MIDI 합성·MP3 변환, 작업 취소와 번들 프로그램 경로(`tool_path`) |
| `scene_platform.py`, `scene_displays.py` | 세 시스템의 차이(폴더, 프로세스)와 보조 화면 선택·창 배치 |
| `scene_audio.py`, `scene_player.py`, `scene_cache.py` | 위젯 없는 재생 로직(`AudioPreparation`, `AudioTransport`, `CueDeck`), `QAudioSink` 재생기, 임시 PCM 캐시 폴더 |
| `scene_cue_panel.py`, `scene_order.py`, `scene_comments.py` | 무대 음향 패널과 음원 설정 창, 대본순 목록, Word 댓글로 대본순 채우기 |
| `scene_library.py` | 큐 정렬, BGM·SFX 딱지, `.scene-audio.json`, `.scene-order.json`, 원본을 보관하는 파일 교체·복원 |
| `scene_editor.py`, `scene_wave_view.py`, `scene_waveform.py` | 편집 모드 화면과 작업 관리, 직접 그리는 음파·음원 표, 비파괴 컷 편집 |
| `scene_effects.py`, `scene_effect_bar.py` | 구간 효과(FFmpeg)와 크로스페이드, 효과 설정 막대 |
| `scene_mix.py`, `scene_mixer.py` | 멀티트랙 모델과 합성, 트랙 합치기 화면 |
| `scene_leveler.py`, `scene_loudness.py` | 음파 크기 맞추기 화면, EBU R128 분석과 일괄 변환·되돌리기 |
| `scene_script.py` | TXT/DOCX/PDF 대본 뷰어, 표시 저장과 GO 큐 |
| `scene_web.py` | Qt WebView(Windows WebView2, macOS WebKit)와 Linux의 Qt WebEngine, Runtime·샌드박스 검사와 프로필 |
| `scene_gpu.py` | GPU 감지와 실제로 되는 H.264 인코더 선택, 인코더별 FFmpeg 옵션 |
| `scene_blackscreen.py`, `scene_cover.py` | Windows의 Win32 암전, macOS·Linux의 Qt 암전. 상태 이름과 메서드가 같다 |
| `scene_projector.py` | FFmpeg 영상 출력과 출력 세션 정리 |
| `scene_settings.py`, `scene_updates.py` | 전역 설정과 GitHub 릴리스 확인, Windows 설치 업데이트 |
| `scene_tasks.py`, `ui_theme.py` | 스레드 메시지(`Mailbox`)·타이머(`Scheduler`), 버전·글꼴·스타일과 공용 위젯 |
| `i18n.py`, `ui_translations.py` | 시스템 표시 언어 기반 한·영 UI |
| `tools/`, `vendor/`, `installer/` | 번들 프로그램 준비, Nuitka 빌드·검증, 소스 배포, Inno Setup |

## 기능을 수정할 때 지킬 동작

- 준비 모드는 BGM 번호와 제목을 받아 링크를 다운로드하거나 로컬 파일을 변환한다. 기본은 최고 비트레이트 오디오 전용 형식을 사용한 MP3 `libmp3lame` VBR 2다. MP4의 인코더 기본값 `auto`는 `scene_gpu.best_encoder()`가 NVIDIA·AMD·Intel GPU(macOS는 VideoToolbox)를 찾아 몇 프레임을 실제로 인코딩해 보고 고른다. 되는 것이 없거나 변환에 실패하면 `libx264`를 쓰고, 사용자가 직접 고른 인코더는 바꾸지 않는다. 감지는 시간이 걸리므로 화면 스레드에서 부르지 않는다. 소리는 MP3 VBR 2다. 번호의 입력 표기(`007.50` → `bgm007.50_제목.mp3`), 원본 보존, 이름 충돌 처리와 취소 동작을 유지한다.
- `.mid`·`.midi`는 FluidSynth와 동봉된 `FluidR3_GM.sf3`로 합성한다. 미리듣기와 MP3 변환은 같은 음색을 사용하고, MIDI 선택 시 영상 저장을 비활성화한다. 지원 범위는 박자 기반(PPQN) MIDI 형식 0·1이다. 파일·모드 변경, 변환 시작, 취소·종료 시 미리듣기와 임시 파일을 정리한다.
- 무대 모드는 최대화 창이다. 암전과 프로젝터 제어는 무대 우하단에 둔다. Windows 암전은 SCENE BlackScreen 1.0의 Win32 검정 오버레이 방식이다. 주 화면을 제외하고 `DISPLAY2`를 우선하며, 보조 화면 분리·재연결과 Alt+F4 해제 동작을 보존한다. 암전을 켜면 영상을 정지한다. 준비 모드 복귀 시 음원과 프로젝터 영상을 정리한다.
- 음원·영상은 선택 폴더의 파일을 먼저 표시하고 하위 폴더를 이름순으로 접을 수 있게 묶는다. 각 폴더 안에서는 `Decimal` BGM 번호순(`1`, `2`, `2.5`, `10`)을 유지한다. 중첩 폴더를 탐색할 때 symlink·junction을 건너뛴다. 개별 설정은 각 파일이 실제로 속한 디렉터리의 `.scene-audio.json`에 파일명으로 저장한다. 폴더 전환 뒤 이전 폴더의 재생 중 음원을 편집하는 경우와 다른 폴더의 동명 파일을 구분한다.
- SFX 딱지가 붙은 음원은 각자의 `AudioTransport`로 BGM 위에 겹쳐 재생한다. BGM·딱지 없는 음원·영상은 주 채널에서 하나만 재생한다. SFX는 BGM의 재생·대기 요청을 취소하지 않으며, 전체 정지·폴더 전환·파일 교체·종료 때는 함께 정리한다. 재생 중에 딱지를 바꿔도 그 소리의 조작은 원래 채널로 간다.
- 대본순은 선택한 폴더의 `.scene-order.json`에 상대 경로로 저장하고 같은 파일을 여러 번 허용한다. 처음 바꾸기 전에는 파일을 만들지 않고 번호순을 따른다. 없는 파일의 자리는 남기고, 읽을 수 없는 파일은 백업한 뒤에만 덮어쓴다. 대본 큐의 대상 찾기는 중복 없는 `tracks`로 한다.
- Word 댓글은 `python-docx`로 읽기만 한다. 음원이 하나로 정해질 때만 자동 선택하고, 후보가 여럿이거나 없으면 사용자가 고르게 한다. 사용자가 만든 순서는 확인 없이 바꾸지 않는다.
- 소리 장치는 여는 데 1초 가까이 걸릴 수 있어 `scene_player`의 오디오 스레드에서만 다룬다. 화면 스레드에서 `QAudioSink`를 만들거나 기다리지 않는다. 장치와 그 스트림은 오디오 스레드에서 순서대로 바로 지운다(`_Voice._drop_sink`). `deleteLater()`나 파이썬의 참조 정리에 맡기면 앱이 간헐적으로 죽는다. 파일을 놓아야 하는 `close()`만 완료를 기다린다.
- 나눔고딕은 macOS의 내려받기 글꼴 목록에도 있다. `scene_platform.register_font`로 동봉 글꼴을 시스템에 등록하지 않으면 이모지 같은 글자에서 macOS가 내려받기를 기다리며 멈춘다.
- 사용자에게 보이는 기호는 나눔고딕에 있는 글자만 쓴다. `tests/test_i18n.py`가 검사한다. 긴 한 줄 글자는 `LineLabel`, 파일명 줄바꿈은 `NameLabel`을 사용한다. 폭 없는 문자도 나눔고딕에 없으므로 넣지 않는다.
- v0.8의 파일별 증폭은 음원 설정에서 0~1000%로 지정하며 기본 100%는 원본 음량이다. 원본을 보존하고 FFmpeg로 준비한 임시 PCM 재생 캐시에 적용한다. 일반 재생 볼륨과 페이드 시작·종료 볼륨은 0~100% 범위를 유지한다. 캐시는 경로·원본 변경 여부·증폭값을 구분하고, 준비 중인 재생 요청도 해당 증폭값과 일치해야 한다. 기존 설정에 증폭값이 없으면 기본값을 사용한다.
- 증폭과 무음 건너뛰기(`skip_silence`)는 `Rendition`으로 구분한 임시 PCM에 적용한다. 1곡 반복(`loop`)은 `scene_player._Stream`이 같은 PCM을 틈 없이 되감아 처리한다. 반복을 끄면 지금 바퀴까지만 재생한다. 위치와 길이는 항상 한 바퀴 기준이다. `loop`는 볼륨 기본값 초기화와 별개로 유지하고, `skip_silence`가 없는 음원은 앱 설정을 따른다.
- 편집 구간(`Segment`)은 원본이나 효과 결과(`Source`)를 가리킨다. 효과는 새 `Source`를 만들고 원본 PCM을 바꾸지 않는다. 쓰지 않는 `Source`는 실행 취소 기록과 클립보드까지 확인한 뒤 닫는다. 길이가 같은 효과는 앞뒤 소리와 10ms 겹쳐 이음매를 만들지 않는다. `afftdn`은 25ms 늦고 `afir`는 울림만 돌려주므로 원음을 따로 섞는다.
- 트랙 합치기는 44.1kHz 스테레오로 읽어 합치고 원본을 바꾸지 않는다. 작업은 폴더를 바꿔도 유지하며 앱을 닫을 때 저장 여부를 묻는다.
- 편집 모드의 결과는 `backend.mp3_command`로 만든 준비 모드와 같은 MP3 VBR 2다. 파일을 바꿀 때는 `scene_library.replace_media`로 원본을 같은 폴더의 `.scene-originals`에 옮기고 설정 항목을 이어 준다. 이 폴더는 목록에서 제외하고 자동으로 지우지 않는다. 컷 편집은 저장 전까지 원본을 바꾸지 않으며, 열었던 원본이 바뀌었으면 교체를 거부한다.
- 음파 크기 맞추기는 같은 딱지끼리만 하고, 하나라도 실패·취소되면 전체를 되돌린다. 변환한 파일의 증폭은 소리에 반영했으므로 100%로 되돌린다. 교체 중에는 모드 전환과 종료를 막거나 끝날 때까지 기다린다.
- 딱지는 `sfx`·`se` 파일명, 효과음 폴더, `bgm` 파일명 순으로 자동 구분하고, 직접 지정한 값은 `.scene-audio.json`의 `category`에 둔다. BGM은 파랑, SFX는 주황을 모든 화면에서 같게 쓴다.
- 화면·오류 문구는 `i18n.tr()`에 한국어로 쓰고 `ui_translations.py`에 영어를 함께 추가한다. 빠진 번역은 `tests/test_i18n.py`가 찾는다. CI는 영어 환경이므로 한국어 문구를 확인하는 테스트는 `set_language("ko")`를 먼저 호출한다.
- 대본의 TXT/DOCX/PDF 원본을 보존하고 표시와 큐를 `<원본 파일명>.scene.json`에 저장한다. 원본 변경 시 이전 좌표·범위를 적용하지 않는 검사와 재저장 전 백업을 유지한다. 큐는 사용자가 **GO**를 누를 때 실행하며 문서 열기·스크롤·큐 선택은 탐색으로 남긴다. 같은 번호나 이름이 여럿이면 파일명 또는 상대 경로로 대상을 특정할 수 있게 한다.
- 음향과 대본의 로컬·웹 선택 및 URL은 독립적이다. Windows와 macOS의 웹 엔진은 Qt WebView로 부르는 시스템 엔진이다. **Chromium(Qt WebEngine)은 Linux에만 넣는다.** 그래서 `pyside6` 대신 `pyside6-essentials`와 `pyside6-addons`를 쓰고 `pyside6-webengine`에는 Linux 조건을 붙인다. Linux가 Chromium의 샌드박스를 막으면 앱 전체가 종료되므로 `sandbox_problem()`으로 먼저 확인하고, 샌드박스를 끄는 대신 `installer/scene-app.apparmor` 안내를 보여 준다. Runtime이 없을 때의 안내와 외부 브라우저, 공개 Docs 텍스트 가져오기를 유지한다. `QtWebView.initialize()`는 `QApplication`보다 먼저 부르고, 숨긴 패널은 URL을 보존한 채 웹 세션을 정리한다.
- 위젯은 메인 스레드에서만 만진다. 작업 스레드는 `Mailbox.post`로 알리고, 주기적으로 묻는 타이머는 소리나 시간이 흐르는 동안에만 돌린다. 작은 화면에서도 대본 본문과 오디오 큐 목록을 사용할 수 있도록 높이 배분을 검증한다. 작업 종료·취소 시 작업 스레드, 프로세스, 임시 재생 파일의 수명도 확인한다.
- 전역 설정은 `scene_platform.user_folder("config")/SCENE App/settings.json`(Windows는 `%APPDATA%`), WebView2 프로필은 `%LOCALAPPDATA%\SCENE-App\WebView2`를 사용한다. 저장 폴더는 Windows에서 실행 파일 옆 `Downloads`, 그 밖에서는 `~/Downloads/SCENE App`이다. 설정 경로나 사이드카 형식을 바꿀 때 기존 공연 자료와 설치본에서 이어지는 동작을 검증한다.

## 실행과 검증

uv 프로젝트다. Python은 `.python-version`, 의존성은 `pyproject.toml`과 `uv.lock`으로 고정한다. 의존성을 바꾸면 `uv lock`을 실행해 함께 커밋한다.

```powershell
uv sync --group build
uv run tools/fetch_vendor.py                                # FFmpeg, Deno, FluidSynth, FluidR3
uv run --with cmake --with ninja tools/build_fluidsynth.py  # macOS와 Linux에서만
uv run scene_app.py
uv run python -m unittest discover -s tests -v
```

- 기능 변경 시 관련 `tests/test_*.py`에 회귀 테스트를 추가하고 전체 테스트 결과를 확인한다. UI 테스트는 `tests/support.py`의 `QtCase`를 쓴다. Qt의 `offscreen` 플랫폼에서 돌아 화면에 창이 뜨지 않는다. 슬롯에서 난 예외도 실패로 처리한다.
- macOS와 Linux는 로컬이 아니라 GitHub Actions로 확인한다. 빌드 환경은 `windows-latest`(AMD64), `xcode-27`(ARM64), `ubuntu-latest` 위의 `manylinux_2_34` 컨테이너(AMD64) 세 가지로 고정한다. PySide6 6.12 휠의 최소 glibc가 2.34다.
- `.github/workflows/check.yml`은 푸시·PR마다 세 시스템에서 테스트한다. `build.yml`은 수동으로 실행하며 배포본을 만들고 풀어서 실제로 실행한 뒤 아티팩트로 올린다. 준비 단계는 `.github/actions/prepare`를 함께 쓴다.
- 실제 프로젝터 연결·음향 동기, 하드웨어 인코더, Google 로그인·편집은 공연 장비나 계정으로 확인할 항목이다. 모의 테스트와 배포본 검증 결과는 현장 확인과 구분해서 기록한다.

## 배포

```powershell
uv run --group build tools/build.py --installer   # macOS와 Linux에서는 --installer 없이
uv run --group build tools/verify_releases.py
uv run --group build tools/package_sources.py
```

- Nuitka 옵션은 `tools/build.py`에 있다. Windows에서는 `--experimental=force-dependencies-pefile`이 필요하다. 기본 도구 `depends.exe`는 한글 경로를 읽지 못해 Qt DLL을 조용히 빠뜨린다.
- `yt_dlp`와 `pymupdf`는 자동 생성 코드가 많아 Nuitka가 분석하는 데 몇 시간이 걸린다. 그래서 컴파일하지 않고 `packages/`에 `.pyc`로 넣으며 `backend.py`가 import 경로에 더한다. 두 패키지가 쓰는 표준 라이브러리는 `build.bytecode_needs()`가 찾아 포함하고, yt-dlp가 선택적으로 쓰는 외부 패키지는 `YT_DLP_USES`에 적는다.
- `--installer`에는 Inno Setup 7 이상이 필요하며 `--inno`로 `ISCC.exe`를 지정할 수 있다. `installer/sceneapp.iss`의 기존 AppId `{09594B09-BD34-4B71-90C2-2E8A1349D7B2}`, 사용자별 기본 설치, `lzma2/ultra64`, solid 압축, 별도 LZMA 프로세스와 블록 스레드 4개를 유지한다. 설치 폴더의 `Downloads`는 사용자 파일이므로 지우지 않는다.
- macOS 앱은 임시(ad-hoc) 서명만 하고 공증하지 않는다.
- Nuitka는 Linux의 시스템 라이브러리를 거의 넣지 않는다. `build.add_linux_libraries()`가 어느 데스크톱에나 있는 것(`HOST_LIBRARIES`)을 뺀 나머지를 모두 넣는다. 빌드 컨테이너에는 필요한 것이 다 있어 그 안의 검증만으로는 빠진 것이 드러나지 않는다.
- AppImage는 고정한 type2-runtime(`vendor/appimage.json`) 뒤에 `mksquashfs` 결과를 이어 붙여 만든다. `build.yml`의 `appimage` 작업이 빌드 컨테이너가 아닌 Ubuntu에서 일반 계정과 샌드박스로 실행해 본다.
- 아이콘은 `ui_theme.draw_icon`이 그린다. 바꾸면 `uv run --with pillow tools/make_icons.py`로 `installer/`의 파일을 다시 만든다.
- 업데이터는 `hyjys/SCENE-App`의 숫자 버전 정식 릴리스를 확인한다. Windows는 `sceneapp-{version}-windows-x64.exe`와 `…-windows-x64-setup.exe`를 받아 설치하고, macOS와 Linux는 `sceneapp-{version}-macos-arm64.dmg`, `sceneapp-{version}-linux-x86_64.tar.xz`·`.AppImage`가 있으면 릴리스 페이지를 연다. 공식 자산 URL, 크기, 제공된 SHA-256 검사를 유지한다. 설치는 준비 모드에서 사용자가 명시적으로 시작한다.
- 버전은 `ui_theme.py`의 `VERSION`이 기준이고 `pyproject.toml`과 같아야 한다(`tests/test_release.py`). 배포 문서의 파일명과 링크는 이전 버전 번호를 검색해 함께 고친다.
- 릴리스에는 세 시스템의 배포본, `SCENE-App-v<버전>-source.zip`, `third-party-python-sources`, `third-party-qt-sources`, `third-party-midi-sources`, `third-party-appimage-sources`의 `-v<버전>.zip`과 FFmpeg 대응 소스 `tas-ffmpeg-9.0.2-corresponding-source.tar.xz`, Qt WebEngine 소스 `qtwebengine-everywhere-src-6.140.0.tar.xz`를 함께 제공한다. 개별 `.sha256`과 `release-verification.json`을 확인한다.
- 프로젝트 코드는 v1.1부터 PyMuPDF/MuPDF에 맞춘 AGPL-3.0-or-later다. PyMuPDF/MuPDF의 AGPLv3, Qt·PySide6의 LGPLv3, FFmpeg의 GPL-2.0-or-later, FluidSynth의 LGPL-2.1-or-later, FluidR3 사운드폰트 및 각 구성요소의 라이선스·대응 소스 안내를 유지한다.
