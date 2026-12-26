# SKYTV HD RED Studio (Windows 11 64-bit)

**스카이디지털 SKYTV HD RED** (`PCI\VEN_14F1&DEV_8852&SUBSYS_052B19B8`, Conexant CX23885 PCIe) TV 수신카드를 위한 **Windows 11 64-bit 전용 디지털 TV 시청·녹화·편성표 통합 애플리케이션 및 드라이버 설치/관리 패키지**입니다.

제조사 폐업 이후에도 Windows 11 64-bit 최신 빌드(24H2/25H2+)에서 대한민국 지상파·케이블 디지털 TV 방송의 모든 표준 기능을 온전히 사용할 수 있도록 설계되었습니다.

---

## 주요 기능

1. **Windows 11 64-bit 호환 드라이버 보존 & 선택 설치 (`v6.0.103.2`, 제조사 서명)**
   - 드라이버 카탈로그의 서명자는 Microsoft WHQL 게시자가 아니라 **SKYDigital Inc.(2010년 교차 서명)**입니다. 설치할 때 Windows 보안 창에서 게시자를 확인하고 [설치]를 눌러야 하며, 메모리 무결성(HVCI) 등 Windows의 드라이버 정책에 따라 로드가 차단될 수 있습니다.
   - Windows 11에서 폐기된 구형 32비트 InstallShield / `DIFxAPI` 설치기 대신 `pnputil` 기반 네이티브 설치·복구·백업 및 **코어 격리(메모리 무결성, HVCI) 호환성 자동 진단** 제공
   - **스마트 선택 설치 인스톨러(`Setup.exe`)**: PC에 이미 `skytvhdred.sys` 드라이버가 설치되어 있으면 이를 자동 감지하여 **드라이버 설치 체크를 기본 해제(애플리케이션만 단독 설치)**하고, 미설치 PC에서만 드라이버 설치를 기본 활성화
2. **네이티브 C++ x64 BDA 튜너 & 무손실 MPEG-2 TS 엔진 (`skytv_bda.exe`)**
   - DirectShow BDA 필터 그래프 상주 구조로 약 **0.3~0.5초 고속 채널 전환** 및 188바이트 정렬 무손실 스트림 추출
   - 유선/공청 케이블(`Cable 1~135`) 및 공중파 안테나(`Air 2~69`), `8VSB` / `QAM256` / `QAM64` 변조 지원, 한 물리채널 내 다중 가상채널(**MMS: EBS1 `10-1` + EBS2 `10-2` 동시 분리**) 완벽 지원
   - 기존 **PotPlayer BDA 채널 목록 자동 가져오기** 지원
3. **대한민국 다중음성채널 완벽 지원 (주음성 / 부음성·외국어·화면해설 + 듀얼모노)**
   - PMT/TVCT 음성 스트림뿐 아니라 국내 방송사가 비참조 PID(`주음성 PID + 1`, 예: `0x14`+`0x15`, `0x24`+`0x25`)로 송출하는 부음성/외국어/화면해설 AC-3 트랙까지 실시간 자동 탐지 및 즉시 전환
   - `1+1 듀얼모노` 방송용 **스테레오 / 좌(주음성) / 우(부음성)** 채널 분리 출력 지원
4. **대한민국 디지털 TV 폐쇄자막 (KS X 5005-1 / CEA-708 `GA94` 한글 자막 + EIA-608)**
   - MPEG-2 GOP 디스플레이 순서 재정렬 및 KS X 5005-1 `P16(0x18)` 2바이트 한글 디코더 내장
   - 하드웨어 가속(D3D11VA + 1080i 디인터레이스) 화면 위 반투명 OSD 자막 오버레이, 자막 서비스(1~6) 선택, 글자 크기·투명도·X/Y 위치 오프셋 조절
   - 녹화 시 실시간 수신 자막을 **`.srt` 및 `.smi` 자막 파일로 자동 동시 저장**
5. **실시간 ATSC PSIP EPG 방송 편성표 (`MGT` / `TVCT` / `CVCT` / `STT` / `EIT` / `ETT`)**
   - 방송 스트림 내 실시간 편성표 및 상세 줄거리(ETT) 수신, `[자막]`·`[다중음성]`·`[화면해설]`·`[재방]` 배지 표시
   - 편성표에서 원하는 프로그램을 선택해 **원클릭 예약 녹화 등록**
   - 편성표는 채널을 바꾸면(목록·방향키·버튼·예약 어느 쪽이든) 항상 **시청 중인 채널**의 것으로 바뀌고, 지난 프로그램은 빼고 현재 방송을 강조해 스스로 갱신. 채널 목록에서 다른 채널을 한 번 클릭하면 그 채널의 편성표를 미리 볼 수 있으며(제목에 표시), 다음 채널 전환 때 시청 채널로 돌아옴
6. **무손실 녹화 · 스텔스 녹화 · 타임시프트 · 절전 자동 기상 예약녹화**
   - 원본 화질 손실 0% `.ts` 저장(선택 시 FFmpeg 무손실 `.mp4`/`.mkv` 리먹싱), 종료 시간 지정 녹화, 화면/소리 출력 없이 백그라운드에서 저장하는 **스텔스 녹화**, 실시간 일시정지/되감기 **타임시프트**, 정지영상 캡처(PNG/JPG), 취침 예약
   - 1회 / 매일 / 매주 요일별 예약 녹화 및 **Windows Hardware Wake Timer(`CreateWaitableTimerW` `fResume=TRUE`)** 지원으로 절전·최대절전 상태에서도 예약 40초 전 자동 기상하여 녹화 수행
   - **창을 닫으면 시청 종료**: 남은 예약 녹화가 있어 트레이에 남는 경우에도 화면·소리와 TV 수신(튜너)을 멈추고 대기하며, 예약 시각에 튜너를 다시 켜 화면·소리 없이 녹화
   - **녹화 중에 창을 닫으면 스텔스 녹화로 계속**: 녹화는 같은 파일에 이어지고, 트레이에서 창을 다시 열면 일반 시청 화면으로 복귀. 녹화를 끝내며 종료하려면 트레이 메뉴의 **완전 종료**

---

## 단축키 안내

| 단축키 | 동작 |
| --- | --- |
| `↑` / `↓` | 빠른 OSD 채널 탐색 및 전환 |
| `←` / `→` 또는 마우스 휠 | 볼륨 조절 (최대 200% 소프트웨어 증폭) |
| `M` | 음소거 / 해제 |
| `A` | 다중음성 트랙(주음성 ↔ 부음성) 또는 듀얼모노 전환 |
| `C` | 한글 폐쇄자막 켜기 / 끄기 |
| `D` | 1080i 잔상제거(디인터레이스) 켜기 / 끄기 |
| `R` | 즉시 무손실 녹화 시작 / 중지 |
| `T` | 타임시프트 켜기 / 실시간 복귀 |
| `S` | 현재 화면 정지영상 캡처 |
| `F` / 화면 더블클릭 / `ESC` | 전체화면 전환 / 복귀 |
| `Tab` | 우측 채널·EPG·예약 패널 접기 / 펼치기 |

영상과 우측 패널 사이의 구분선을 마우스로 끌어 패널 폭을 조절할 수 있습니다(영상은 비율을 유지한 채 줄어들고, 하단 조작 버튼은 폭에 맞춰 여러 줄로 배치되며, 조절한 폭은 다음 실행에도 유지).

---

## 개발 환경에서 직접 실행 및 빌드

```powershell
# 1. 가상환경 구성 및 의존성 설치 (CI와 같은 버전)
uv venv .venv
uv pip install --python .venv\Scripts\python.exe -r requirements-build.txt

# 2. libmpv 다운로드 (GitHub이 공개한 SHA-256으로 검증, 출처는 vendor\mpv\libmpv-source.json에 기록)
.venv\Scripts\python.exe scripts\fetch_libmpv.py

# 3. 실행
.venv\Scripts\python.exe run_skytv.py

# 4. 테스트 (TV 카드 불필요: 합성 방송 스트림과 가상 튜너 엔진 사용)
.venv\Scripts\python.exe -m pytest

# 5. PyInstaller 실행 파일 및 Inno Setup 6 인스톨러 빌드
.venv\Scripts\pyinstaller.exe --noconfirm skytv.spec
iscc installer\skytv.iss
```

- 네이티브 BDA 엔진(`src\skytv\bin\skytv_bda.exe`)은 저장소에 포함되어 있습니다. 소스(`native\skytv_bda.cpp`)를 고쳤을 때만 `scripts\build_native.py`로 다시 빌드합니다(MSVC + Windows SDK 필요).
- 아이콘을 다시 만들 때만 `Pillow`가 필요합니다(`scripts\generate_icon.py`).
- 실제 카드가 장착된 PC에서의 수신 검증은 `set SKYTV_LIVE_TEST=1` 후 `pytest tests\test_live_hardware.py -s`로 실행합니다.
- 설치된 프로그램 점검: `SkyTvHdRedStudio.exe --selftest 결과.json [--media 샘플.ts]` (사용자 데이터는 건드리지 않습니다).

## 버전과 릴리즈

- 버전은 `src\skytv\__init__.py`의 `__version__` 한 곳에서 관리합니다(설치 프로그램에는 빌드 때 전달).
- 모든 push/PR에서 `.github\workflows\ci.yml`이 Windows에서 테스트, 빌드, 설치 파일 생성, 실제 설치·제거 검사(모든 사용자용 + 현재 사용자용)를 수행합니다.
- 릴리즈는 `main`에서 **Actions → Release → Run workflow → publish 체크**로 만듭니다. 태그 `v<버전>`과 릴리즈가 생성되고, 본문은 `docs\release-notes\v<버전>.md`에 SHA-256 체크섬을 덧붙여 사용합니다.

## 저장 위치

| 내용 | 위치 |
| --- | --- |
| 설정·채널·예약 (`settings.json`, `channels.json`, `schedules.json`), 오류 기록 `error.log` | `%LOCALAPPDATA%\SkyTvHdRedStudio` |
| 녹화 파일 | `동영상\SKYTV HD RED` (환경설정에서 변경) |
| 타임시프트 임시 파일 | `%LOCALAPPDATA%\SkyTvHdRedStudio\Timeshift` (실시간 복귀·종료 시 삭제) |
