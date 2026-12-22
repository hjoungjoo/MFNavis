# 카메라·노출·광학·LiveCam

기준: 2026-10-10 작업 트리. 용어는 [Camera CONTEXT](../ax/camera/CONTEXT.md),
측광 계약은 [SQM CONTEXT](../ax/sqm/CONTEXT.md)를 따른다.

## 촬영과 노출 제어

MFNavis A0의 Pi 카메라는 2026-12-22부터 시작과 절전 복귀 때 `FrameDurationLimits`의 최소 프레임 간격을 100,000 µs로 설정한다. 전체 촬영 모드에서 센서 속도 상한은 10 fps다. 최대 간격은 Picamera2 정지 영상 설정의 기존 범위를 유지한다.

자동 노출(Auto)은 프레임별로 노출과 게인을 결정한다. 노출이 20 ms면 센서의 다음 프레임까지 최소 100 ms가 필요하다. 400 ms로 노출하면 읽기 시간까지 포함하여 최대 약 2.5 fps로 동작한다. 처리량과 프레임 누락에 따라 앱에서 읽는 속도는 더 낮을 수 있다. [솔빙 주기와 복구](solver_ko.md)는 별도로 제어한다.

카메라 backend는 RAW와 실제 노출·gain 메타데이터를 게시한다.
수동 제어, native 자동 노출, MFNavis 자동 제어의 소유권을 구분한다.
LCD의 `Settings → Camera → Exposure`, Quick, 웹 LiveCam에는 자동 노출이 `Auto` 하나로 표시된다.
기존 Star 방식의 저장값과 API 식별자 `auto_star`를 유지한다. 예전 `auto` 설정과 명령도 이 방식으로 처리한다.
설정을 읽는 것만으로 저장 파일을 변경하지 않는다. 카탈로그 매치 개수 기반 PID 제어는 촬영 경로에서 제거했다.
Pi 카메라는 프레임 단위 제어를 우선 사용하고, 이를 사용할 수 없으면 검출 별 수 기반 `ExposureStarCountController`로 조절한다.
Day Align의 주간 센서 자동 노출과 SQM의 임시 SNR 제어는 별도 기능이다.

Pi backend의 framewise 경로는 `camera_auto_star_framewise`, 컨트롤러 존재,
MFNavis AE 활성, 비-SNR·비-native AE 조건이 모두 맞을 때 활성화된다.
매 캡처 RAW의 공간 통계를 실제 `ExposureTime`/`AnalogueGain`과 함께 측정하고,
새 exposure/gain 요청과 센서 적용 지연을 추적한다. 이 기능을 지원하지 않는 backend는
기본 인터페이스의 framewise 활성값이 false이고 기존 선택 경로를 사용한다.
솔빙 결과의 지연과 센서 제어 적용 지연을 같은 프레임으로 오해하지 않는다.

기기 Camera → Gain 메뉴와 LiveCam에서 Profile을 선택하면 카메라가 요청을 적용한 뒤
저장된 수동 게인을 해제한다. Auto가 촬영 중 배율을 조절해도 선택한 모드는
Profile로 유지된다. 숫자 게인은 임시로 적용되며, `exp_save` 명령은 현재 노출과
게인 선택을 함께 저장한다. 이때 Profile 모드는 `profile`로, 수동 배율은 소수점까지 저장한다.

### LCD 색상 테마와 Soft IR Cut

`Settings → Display → Theme`는 `display_theme`에 Night(기본), Red, White, Gray를 저장한다.
Red는 메뉴·글자·십자선·성도에 Night와 같은 적색 팔레트를 사용하며 카메라 영상에만 컬러를 적용한다.
`soft_ir_cut`은 기본 false이며 Night에서는 컬러 변환과 보정 모두 건너뛴다.
두 옵션은 UI에서 즉시 반영하며 다른 화면 설정과 같이 마지막 변경 후 5초 뒤 저장한다.

컬러 센서일 때 UI는 표시할 프레임의 공유 RAW 참조를 사용한다. 원본 전체를 복사하거나 디베이어하지 않고,
센서 크롭·회전과 표시 영역을 반영해 LCD 픽셀당 Bayer 2×2 한 셀을 읽는다.
기존 미리보기의 밝기와 결합하고, 최종 표시 크기의 R/G/B에만 보정을 적용한 뒤 글자와 성도를 그린다.
Red·White·Gray에서 센서가 모노이거나 RAW가 만료되면 무채색으로 표시한다.

IMX678 컬러(`imx678_color`)는 Red·White·Gray에서 백지의 비포화 LCD 표본(R/G 약 0.628, B/G 약 0.601)을 기준으로
초기 계수(R ×1.59, B ×1.66)를 구했다. 실제 Focus 화면에서 중간 밝기 이상인 백지의 G가 R·B보다
약 5단계 높게 남아 최종 고정 화이트 밸런스를 R ×1.63, G ×1.00, B ×1.70으로 조정했다.
측정 조명에 맞춘 값이며 자동으로 변하지 않는다.
센서 바이어스를 뺀 LCD 크기의 Bayer 샘플에 먼저 적용한 후 밝기를 결합한다. Soft IR Cut을 꺼도 유지된다.
IR 보정 단계 후 RGB 최댓값이 236을 넘으면 초과분 `d`를 사용해 최댓값을 `236 + 18d/(18+d)`로 압축한다.
세 채널을 같은 비율로 줄여 표시 과정의 단일 채널 포화를 줄인다. 센서에서 이미 포화된 정보는 복원되지 않는다.

Soft IR Cut은 RGB 정보에 적외선 성분이 따로 존재하지 않으므로 적색·자홍색 과잉을 완화하는 근사 보정이다.
R이 G보다 큰 차이의 45%를 R에서 빼고, R과 B가 모두 G를 넘는 공통분의 30%를 B에서 뺀다.
실제 적색도 감쇠될 수 있다. 보정 결과는 RAW·솔버·자동 노출·초점 측정·LiveCam 경로에 전달하지 않는다.

### 초점 화면

Focus 화면의 token 기반 임시 노출 hold는 카메라 프로세스에서 처리한다.
명시적 노출·gain·AE·Stop 입력이 들어오면 hold를 해제한다.
지연된 이전 화면 명령이 새 사용자 설정을 다시 가져가지 않도록 token을 검사한다.

## 센서와 제품 기본 광학

MFNavis 보드(`MFNavis_A0`)는 IMX678 Color와 수동 렌즈 5.1017 mm를 기본으로 쓴다.
FRAM 최초 초기화에도 같은 기본값을 적용한다. 레거시 보드는 IMX462 Color와 8.2409 mm를 쓴다.
기존 사용자의 저장 설정이 우선하며, 카메라·렌즈·크롭이 일치할 때만 왜곡 보정을 적용한다.
mono/color 변형은 단순 센서 ID만으로 자동 판별하지 않고 사용자 설정과 프로파일에 반영한다.
색이 없는 영상에 임의의 Bayer 색 보정을 적용하지 않는다.
기본 계수를 다른 렌즈의 실측값으로 취급하지 않는다.

## FOV·렌즈 측정·왜곡

렌즈 선택과 수동 초점거리로 FOV를 계산하고 optics 계약을 솔빙과 화면에 전달한다.
`Lens → Auto (Measure)`와 `Distortion → Measure Sky`는 명시적으로 요청한 측정 경로다.
활성 계수와 기하가 바뀌면 해당 전처리/솔빙·추적 기준도 갱신한다.

왜곡 보정은 영상을 remap하는 대신 검출 centroid를 Tetra3에 넣기 전에 변환하는 경로다.
표시 overlay로 되돌릴 때 좌표 변환을 일관되게 적용한다.
수동 TV distortion 사양과 하늘 실측 계수를 구분하고, 부호·정의·센서 반경을 확인한다.
이전 타일 복구 설계의 구현 상태를 현행 centroid 보정의 전제로 삼지 않는다.

## 고정 관측과 마운트 추적 중 솔빙

수동 고정 관측과 마운트 추적 OFF 상태에서는 별이 시야를 지나간다. 마운트가 연결되면
최근 5초 이내의 INDI 상태에서 `tracking_enabled` 값을 확인한다. 추적 ON이면
고정 장비용 자전 보정을 끈다. 연결 상태나 추적 여부를 확인할 수 없는 경우에도
자전 보정을 강제하지 않는다. 모드가 바뀌면 이전 누적 영상과 보정 이력을 비운다.

전처리 영상에서 찾은 별을 최신 RAW의 작은 영역에서 다시 측정한다. 최소 7개이면서
매칭 별의 60% 이상이 일관되게 검출되고 자세 적합 검사를 통과하면 최신 좌표를 쓴다.
검출이 부족하면 고정 상태에서만 누적 노출 종료 시각의 평균과 마지막 노출 종료 시각의
차이로 적경을 보정한다. 프레임 식별과 IMU 기준은 마지막 노출에 유지한다.

`solver_scheduling_status.json`의 `field_mode`는 `fixed`, `tracking`, `unknown` 중 하나다.
누적 영상의 `epoch.method`는 최신 원본 재측정(`latest_raw`), 고정 시각 보정(`fixed_mean`),
추가 보정 없음(`unadjusted`)으로 구분한다. `epoch.mean_age_s`는 누적 시각 차이며
솔빙 처리 시간은 `processing_ms`에서 확인한다.

이미 중심을 맞춰 추적하던 중 솔빙 간격이 12초를 넘으면 큰 편차도 새 노출에서
방향을 재확인한 후 보정한다. 모터 이동과 노출 중 큰 움직임은 즉시 누적을 초기화한다.

### 빠른 좌표 갱신과 MFDS 병행

왜곡 보정이 설정된 IMX678 컬러 카메라에서 솔버 전처리를 켜고
`solver_preprocess_mode=auto`로 두면 다음 순서로 동작한다.

1. MFDS 누적 영상에서 검출한 별을 Tetra3로 식별한다. 최신 RAW에서 별 9개 이상을
   다시 측정하고 잔차 RMS가 150각초 이하이며 좌표 연속성 검사도 통과하면 기준으로 삼는다.
2. 새 RAW마다 기준별 위치 주변 23×23 픽셀을 측정해 방향을 다시 구한다.
   기준별의 60% 이상과 최소 9개를 확보해야 한다. 시야 중심과 정렬점 모두
   예측 좌표와의 차이가 60각초 이내여야 한다. 예측만으로 좌표를 발행하지 않는다.
3. 동시에 MFDS가 처리할 수 있는 최신 프레임을 받아 계속 누적하고 별을 검출한다.
   대기 프레임은 최대 한 장이다. 12초 이내의 새 식별 결과를 해당 시각의 방향과 대조하고
   현재 RAW에서 다시 검증한 뒤 기준별을 바꾼다. 예전 좌표를 현재 시각에 재사용하지 않는다.
4. 빠른 측정이 실패하면 해당 프레임에서 전체 검출과 누적 솔빙으로 복귀한다.
   백그라운드 검증이 연속 두 번 실패하거나 기준이 30초를 넘겨도 전체 솔빙으로 복귀한다.
   진행 중인 누적 작업은 최대 5초까지 기다려 이력을 이어받는다. 시간 초과, 이동,
   관측 조건 변경 시에는 새 누적을 시작한다.

빠른 측정은 `solve_path=preprocessed_roi`, `epoch.method=roi`로 기록된다.
`roi.verified_count`는 실행 중 백그라운드 재검증을 통과해 교체한 기준의 횟수다.
전체 솔빙만 쓰려면 전처리를 켠 채 `solver_preprocess_mode=sync`로 설정한다.
초점 조절, 정렬, 렌즈 측정, 왜곡 보정 작업 중에는 빠른 측정을 사용하지 않는다.

## LiveCam과 RAW 스택

`RawLiveStackProcessor`는 선택한 입력/출력, mean/max 등 정규화된 설정과
프레임 한도를 관리한다. 같은 frame ID를 반복 누적하지 않고, 입력 크기와 source 변경을
처리하며 accepted/rejected 수와 원인을 상태로 제공한다.
웹 표시 이미지의 누적과 광학 solver의 성공 관측은 별개의 상태다.
스택 출력이 선명하다는 이유로 최신 plate solve가 있다고 판정하지 않는다.
별 대응/기준 재고정/누적 drift 개선을 제안한 안정화 조사는 구현 전체 완료를 뜻하지 않는다.

SQM은 RAW 측광, 센서 프로파일과 mono/color 판정을 사용한다.
도시광·구름·포화가 있는 특정 실측의 노출/gain 최적값을 모든 하늘의 기본값으로 복사하지 않는다.

## 소스와 회귀

- [카메라 인터페이스](../../python/MFNavis/camera_interface.py), [Pi 촬영](../../python/MFNavis/camera_pi.py), [프레임 AE](../../python/MFNavis/auto_exposure_framewise.py).
- [광학](../../python/MFNavis/optics.py), [렌즈 측정](../../python/MFNavis/lens_measurement.py), [RAW 스택](../../python/MFNavis/raw_live_stack.py).
- [프레임 AE 검사](../../python/tests/test_auto_exposure_framewise.py), [렌즈 검사](../../python/tests/test_lens_measurement.py), [광학 검사](../../python/tests/test_optics.py), [스택 검사](../../python/tests/test_raw_live_stack.py).

방법 조사·튜닝·측정값·미구현 제안은 [카메라 이력](../history/development/camera.md),
실측 결과는 [보고서](../mf_report/README.md)를 참조한다. 카메라 장착과 IMX678 준비는 [설치](setup_ko.md)에 통합했다.
