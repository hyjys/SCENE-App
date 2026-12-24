# SCENE App 작업 지침

SCENE 공연의 음원 준비·편집과 무대 진행을 위한 Windows 10/11 x64 앱이다. 이 파일은 Codex와 Claude Code의 공통 프로젝트 지침이다. Claude Code용 `CLAUDE.md`는 이 파일을 불러온다. 사용자 기능은 [README](README.md), 버전별 변경은 [CHANGELOG](CHANGELOG.md), 배포 소스와 라이선스는 [THIRD_PARTY_SOURCES](THIRD_PARTY_SOURCES.md)를 참고한다.

## 작업 시작

- 원격 저장소는 `hyjys/SCENE-App`이다. 2026-12-22 확인 기준 원격 `main`은 v1.0을 병합한 `6f3135e`이고 다른 원격 브랜치는 없다. 작업 시점의 상태는 Git으로 다시 확인한다.
- `git status --short --branch`로 현재 브랜치와 변경 사항을 확인하고 `git fetch origin`을 실행한다. 새 작업은 `git switch -c <새-브랜치> origin/main`으로 시작한다. 기존 변경이 있으면 먼저 확인하고 보존한다. 이미 해당 작업 브랜치에 있다면 그 브랜치를 이어 쓴다.
- 이 프로젝트는 Windows 경로와 한글 파일명을 사용한다. 경로 비교는 정규화한 값으로 검사하고 파일 읽기·쓰기는 UTF-8을 명시한다. 요청 범위 밖의 변경이나 사용자 파일을 덮어쓰지 않는다.

## 코드 지도

| 위치 | 역할 |
| --- | --- |
| `scene_app.py`, `scene_stage.py` | CustomTkinter 진입점, 준비·무대 전환, 좌우 패널과 공개 Google Docs 텍스트 가져오기 |
| `backend.py`, `scene_backend.py`, `scene_video.py` | 내장 `yt_dlp.YoutubeDL`, FFmpeg 변환, MIDI 미리듣기·MP3 변환과 작업 취소 |
| `scene_audio.py`, `scene_cache.py` | 음원·영상 트리, MCI 재생, 볼륨·페이드와 파일별 증폭 설정, 임시 PCM 캐시 폴더 |
| `scene_library.py` | 큐 정렬, BGM·SFX 딱지, `.scene-audio.json`, 대본순 `.scene-order.json`, 원본을 보관하는 파일 교체·복원 |
| `scene_order.py`, `scene_comments.py` | 대본순 목록(드래그·중복 항목), Word 댓글에서 음원을 찾아 대본순으로 채우기 |
| `scene_editor.py`, `scene_wave_view.py`, `scene_waveform.py` | 편집 모드 화면과 작업 관리, 음파·시간축 표시, 비파괴 컷 편집 |
| `scene_effects.py`, `scene_effect_bar.py` | 구간 효과(FFmpeg)와 크로스페이드, 효과 설정 막대 |
| `scene_mix.py`, `scene_mixer.py` | 멀티트랙 모델과 합성, 트랙 합치기 화면 |
| `scene_leveler.py`, `scene_loudness.py` | 음파 크기 맞추기 화면, EBU R128 분석과 일괄 변환·되돌리기 |
| `scene_script.py` | TXT/DOCX/PDF 대본 뷰어, 표시 저장과 GO 큐 |
| `scene_web.py` | `tkwebview` 기반 WebView2, Runtime 검사, 브라우저 프로필과 네이티브 세션 정리 |
| `scene_blackscreen.py`, `scene_projector.py` | Win32 보조 화면 암전, FFmpeg 영상 출력과 출력 세션 정리 |
| `scene_settings.py`, `scene_updates.py` | 전역 설정과 GitHub 릴리스 기반 설치 업데이트 |
| `ui_theme.py`, `i18n.py`, `ui_translations.py` | 버전, 테마·나눔고딕, Windows 표시 언어 기반 한·영 UI |
| `tools/`, `vendor/`, `installer/` | 런타임 준비, 패키징·배포 검증, 네이티브 구성요소와 Inno Setup |

## 기능을 수정할 때 지킬 동작

- 준비 모드는 BGM 번호와 제목을 받아 링크를 다운로드하거나 로컬 파일을 변환한다. 기본은 최고 비트레이트 오디오 전용 형식을 사용한 MP3 `libmp3lame` VBR 2다. MP4 기본은 `libx264` / `veryslow` / CRF 20과 MP3 VBR 2이며 AMF·NVENC·QSV는 선택 사항이다. 번호의 입력 표기(`007.50` → `bgm007.50_제목.mp3`), 원본 보존, 이름 충돌 처리와 취소 동작을 유지한다.
- `.mid`·`.midi`는 FluidSynth와 동봉된 `FluidR3_GM.sf3`로 합성한다. 미리듣기와 MP3 변환은 같은 음색을 사용하고, MIDI 선택 시 영상 저장을 비활성화한다. 지원 범위는 박자 기반(PPQN) MIDI 형식 0·1이다. 파일·모드 변경, 변환 시작, 취소·종료 시 미리듣기와 임시 파일을 정리한다.
- 무대 모드는 최대화 창이다. 암전과 프로젝터 제어는 무대 우하단에 둔다. 암전은 SCENE BlackScreen 1.0의 Win32 검정 오버레이 방식이다. 주 화면을 제외하고 `DISPLAY2`를 우선하며, 보조 화면 분리·재연결과 Alt+F4 해제 동작을 보존한다. 암전을 켜면 영상을 정지한다. 준비 모드 복귀 시 음원과 프로젝터 영상을 정리한다.
- 음원·영상은 선택 폴더의 파일을 먼저 표시하고 하위 폴더를 이름순으로 접을 수 있게 묶는다. 각 폴더 안에서는 `Decimal` BGM 번호순(`1`, `2`, `2.5`, `10`)을 유지한다. 중첩 폴더를 탐색할 때 symlink·junction을 건너뛴다. 개별 설정은 각 파일이 실제로 속한 디렉터리의 `.scene-audio.json`에 파일명으로 저장한다. 폴더 전환 뒤 이전 폴더의 재생 중 음원을 편집하는 경우와 다른 폴더의 동명 파일을 구분한다.
- SFX 딱지가 붙은 음원은 각자의 `AudioTransport`로 BGM 위에 겹쳐 재생한다. BGM·딱지 없는 음원·영상은 주 채널에서 하나만 재생한다. SFX는 BGM의 재생·대기 요청을 취소하지 않으며, 전체 정지·폴더 전환·파일 교체·종료 때는 함께 정리한다. 재생 중에 딱지를 바꿔도 그 소리의 조작은 원래 채널로 간다.
- 대본순은 선택한 폴더의 `.scene-order.json`에 상대 경로로 저장하고 같은 파일을 여러 번 허용한다. 처음 바꾸기 전에는 파일을 만들지 않고 번호순을 따른다. 없는 파일의 자리는 남기고, 읽을 수 없는 파일은 백업한 뒤에만 덮어쓴다. 대본 큐의 대상 찾기는 중복 없는 `tracks`로 한다.
- Word 댓글은 `python-docx`로 읽기만 한다. 음원이 하나로 정해질 때만 자동 선택하고, 후보가 여럿이거나 없으면 사용자가 고르게 한다. 사용자가 만든 순서는 확인 없이 바꾸지 않는다.
- `CTkLabel`에 건 `<Configure>`는 안쪽 글자 영역의 크기도 전달한다. 줄바꿈 폭은 `event.width`가 아니라 위젯의 `winfo_width()`로 정한다.
- v0.8의 파일별 증폭은 음원 설정에서 0~1000%로 지정하며 기본 100%는 원본 음량이다. 원본을 보존하고 FFmpeg로 준비한 임시 PCM 재생 캐시에 적용한다. 일반 재생 볼륨과 페이드 시작·종료 볼륨은 0~100% 범위를 유지한다. 캐시는 경로·원본 변경 여부·증폭값을 구분하고, 준비 중인 재생 요청도 해당 증폭값과 일치해야 한다. 기존 설정에 증폭값이 없으면 기본값을 사용한다.
- 1곡 반복(`loop`)과 무음 건너뛰기(`skip_silence`)는 `Rendition`으로 구분한 임시 PCM에만 적용한다. MCI의 `repeat`은 처음으로 돌아갈 때 약 0.1초 쉬고 재생 중 `play … to`는 소리를 끊으므로, 반복은 한 파일에 여러 바퀴를 이어 담고(`loop_passes`) 바퀴 끝의 처리는 `AudioTransport._pass_tick`이 맡는다. 위치와 길이는 항상 한 바퀴 기준이다. `loop`는 볼륨 기본값 초기화와 별개로 유지하고, `skip_silence`가 없는 음원은 앱 설정을 따른다.
- 편집 구간(`Segment`)은 원본이나 효과 결과(`Source`)를 가리킨다. 효과는 새 `Source`를 만들고 원본 PCM을 바꾸지 않는다. 쓰지 않는 `Source`는 실행 취소 기록과 클립보드까지 확인한 뒤 닫는다. 길이가 같은 효과는 앞뒤 소리와 10ms 겹쳐 이음매를 만들지 않는다. `afftdn`은 25ms 늦고 `afir`는 울림만 돌려주므로 원음을 따로 섞는다.
- 트랙 합치기는 44.1kHz 스테레오로 읽어 합치고 원본을 바꾸지 않는다. 작업은 폴더를 바꿔도 유지하며 앱을 닫을 때 저장 여부를 묻는다.
- 편집 모드의 결과는 `backend.mp3_command`로 만든 준비 모드와 같은 MP3 VBR 2다. 파일을 바꿀 때는 `scene_library.replace_media`로 원본을 같은 폴더의 `.scene-originals`에 옮기고 설정 항목을 이어 준다. 이 폴더는 목록에서 제외하고 자동으로 지우지 않는다. 컷 편집은 저장 전까지 원본을 바꾸지 않으며, 열었던 원본이 바뀌었으면 교체를 거부한다.
- 음파 크기 맞추기는 같은 딱지끼리만 하고, 하나라도 실패·취소되면 전체를 되돌린다. 변환한 파일의 증폭은 소리에 반영했으므로 100%로 되돌린다. 교체 중에는 모드 전환과 종료를 막거나 끝날 때까지 기다린다.
- 딱지는 `sfx`·`se` 파일명, 효과음 폴더, `bgm` 파일명 순으로 자동 구분하고, 직접 지정한 값은 `.scene-audio.json`의 `category`에 둔다. BGM은 파랑, SFX는 주황을 모든 화면에서 같게 쓴다.
- 화면·오류 문구는 `i18n.tr()`에 한국어로 쓰고 `ui_translations.py`에 영어를 함께 추가한다. 빠진 번역은 `tests/test_i18n.py`가 찾는다. CI는 영어 Windows이므로 한국어 문구를 확인하는 테스트는 `set_language("ko")`를 먼저 호출한다.
- 대본의 TXT/DOCX/PDF 원본을 보존하고 표시와 큐를 `<원본 파일명>.scene.json`에 저장한다. 원본 변경 시 이전 좌표·범위를 적용하지 않는 검사와 재저장 전 백업을 유지한다. 큐는 사용자가 **GO**를 누를 때 실행하며 문서 열기·스크롤·큐 선택은 탐색으로 남긴다. 같은 번호나 이름이 여럿이면 파일명 또는 상대 경로로 대상을 특정할 수 있게 한다.
- 음향과 대본의 로컬·웹 선택 및 URL은 독립적이다. 웹 엔진은 `tkwebview==0.3.0`과 Edge WebView2 Runtime이다. Runtime이 없을 때의 안내와 외부 브라우저, 공개 Docs 텍스트 가져오기를 유지한다. WebView2 컨트롤러를 Tk 호스트보다 먼저 해제하고, 숨긴 패널은 URL을 보존한 채 웹 세션을 정리한다.
- Tk UI 변경은 메인 스레드에서 큐 또는 `after`로 처리한다. 작은 화면에서도 대본 본문과 오디오 큐 목록을 사용할 수 있도록 높이 배분을 검증한다. 작업 종료·취소 시 작업 스레드, 프로세스, 임시 재생 파일의 수명도 확인한다.
- 전역 설정은 `%APPDATA%\SCENE App\settings.json`, WebView2 프로필은 `%LOCALAPPDATA%\SCENE-App\WebView2`를 사용한다. 설정 경로나 사이드카 형식을 바꿀 때 기존 공연 자료와 설치본에서 이어지는 동작을 검증한다.

## 실행과 검증

Windows x64에서 Python 3.15.3과 저장소의 고정 의존성을 사용한다. `.venv`가 있으면 재사용한다. `fetch_runtime.py`는 내장 yt-dlp에 필요한 Deno를, `fetch_ffmpeg.py`는 TAS-FFMPEG를 `vendor/ffmpeg/`에, `fetch_fluidsynth.py`는 FluidSynth와 FluidR3 사운드폰트를 준비한다.

```powershell
# .venv가 없을 때만 생성
py -3.15.3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt -r requirements-lock.txt
.\.venv\Scripts\python.exe tools\fetch_runtime.py
.\.venv\Scripts\python.exe tools\fetch_ffmpeg.py
.\.venv\Scripts\python.exe tools\fetch_fluidsynth.py
.\.venv\Scripts\python.exe scene_app.py
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

- 기능 변경 시 관련 `tests/test_*.py`에 회귀 테스트를 추가하고 전체 테스트 결과를 확인한다. UI 테스트는 Tk 객체를 메인 스레드에서 정리한다.
- `.github/workflows/check.yml`은 Windows에서 푸시·PR 테스트를 실행하며 Python 3.15.3과 세 런타임 준비 도구를 사용한다. CI에서 드러난 레이아웃 문제는 작은 창과 큐 목록도 확인한다.
- 실제 프로젝터 연결·음향 동기, QSV/NVENC(AMF는 AMD 드라이버가 있으면 테스트가 실제로 인코딩), Google 로그인·편집은 공연 장비나 계정으로 확인할 항목이다. 모의 테스트와 동결 앱 검증 결과는 현장 확인과 구분해서 기록한다.

## 배포

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\build.ps1 -BuildInstaller -IncludeDependencySources
.\.venv\Scripts\python.exe tools\verify_releases.py
```

- `-BuildInstaller`에는 Inno Setup 7 이상이 필요하며 `-InnoCompiler`로 `ISCC.exe`를 지정할 수 있다. `installer/sceneapp.iss`의 기존 AppId `{09594B09-BD34-4B71-90C2-2E8A1349D7B2}`, 사용자별 기본 설치, `lzma2/ultra64`, solid 압축, 별도 LZMA 프로세스와 블록 스레드 4개를 유지한다.
- 업데이터는 `hyjys/SCENE-App`의 숫자 버전 정식 릴리스와 `sceneapp-{version}-windows-x64.exe`, `sceneapp-{version}-windows-x64-setup.exe`를 인식한다. 공식 자산 URL, 크기, 제공된 SHA-256 검사를 유지한다. 설치는 준비 모드에서 사용자가 명시적으로 시작한다.
- 버전을 올릴 때 `ui_theme.py`, `version_info.txt`, `installer/sceneapp.iss`, `tools/package_variants.py`, `tools/package_dependency_sources.py`, `tools/verify_releases.py`와 배포 문서를 함께 확인한다. `rg -n '1\.2'`로 버전이 고정된 아카이브 이름, 내부 경로, manifest 검증과 대응 소스 링크를 찾는다. Windows 버전 리소스의 숫자와 문자열 버전도 함께 확인한다.
- `.github/workflows/build.yml`은 수동으로 빌드·검증하고 Actions 아티팩트를 올린다. 릴리스에는 설치 EXE, `scene-app.zip`, `SCENE-App-v<버전>-source.zip`, `third-party-python-sources-v<버전>.zip`, `third-party-midi-sources-v<버전>.zip`과 FFmpeg 대응 소스 `tas-ffmpeg-9.0.2-corresponding-source.tar.xz`를 함께 제공한다. 개별 `.sha256`과 릴리스 검증 JSON을 확인한다.
- 프로젝트 코드는 v1.1부터 PyMuPDF/MuPDF에 맞춘 AGPL-3.0-or-later다. PyMuPDF/MuPDF의 AGPLv3, FFmpeg의 GPL-2.0-or-later, FluidSynth의 LGPL-2.1-or-later, FluidR3 사운드폰트 및 각 구성요소의 라이선스·대응 소스 안내를 유지한다.
