# SCENE App v1.0

공연 음원과 영상을 준비하고 무대를 운영하는 Windows 10/11 x64 앱입니다. v1.0은 음파를 보며 자르는 **편집 모드**, BGM끼리·SFX끼리 **음파 크기 맞추기**, 색으로 구분하는 **BGM·SFX 딱지**를 추가했습니다.

[최신 릴리스](https://github.com/hyjys/SCENE-App/releases/latest) · [변경 기록](CHANGELOG.md) · [사용법](docs/SCENE-사용법.txt) · [English](docs/README.en.md)

## 설치와 실행

릴리스의 `sceneapp-{version}-windows-x64-setup.exe`를 실행해 사용자 계정에 설치하거나, `scene-app.zip` 전체를 쓰기 가능한 폴더에 풀고 `sceneapp.exe`를 실행합니다. `ffmpeg.exe`와 `vendor/fluidsynth/`는 아래 위치에 둡니다. 배포본에는 Python, Deno, FluidSynth, 압축된 FluidR3 GM 사운드폰트와 문서·웹 라이브러리, 나눔고딕이 포함됩니다. 웹 패널에는 **Microsoft Edge WebView2 Runtime**이 필요합니다. 설치되어 있지 않으면 앱의 안내에 따라 [Microsoft 공식 다운로드 페이지](https://developer.microsoft.com/microsoft-edge/webview2/#download-section)에서 설치하세요.

```text
SCENE-App/
  sceneapp.exe
  ffmpeg.exe
  vendor/fluidsynth/            # FluidSynth, DLL, FluidR3_GM.sf3
  assets/fonts/
  licenses/
  docs/
  사용법.txt
  README.en.md
  LICENSE
  THIRD_PARTY_SOURCES.md
  manifest.json                 # 파일별 크기·SHA-256, 의존성 버전
  Downloads/                    # 저장할 때 생성
```

상단에서 **준비 모드 / 편집 모드 / 무대 모드**를 선택합니다. 무대 모드는 최대화 창으로 열립니다. 무대 모드를 벗어나면 음원과 프로젝터 영상이 정지합니다. 진행 중인 준비 작업이나 업데이트 다운로드는 먼저 완료하거나 취소하세요.

## 준비 모드

1. 음향 번호와 제목을 입력합니다.
2. 링크 다운로드 또는 파일 변환을 선택하고 주소나 파일을 지정합니다.
3. 기본은 MP3입니다. 영상이 필요하면 **영상으로 다운로드 / 변환**을 켭니다.
4. 실행 버튼을 누르고 실행 파일 옆 `Downloads`에서 결과를 확인합니다.

번호 `7.5`, 제목 `전환`은 `bgm7.5_전환.mp3` 또는 `bgm7.5_전환.mp4`로 저장합니다. 번호는 소수점 제외 최대 12자리이며 `007.50`처럼 입력한 표기를 유지합니다. 같은 이름이 있으면 `(2)` 등을 붙입니다. 외부 파일 변환도 원본을 보존합니다. **SFX**를 고르면 `sfx7.5_전환.mp3`처럼 저장합니다.

MP3는 오디오 전용 형식 중 최고 비트레이트를 선택해 **libmp3lame VBR 2**로 변환합니다. 영상 기본은 **H.264 libx264 / veryslow / CRF 20 + MP3 VBR 2**의 MP4입니다. 앱 설정에서 인코더·속도 프리셋을 바꿀 수 있으며 **Intel Quick Sync(h264_qsv) / NVIDIA NVENC(h264_nvenc)**도 제공합니다. GPU 인코딩에는 지원 장치와 드라이버가 필요합니다.

### MIDI 미리듣기와 변환

**파일을 MP3로 변환** 탭에서 `.mid` 또는 `.midi`를 고르고 **FluidR3 미리듣기**를 누릅니다. 번호와 제목을 입력하기 전에도 들을 수 있습니다. 준비 중에는 **미리듣기 취소**, 재생 중에는 **미리듣기 정지**를 누릅니다. 파일을 바꾸거나 다른 모드로 전환하거나 변환을 시작하면 미리듣기가 멈춥니다.

MIDI를 선택하면 영상 저장 옵션이 꺼집니다. **MP3로 변환 + 저장**을 누르면 내장 FluidSynth와 `FluidR3_GM.sf3`로 음원을 합성하고 FFmpeg로 MP3를 만듭니다. 미리듣기도 같은 FluidR3 음색을 사용하며 두 기능 모두 오프라인에서 동작합니다. 무대 모드에서는 저장한 MP3를 재생합니다.

지원 형식은 박자 기반(PPQN) 표준 MIDI 형식 0과 1입니다. [FluidSynth MIDI 형식 처리](https://github.com/FluidSynth/fluidsynth/blob/v2.6.2/src/midi/fluid_midi.c#L335-L354)

로그와 취소 버튼을 제공합니다. 네트워크 요청 중에는 취소 반영까지 잠시 걸릴 수 있습니다. 사이트 로그인·접근 제한에 따라 다운로드가 실패할 수 있으며 재생목록에서도 한 항목만 처리합니다. 파일 변환은 오프라인으로 가능합니다.

## BGM · SFX 딱지

음원 목록마다 **BGM은 파랑, SFX는 주황** 딱지로 표시합니다. 처음에는 파일명과 폴더로 자동 구분합니다. `sfx1_종.mp3`처럼 `sfx`·`se`로 시작하는 파일과 `SFX`·`효과음` 등의 폴더에 있는 파일은 SFX, 그 밖에 `bgm`으로 시작하는 파일은 BGM입니다. 판단할 수 없으면 딱지가 비어 있습니다.

딱지를 누르거나 음원을 우클릭해 **BGM 딱지 / SFX 딱지 / 자동**을 고릅니다. 무대 모드에서 폴더 이름을 우클릭하면 그 폴더 전체에 붙입니다. 직접 고른 딱지는 `.scene-audio.json`에 저장하며 파일 이름은 바꾸지 않습니다.

## 편집 모드

공연 음향 폴더를 선택하면 하위 폴더의 음원까지 표시합니다. 편집 모드는 음원 파일을 다루며 영상은 표시하지 않습니다.

### 컷 편집

왼쪽에서 음원을 고르면 음파가 나타납니다. 음파 위를 드래그하거나 시작·끝 시간을 입력해 구간을 선택합니다.

- **선택 구간 삭제 / 선택 구간만 남기기 / 무음으로 / 페이드 인 / 페이드 아웃**
- **Space** 재생·정지, **Delete** 삭제, **Ctrl+Z / Ctrl+Y** 실행 취소·다시 실행, **Ctrl+휠** 확대·축소
- **원본 교체 저장**은 편집한 MP3로 원본을 바꾸고, **다른 이름으로 저장**은 원본을 그대로 둡니다.

저장하기 전에는 파일을 바꾸지 않습니다. 이어 붙인 자리에는 잡음을 막는 아주 짧은 페이드를 넣습니다.

### 음파 크기 맞추기

폴더 안의 음원을 분석해 **BGM은 BGM끼리, SFX는 SFX끼리** 들리는 크기를 맞춥니다. 크기는 방송에서 쓰는 EBU R128 음량(LUFS)으로 잽니다. **자동** 목표는 각 묶음의 중앙값이며 직접 입력할 수도 있습니다. 변환 전에 **지금 음파 / 맞춘 뒤** 모습을 비교하고 **BGM끼리 맞추기** 또는 **SFX끼리 맞추기**를 누릅니다.

- 딱지가 없는 파일은 제외합니다. 이미 맞는 파일은 다시 변환하지 않습니다.
- 크게 키울 때 소리가 깨지지 않도록 피크를 제한합니다. 제한만으로 목표에 닿지 못하는 파일은 **한계까지만 키움**으로 표시합니다.
- 변환한 파일의 기존 **증폭** 설정은 100%로 되돌립니다. 볼륨·페이드 설정은 유지합니다.
- 한 파일이라도 실패하거나 취소하면 전체를 원래대로 되돌립니다. 끝난 뒤에는 **마지막 맞추기 되돌리기**를 쓸 수 있습니다.

### 저장 형식과 원본

편집과 맞추기 결과는 준비 모드와 같은 **libmp3lame VBR 2** MP3입니다. WAV 등을 바꾸면 확장자가 `.mp3`가 되며, 대본 큐에 적힌 이전 파일명은 새 MP3로 연결합니다. 바꾸기 전 원본은 같은 폴더의 `.scene-originals`에 보관합니다. 이 폴더는 자동으로 지우지 않으므로 필요 없어지면 직접 정리하세요.

## 무대 모드: 음향 제어반

왼쪽에서 음원·영상을 모아 둔 폴더를 선택하면 **하위 폴더까지** 불러옵니다. 선택한 폴더에 바로 있는 파일을 먼저 표시하고, 오프닝·커튼콜 등 하위 폴더는 목록 맨 아래에 **알파벳순·가나다순**으로 묶어 표시합니다. 폴더 이름 옆 **삼각형(▶/▼)**을 눌러 펼치거나 접으며, 중첩된 하위 폴더도 같은 방식으로 탐색합니다. 각 폴더 안에서는 `bgm1`, `bgm2`, `bgm2.5`, `bgm10` 순으로 번호를 숫자로 정렬하며 영상도 같은 번호 체계를 사용합니다. 목록은 스크롤할 수 있습니다.

각 행과 하단 현재 재생 영역에서 **재생 / 일시정지 / 정지 / 오토 페이드인 / 오토 페이드아웃**을 조작합니다. 하단에는 재생 위치·전체 시간, 탐색 바와 볼륨이 있습니다. 앱의 재생 볼륨을 조절하며 Windows 전체 볼륨을 바꾸지 않습니다.

기본 페이드인은 **3초, 0% → 100%**, 페이드아웃은 **3초, 100% → 0%**입니다. **앱 설정**에서 일반 재생 볼륨과 페이드 시간·시작·종료 볼륨의 전역 기본값을 정합니다. 음원을 우클릭하거나 **음원 설정**을 눌러 해당 파일만 다른 값을 지정합니다. **전역 기본값 사용**으로 개별 설정을 해제합니다. 파일별 **증폭**은 0~1000%이며 원본 파일은 바꾸지 않습니다.

개별 설정은 음원 폴더의 `.scene-audio.json`에 저장합니다. 설정을 보관하려면 폴더 쓰기 권한이 필요합니다. 공연 자료를 옮길 때 함께 옮기세요.

## 무대 모드: 대본과 오디오 하이라이팅

오른쪽에서 **TXT / DOCX / PDF**를 엽니다. TXT·DOCX는 `CTkTextbox`, DOCX 읽기는 `python-docx`를 사용합니다. DOCX의 문단·표 텍스트와 직접 지정된 굵기·기울임·글자색·하이라이트를 가져오며 Word 페이지 배치는 재현하지 않습니다. PDF는 **CTkPDFViewer 구조를 보완한 내장 뷰어 + PyMuPDF**로 한 쪽씩 표시하고 페이지 비율을 유지합니다.

- **A− / A+**: 텍스트 글자 크기 또는 PDF 확대율을 바꿉니다.
- **형광펜 / 글자색**: 텍스트를 선택하거나 PDF에서 사각형을 드래그해 표시합니다. PDF 색 변경은 선택 영역의 화면 표시 효과입니다.
- **♪ 오디오 큐 추가**: 선택한 대사 또는 PDF 영역에 BGM 번호·파일명과 동작을 연결합니다. PDF는 현재 쪽에도 큐를 추가할 수 있습니다.
- 지원 동작은 **재생, 일시정지, 정지, 페이드인, 페이드아웃, 볼륨(%), 재생 위치(초)**입니다. 대상을 비우면 현재 음원에 적용합니다.
- **위치**로 연결 지점을 확인하고 **GO**로 실행합니다. 문서를 열거나 스크롤하거나 큐를 선택하는 것만으로 소리가 나지는 않습니다.

표시와 큐는 `대본.docx.scene.json`처럼 원본 옆 파일에 자동 저장합니다. TXT·DOCX·PDF 원본은 수정하지 않습니다. 대본 폴더에 쓰기 권한이 필요하며 원본과 표시 파일을 함께 보관하세요. 원본이 바뀌면 잘못된 글자 위치에 적용하지 않도록 이전 표시를 자동 적용하지 않습니다. 이후 새 표시 저장 전에 이전 표시 파일을 백업합니다.

## 프로젝터

Windows에서 **Win+P → 확장**을 선택하고 보조 화면을 연결합니다. 무대 모드 **우하단**에서 암전 ON/OFF, 영상 열기, 일시정지·재개·정지를 조작합니다. 목록의 영상도 프로젝터로 출력하며 개별 볼륨·페이드 설정을 사용합니다. 영상 페이드는 화면 밝기와 음량에 적용합니다. 암전을 켜면 영상을 정지합니다.

주 모니터는 덮지 않고 비주 모니터 중 Windows 내부 장치명 `DISPLAY2`를 우선합니다. 내부 이름은 설정의 식별 번호와 다를 수 있습니다. 보조 화면이 없으면 확장 설정 안내를 표시합니다.

프로젝터·암전 제어는 무대 모드 우하단에 있습니다. 검은 화면으로 마우스를 옮기고 **Alt+F4를 눌렀다 놓으면** 블랙스크린만 해제합니다. 블랙스크린은 Esc·클릭으로 해제하지 않습니다. 연결이 끊기면 검은 창을 숨기고 재연결을 기다립니다. 영상 창은 Esc/Alt+F4로 닫을 수 있고 화면 연결이 끊기면 정지합니다. 앱 종료 시 출력도 정리합니다.

SCENE BlackScreen 1.0의 화면 덮기 동작을 통합했으며 Epson PJ·DDC/CI 제어는 포함하지 않습니다. 검정 화면은 프로젝터 전원을 끄거나 광원을 물리적으로 차단하지 않습니다. 실제 공연 장비에서 영상·음향 동기와 연결 변경을 리허설로 확인하세요. 이 개발 환경에서는 실제 보조 프로젝터 출력을 검증하지 않았습니다.

## 로컬 / 웹·Google을 섞어 사용하기

**앱 설정**에서 음향과 대본 소스를 각각 `local` 또는 `web`으로 지정하고 주소를 저장합니다. 각 패널에서도 로컬/웹 화면을 전환할 수 있어 한쪽만 웹으로 사용할 수 있습니다. 웹 주소를 입력하고 **열기**를 누르면 CustomTkinter 프레임 안의 **tkwebview 0.3.0 / Microsoft Edge WebView2**로 표시합니다.

웹 패널은 Chromium 기반 WebView2의 JavaScript·DOM 엔진을 사용합니다. `tkwebview`는 `tkwebview2`의 후속 프로젝트이며 별도 Python JavaScript 엔진 없이 Google 검색·Docs·Drive 같은 웹 페이지를 표시합니다. Google에서 내장 브라우저 로그인을 제한하면 **브라우저에서 열기**를 사용하세요. WebView2 Runtime이 없으면 설치 안내를 표시하며 로컬 기능은 계속 사용할 수 있습니다.

로그인 없이 읽을 수 있는 Google Docs 공유 링크는 **Google 대본 가져오기**로 텍스트를 내려받아 로컬 뷰어에서 표시·큐를 설정할 수 있습니다. Docs 서식을 가져오거나 Google 원본에 표시를 쓰지는 않습니다. 로그인 전용 문서는 브라우저에서 내려받아 여세요. Drive 음원을 로컬 제어반·대본 큐로 운영하려면 내려받아 음원 폴더에서 선택하세요. 웹 패널의 재생 버튼은 로컬 큐와 자동 연동하지 않습니다.

전역 설정은 `%APPDATA%\SCENE App\settings.json`, 가져온 Google 대본은 그 아래 `Google 대본`에 저장합니다.

## 자동 업데이트와 수동 릴리스

준비 모드 시작 시 최신 정식 릴리스를 확인하며 앱 설정에서 자동 확인을 끌 수 있습니다. 상단 **업데이트 확인 → 업데이트 다운로드 → 앱 종료 후 설치** 순서로 진행합니다. 무대 모드에서는 업데이트를 설치하지 않습니다. 다운로드를 취소할 수 있으며 실제 설치는 버튼을 눌렀을 때 시작합니다.

업데이터는 `hyjys/SCENE-App`의 최신 정식 GitHub Release에서 다음 이름을 인식합니다. 태그는 `v1.0`과 같은 숫자 버전을 사용합니다.

- `sceneapp-{version}-windows-x64.exe`
- `sceneapp-{version}-windows-x64-setup.exe` — 이 저장소의 Inno 출력

Inno 설치 파일을 직접 빌드하고 Releases에 올리는 방식을 유지할 수 있습니다. 새 버전의 설치 파일이 없으면 안내 후 나중에 다시 확인합니다. 공식 자산 주소·크기와 제공된 SHA-256을 검사합니다.

`installer/sceneapp.iss`는 제공된 v0.3 스크립트를 바탕으로 **AppId `{09594B09-BD34-4B71-90C2-2E8A1349D7B2}`**, **lzma2/ultra64 최대 압축**, solid compression, 별도 LZMA 프로세스·블록 스레드 설정을 유지합니다.

## 소스 실행 및 재빌드

Windows x64, Python 3.15.3, PyInstaller 6.22.3을 사용합니다. 버전은 `requirements-lock.txt`로 고정합니다.

```powershell
py -3.15.3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt -r requirements-lock.txt
.\.venv\Scripts\python.exe tools\fetch_runtime.py
.\.venv\Scripts\python.exe tools\fetch_ffmpeg.py
.\.venv\Scripts\python.exe tools\fetch_fluidsynth.py
.\.venv\Scripts\python.exe scene_app.py

# EXE·배포 ZIP·프로젝트 소스 ZIP
powershell -NoProfile -ExecutionPolicy Bypass -File .\build.ps1
# Inno Setup 7 이상으로 설치 EXE도 생성
powershell -NoProfile -ExecutionPolicy Bypass -File .\build.ps1 -BuildInstaller
# 의존성 원본 소스 ZIP도 생성
powershell -NoProfile -ExecutionPolicy Bypass -File .\build.ps1 -BuildInstaller -IncludeDependencySources
# 필요하면 -InnoCompiler 'C:\...\ISCC.exe' 지정

.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe tools\verify_releases.py
```

출력은 `sceneapp.exe`, `dist/scene-app.zip`, `dist/SCENE-App-v1.0-source.zip`과 SHA-256 파일입니다. `-BuildInstaller`는 `dist/sceneapp-1.0-windows-x64-setup.exe`와 SHA-256을 추가합니다. `-IncludeDependencySources`는 `third-party-python-sources-v1.0.zip`과 `third-party-midi-sources-v1.0.zip`을 만듭니다. 릴리스에는 바이너리와 해당 프로젝트·의존성 및 네이티브 구성요소의 대응 소스를 함께 제공하세요.

## 라이선스와 소스

Copyright (C) 2026 hyjys. 프로젝트 코드는 **GPL-3.0-or-later**입니다. PyMuPDF/MuPDF는 **AGPL-3.0** 조건으로 사용하며 결합 배포에는 해당 조건도 적용됩니다. 폰트·외부 구성요소는 각자의 라이선스를 유지합니다. 원문과 대응 소스·재빌드 안내는 [LICENSE](LICENSE), `licenses/`, [THIRD_PARTY_SOURCES.md](THIRD_PARTY_SOURCES.md)에 있습니다. 사용 권한이 있는 콘텐츠에 사용하세요.
