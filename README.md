# SKYTV HD RED Studio (Windows 11 64-bit)

**스카이디지털 SKYTV HD RED** (`PCI\VEN_14F1&DEV_8852&SUBSYS_052B19B8`, Conexant CX23885 PCIe) TV 수신카드를 위한 **Windows 11 64-bit 전용 디지털 TV 시청·녹화·편성표 통합 애플리케이션 및 드라이버 설치/관리 패키지**입니다.

제조사 폐업 이후에도 Windows 11 64-bit 최신 빌드(24H2/25H2+)에서 대한민국 지상파·케이블 디지털 TV 방송의 모든 표준 기능을 온전히 사용할 수 있도록 설계되었습니다.

---

## 주요 기능

1. **Windows 11 64-bit 호환 드라이버 보존 & 선택 설치 (`v6.0.103.2` WHQL)**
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
6. **무손실 녹화 · 스텔스 녹화 · 타임시프트 · 절전 자동 기상 예약녹화**
   - 원본 화질 손실 0% `.ts` 저장(선택 시 FFmpeg 무손실 `.mp4`/`.mkv` 리먹싱), 종료 시간 지정 녹화, 화면/소리 출력 없이 백그라운드에서 저장하는 **스텔스 녹화**, 실시간 일시정지/되감기 **타임시프트**, 정지영상 캡처(PNG/JPG), 취침 예약
   - 1회 / 매일 / 매주 요일별 예약 녹화 및 **Windows Hardware Wake Timer(`CreateWaitableTimerW` `fResume=TRUE`)** 지원으로 절전·최대절전 상태에서도 예약 40초 전 자동 기상하여 녹화 수행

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

---

## 개발 환경에서 직접 실행 및 빌드

```powershell
# 1. 가상환경 구성 및 의존성 설치
uv venv .venv
uv pip install --python .venv\Scripts\python.exe PySide6 python-mpv Pillow pyinstaller

# 2. libmpv 다운로드 및 네이티브 C++ x64 BDA 엔진 빌드
.venv\Scripts\python.exe scripts\fetch_libmpv.py
.venv\Scripts\python.exe scripts\build_native.py
.venv\Scripts\python.exe scripts\generate_icon.py

# 3. 실행
.venv\Scripts\python.exe run_skytv.py

# 4. PyInstaller 실행 파일 및 Inno Setup 6 인스톨러 빌드
.venv\Scripts\pyinstaller.exe --noconfirm skytv.spec
iscc installer\skytv.iss
```
