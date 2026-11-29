# weatherchart-globe-collector

웨더차트 3D 지구본에 쓸 **최신 NOAA GFS 회차**를 하루 두 번 받아 묶어서 Cloudflare R2에 올리는 수집기입니다.

*(English: collects the latest NOAA GFS cycle twice a day, repacks it, and publishes it to Cloudflare R2 for the Weatherchart globe.)*

## 하는 일

```
NOAA 공개 버킷(GRIB2)
  → GitHub Actions (04:37 · 16:37 UTC)
  ┌ build 잡  (비밀 없음 · 해시로 고정한 PyPI 패키지만 설치)
  │   tool/collect_latest.py   회차 선택 → 중복 확인 → 묶기
  │   └ artifact `globe-pack`  (조각 43개 + manifest.json)
  └ upload 잡 (R2 키는 여기에만 · PyPI 패키지 설치 없음)
      tool/publish_pack.py     묶음 검사 → 조각 업로드 → 공개 주소로 조각 확인 → manifest 업로드 → 공개 주소로 manifest 확인
  → R2: <R2_PREFIX>/runs/<회차>/조각  (먼저)
        <R2_PREFIX>/manifest.json     (마지막)
  → 앱이 manifest 주소를 읽어 최신 회차를 재생
```

한 번 실행할 때 이 순서로 움직입니다.

1. **회차 선택**(build) — 지금 시각을 6시간 단위(00·06·12·18 UTC)로 내린 최근 4개 회차 중, `1p00`과 `0p25`의 `f024.idx`가 모두 올라온 가장 새 회차를 고릅니다.
2. **중복 확인**(build) — 공개 manifest의 `runUtc`가 고른 회차와 같으면 묶지도 않고 끝냅니다(중복 실행은 무해, upload 잡은 건너뜀). 공개 주소가 404면 처음이므로 계속합니다. 404 이외의 오류(403·5xx 등)는 멈춥니다.
3. **묶기**(build) — 수집기 세 개(`build_weather_globe_sample`·`build_globe_temperature_pressure`·`build_globe_east_asia_clouds`)를 `--run YYYYMMDDHH`로 돌리고 `split_globe_pack`으로 43개 조각과 `manifest.json`을 만들어 artifact로 넘깁니다.
4. **묶음 검사**(upload) — 올리기 전에 manifest의 모든 조각을 실제 파일과 크기·sha256으로 대조하고 이름·항목·크기 한도를 확인합니다. 하나라도 어긋나면 R2에 아무것도 올리지 않습니다. 지금보다 미래인 회차는 받지 않습니다. 이미 올린 회차(공개 manifest의 `runUtc`가 같음)이거나 공개 manifest가 이미 더 새 회차면 올리지 않고 끝냅니다(upload 잡만 다시 돌려도 오래된 묶음이 새 회차를 덮어쓰지 않게).
5. **조각 올리기**(upload) — `aws s3 cp --endpoint-url`로 조각을 올립니다. 조각마다 3번까지 다시 시도하고, 하나라도 끝내 실패하면 manifest를 올리지 않고 실패로 끝냅니다. 그러면 앱이 보던 기존 manifest가 그대로 남습니다.
6. **공개 주소로 조각 확인**(upload) — 올린 조각 1개를 공개 주소에서 받아 sha256과 `Content-Encoding`이 없는지를 대조합니다. 이 확인이 manifest를 올리기 전의 관문이라, 일시 오류(연결 실패·5xx·429)로 새 회차를 놓치지 않게 조각 올리기처럼 3번까지 다시 시도합니다(2초·4초 간격). 끝내 어긋나면(공개 주소 설정이 틀렸거나 조각이 다르게 보임) 실패로 끝나고 manifest는 올리지 않습니다(앱이 보던 기존 manifest가 그대로 남습니다).
7. **manifest 올리기와 확인**(upload) — `manifest.json`을 마지막에 올리고(3번까지 다시 시도) 공개 주소의 manifest가 올린 `runUtc`로 바뀌었는지 대조합니다.

## 출처와 이용 조건

- 자료: NOAA/NCEP **Global Forecast System(GFS)**. NOAA Open Data Dissemination(NODD)이 AWS 공개 버킷 `noaa-gfs-bdp-pds`로 배포하는 것을 받습니다.
- 이용: NODD로 배포하는 NOAA 자료는 누구나 제한 없이 쓸 수 있습니다(AWS Open Data 등록부의 라이선스 문구: <https://registry.opendata.aws/noaa-gfs-bdp-pds/>).
- NOAA는 **가공하지 않은 자료를 쓰거나 배포할 때 출처 표기를 요청**합니다. 그러나 **NOAA의 보증·후원이나 NOAA와의 제휴를 말하거나 암시하는 것은 허용하지 않고**, 가공한 자료를 NOAA 원본이라고 말하는 것도 허용하지 않습니다.
- 이 저장소가 올리는 파일은 **NOAA 원본이 아니라 가공본**입니다. 일부 변수(운량·10 m 바람·3시간 강수·2 m 기온·해면기압·동아시아 저/중/고층 운량)만 골라 정수로 반올림하고 격자를 재배열한 뒤 gzip으로 묶었습니다.
- 이 자료를 보여 주는 화면에는 이런 뜻의 문구를 둡니다: "NOAA GFS 자료를 가공한 것입니다. NOAA와 제휴하거나 NOAA의 보증을 받은 것이 아닙니다."

## 일정

| 실행 | UTC | 한국 시간 |
|---|---|---|
| 첫째 | 04:37 | 13:37 |
| 둘째 | 16:37 | 다음 날 01:37 |

GitHub 예약 실행은 부하가 크면 늦어지거나 건너뛸 수 있습니다(공식 문서). 정시를 피해 37분에 잡았고, 한 번 빠지면 12시간 뒤 다음 실행이 따라잡습니다. 예약 실행은 기본 브랜치에서만 돌고, `workflow_dispatch`로 수동 실행도 됩니다.

## 설정

설정은 모두 **환경 변수**로만 받습니다. 코드와 이 저장소에는 값이 없습니다.

| 이름 | 종류 | 필수 | 기본값 | 쓰는 잡 | 설명 |
|---|---|---|---|---|---|
| `R2_ACCESS_KEY_ID` | Secret | 예 | — | upload | R2 S3 토큰의 Access Key ID. 권한은 "Object Read & Write, 이 버킷만" |
| `R2_SECRET_ACCESS_KEY` | Secret | 예 | — | upload | 같은 토큰의 Secret Access Key |
| `R2_ENDPOINT` | Secret | 예 | — | upload | S3 API 주소(`https://<계정>.r2.cloudflarestorage.com`). 계정 식별자가 들어 있어 비밀로 둡니다 |
| `GLOBE_PUBLIC_BASE_URL` | Variable | 예 | — | build·upload | 공개 주소의 머리(끝의 `/`는 있어도 없어도 됩니다). manifest는 `<이 값>/<R2_PREFIX>/manifest.json`에 있어야 하고, 앱이 받는 manifest 전체 주소와 같은 곳을 가리켜야 합니다 |
| `R2_BUCKET` | Variable | 아니오 | `weatherchart-globe` | upload | 버킷 이름 |
| `R2_PREFIX` | Variable | 아니오 | `globe/v1` | build·upload | 객체 키 머리 |

공개 주소(r2.dev, Worker, 사용자 도메인 중 무엇이든)는 코드에 박지 않고 `GLOBE_PUBLIC_BASE_URL` 하나로만 받습니다. 이름이 빠졌거나 `https://`로 시작하지 않으면 값은 출력하지 않고 빠진 이름만 알리고 멈춥니다. build 잡은 비밀 없이 공개 변수 둘(`GLOBE_PUBLIC_BASE_URL`·`R2_PREFIX`)만 받습니다.

설정하는 곳은 저장소 **Settings → Secrets and variables → Actions**입니다(Secrets 탭에 비밀 3개, Variables 탭에 변수). 명령으로 하려면 다음과 같이 하고, 값은 물어볼 때 붙여 넣습니다(터미널 기록·파일·채팅에 남기지 않습니다).

```sh
gh secret set R2_ACCESS_KEY_ID --repo <소유자>/<저장소>
gh secret set R2_SECRET_ACCESS_KEY --repo <소유자>/<저장소>
gh secret set R2_ENDPOINT --repo <소유자>/<저장소>
gh variable set GLOBE_PUBLIC_BASE_URL --repo <소유자>/<저장소>
```

비밀은 워크플로의 **upload 잡 중 업로드 단계에만** 전달하고, 워크플로에는 `pull_request` 계열 트리거가 없어 포크나 외부 변경에는 비밀이 가지 않습니다. 실행 로그는 공개 저장소라 누구나 볼 수 있으므로, 실패 메시지에서 엔드포인트 주소·키를 가립니다. 비밀을 출력하는 단계를 추가하지 마세요. 비밀이 다른 단계·잡으로 새지 않는지는 시험(`test_workflow.py`)이 지킵니다.

## R2에 올라가는 것

```
<R2_PREFIX>/manifest.json                          Cache-Control: public, max-age=60
                                                   Content-Type: application/json
<R2_PREFIX>/runs/<runUtc>/<조각>.bin.gz            Cache-Control: public, max-age=604800, immutable
                                                   Content-Type: application/gzip
```

- `<runUtc>`는 manifest에 적힌 값을 **원문 그대로** 씁니다. 예: `globe/v1/runs/2026-11-29T00:00:00Z/weather-000.bin.gz`. `YYYYMMDDHH` 형식은 앱이 받지 않습니다.
- 조각은 세 레이어입니다: `weather` 9개, `temperature_pressure` 9개, `east_asia_clouds` 25개(총 43개). 회차 하나의 크기는 첫 실행에서 확인합니다(예상 약 5.7 MB).
- 조각에는 `Content-Encoding`을 붙이지 않습니다. 붙으면 받는 쪽에서 압축이 풀려 manifest의 sha256 검사가 깨집니다.
- 이 저장소는 오래된 회차를 지우지 않습니다. 버킷의 수명 규칙(예: `runs/` 접두사 14일)으로 지웁니다. 수집이 그 기간보다 오래 멈추면 manifest가 지워진 조각을 가리키게 됩니다.

## 비밀과 외부 코드를 떼어 놓은 구조

**위험이었던 것**: 수집에는 `numpy`·`Pillow`·`eccodes`와 그 하위 의존 패키지(PyPI 코드)가 필요합니다. 이 코드가 R2 키와 한 프로세스·한 환경에 있으면, 패키지 하나가 오염될 때 키를 읽어 앱이 믿는 공개 버킷에 임의 자료를 쓸 수 있습니다. 앱은 manifest 안의 sha256만 확인하므로 목록과 조각을 함께 바꾸면 통과합니다.

**해결한 방법**: 일을 두 잡으로 나눠 키가 외부 코드와 만나지 않게 했습니다.

| | build 잡 | upload 잡 |
|---|---|---|
| 비밀 | 없음 | R2 키 3개(업로드 단계에만) |
| 외부 코드 | PyPI wheel 9개. 해시로 고정(`--require-hashes`)해 목록에 없거나 해시가 다르면 설치를 거부 | 설치하지 않음. 러너에 있는 `aws` CLI와 표준 라이브러리만(`python3 -I`) |
| 하는 일 | 시험, 회차 선택, 묶기, 묶음을 artifact로 넘김 | 묶음 검사, 조각 업로드, 공개 주소로 조각 확인, manifest 업로드·확인 |

- 올리는 코드(`tool/publish_pack.py`)는 artifact가 아니라 upload 잡이 저장소에서 새로 받습니다. build 잡이 바꿔 치울 수 없습니다.
- upload 잡은 넘어온 묶음도 믿지 않습니다. 올리기 전에 manifest의 모든 조각을 **실제 파일과** 크기·sha256으로 대조하고, 조각 이름을 `<레이어>-<시각 3자리>.bin.gz` 꼴로 제한하며(이름이 R2 키가 되기 때문), 목록에 없는 파일·항목과 비정상적인 크기를 거부합니다. `manifest.json`도 `split_globe_pack`이 쓰는 글 그대로여야 하고(중복 키처럼 파서마다 달리 읽히는 글을 거릅니다), 회차는 ASCII 표기·달력에 있는 날짜·지금보다 미래가 아니어야 합니다. 하나라도 어긋나면 R2에 아무것도 올리지 않습니다.
- 외부 액션(`actions/*`)은 태그가 아니라 커밋 SHA로 고정했습니다. upload 잡은 `checkout`과 `download-artifact` 둘만 씁니다.
- 아래는 시험이 지킵니다: `publish_pack.py`가 표준 라이브러리만 불러오는지(`test_publish_pack.py`), 비밀이 upload 잡의 업로드 단계에만 가는지·upload 잡이 패키지를 설치하지 않는지·build 잡이 해시 검사로만 설치하는지·액션이 SHA로 고정됐는지(`test_workflow.py`), 잠금 파일이 모든 패키지를 해시와 함께 고정했는지(`test_requirements_lock.py`).

**남는 위험**: build 잡이 오염되면 R2 키는 읽지 못하지만 *잘못된 날씨 자료*를 묶어 올리게 할 수는 있습니다. upload 잡의 검사는 형식과 목록·파일의 일관성을 볼 뿐 값이 맞는지는 모릅니다. 그래서 의존 패키지는 해시로 고정하고, 갱신은 사람이 차이를 보고 합니다(아래). 키는 "이 버킷만 Object Read & Write" 토큰으로 만드세요.

## 의존성 고정과 갱신

| 파일 | 역할 |
|---|---|
| `tool/requirements-globe.in` | 사람이 고치는 **최상위 고정**(`numpy`·`Pillow`·`eccodes`). 앱 저장소의 원래 `requirements-globe.txt`와 같은 내용 |
| `tool/requirements-globe.txt` | **잠금 파일.** 하위 의존성까지 9개 패키지를 `이름==버전`과 해시로 고정. build 잡이 설치하는 파일 |

잠금 파일의 해시는 **GitHub Actions `ubuntu-latest`(Linux x86_64)에서 CPython 3.13이 받는 wheel**의 sha256입니다. 각 해시 바로 위 주석이 그 wheel 파일 이름입니다(`manylinux…x86_64` 또는 `py3-none-any`). 다른 운영체제·CPU·파이썬 버전에서는 설치가 거부됩니다(`--require-hashes`가 맞는 파일을 찾지 못합니다). 윈도우에서 설치해 보면 `eccodeslib`(리눅스 전용)에서 멈추는 것으로 확인했습니다. 그래서 로컬 개발은 아래 "로컬 실행과 시험"처럼 `.in`으로 설치합니다.

**갱신하는 법**

1. `tool/requirements-globe.in`의 버전을 고칩니다.
2. 잠금 파일을 다시 만듭니다(`uv`와 `pip`, 인터넷이 필요합니다).

   ```sh
   python tool/lock_requirements.py
   ```

3. `git diff tool/requirements-globe.txt`로 바뀐 패키지와 wheel 이름을 눈으로 확인하고, 새 버전의 변경 내용을 봅니다. 하위 의존성도 새 버전으로 바뀔 수 있습니다.
4. (선택) pip이 같은 대상에서 해시 검사 모드로 받는지 확인합니다. 아래가 "Successfully downloaded"로 끝나야 합니다(받은 파일은 열지 말고 폴더째 버립니다).

   ```sh
   python -m pip download --isolated --require-hashes --no-deps --only-binary=:all: --python-version 3.13 --implementation cp --abi cp313 --platform manylinux_2_28_x86_64 --platform manylinux_2_17_x86_64 --platform manylinux2014_x86_64 -r tool/requirements-globe.txt -d <새 빈 폴더>
   ```

5. `python -m unittest discover -s tool`을 돌리고, 푸시한 뒤 Actions에서 `collect-globe`를 수동 실행해 build 잡의 "의존성 설치"가 통과하는지 봅니다.

**왜 `uv`와 `pip`을 함께 쓰나**: `pip download --platform …`만으로는 잠금 파일을 만들 수 없었습니다(실측). pip은 환경 표식을 이 컴퓨터 기준으로 평가해서 윈도우에서는 리눅스 전용 의존성(`eccodeslib`·`eckitlib`)을 빠뜨립니다. 또 `--platform manylinux_2_28_x86_64`처럼 하나만 적으면 낮은 태그(`manylinux2014`)의 wheel을 못 찾아 `cffi`를 엉뚱한 옛 버전(2.0.0b1)으로 고르기도 합니다. 그래서 하위 의존성 목록은 `uv`가 리눅스 x86_64·CPython 3.13 기준으로 풀고, 각 패키지의 wheel은 `pip`이 같은 대상에서 고르게 해서(`--only-binary`: 빌드 스크립트를 실행하지 않음) 받은 파일의 sha256(`pip hash`와 같은 값)을 적습니다. 모든 패키지에 해당 대상의 wheel이 정확히 하나씩 있어 해시도 패키지당 하나입니다.

**갱신이 멈추면**: 새 버전의 wheel이 더 높은 `manylinux` 태그(예: `manylinux_2_34`)만 내면 `pip download`가 "맞는 배포를 찾지 못함"으로 멈춥니다. 그때 `lock_requirements.py`의 `PLATFORMS` 범위와 잠금 파일 머리말의 glibc 숫자를 올리고, 러너의 glibc가 그 이상인지 확인합니다.

## 로컬 실행과 시험

`eccodes`가 필요하므로 폴더 안 가상환경에 설치합니다. 잠금 파일은 리눅스 러너 전용이라 로컬에서는 최상위 고정(`.in`)으로 설치합니다(해시 검사 없음, 개발용).

```sh
python -m venv .venv
.venv/bin/python -m pip install -r tool/requirements-globe.in   # Windows: .venv\Scripts\python
.venv/bin/python -m unittest discover -s tool -v
```

시험은 네트워크를 쓰지 않습니다. `test_collect_latest.py`는 가짜 전송으로 회차 선택, 중복 건너뛰기, 묶기 인자 규칙을, `test_publish_pack.py`는 가짜 `aws`와 가짜 공개 주소로 묶음 검사, 조각을 공개 주소로 확인한 뒤에야 manifest를 올리는지, 중간 실패 때 manifest를 올리지 않는지, 키 철자를 확인합니다. `test_workflow.py`·`test_requirements_lock.py`는 위 구조와 잠금 파일을, `test_check_upstream.py`는 원본 비교 도구(임시 git 저장소 포함)를, `test_globe_collector.py`는 복사해 온 수집 도구의 회차·강수 경계를 확인합니다.

로컬에서 두 단계를 직접 돌릴 수 있습니다. **`publish_pack.py`는 실제로 R2에 올립니다.** 위 환경 변수를 셸에 설정하고(파일에 두지 마세요) `aws` CLI v2가 필요합니다.

```sh
python tool/collect_latest.py <작업 폴더>     # 실제로 NOAA에서 받음. 묶음은 <작업 폴더>/P (R2 키 불필요)
python3 -I tool/publish_pack.py <작업 폴더>/P  # 묶음을 검사하고 실제로 R2에 올림
```

## 예약 실행이 꺼지지 않게 하기 (60일 규칙)

공개 저장소는 저장소 활동이 60일 없으면 예약(`schedule`) 워크플로가 자동으로 꺼집니다. 이 저장소는 사람이 거의 만지지 않으므로 대비가 필요합니다. 공식 문서(2026-11-29 확인)에 비춘 근거는 아래와 같습니다.

**공식 문서로 확인한 것**

- 규칙 자체: 공개 저장소에서 저장소 활동이 60일 없으면 예약 워크플로가 자동으로 꺼진다. 근거: [`schedule` 이벤트](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)와 [워크플로 비활성화·활성화](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/disable-and-enable-workflows)의 경고.
- 꺼진 워크플로의 REST `state` 값은 `disabled_inactivity`다([REST: 워크플로](https://docs.github.com/en/rest/actions/workflows)).
- 되살리는 방법: UI의 "Enable workflow", `gh workflow enable`, REST `PUT /repos/{owner}/{repo}/actions/workflows/{workflow_id}/enable`(Actions 쓰기 권한이 필요하며, 워크플로에서는 `permissions: actions: write`를 줍니다). 쓰기 권한자가 `cron` 줄을 바꾸는 커밋을 해도 되살아난다(`schedule` 절의 actor 설명).
- 예약 실행 알림은 `cron` 줄을 마지막으로 바꾼 사용자에게 간다.

**공식 문서로 확인하지 못한 것**

- 이미 켜져 있는 워크플로에 enable을 호출하면 60일 타이머가 되돌려지는가. 문서에는 "꺼진 것을 켠다"는 말만 있습니다. (타사 액션 [`liskin/gh-workflow-keepalive`](https://github.com/liskin/gh-workflow-keepalive)가 같은 호출을 쓰지만 공식 보증은 아닙니다.)
- 빈 커밋이 '저장소 활동'으로 세어지는가. 문서는 '저장소 활동'의 뜻을 적지 않았습니다. 커밋이 활동이라는 것이 통념이지만 문서화된 것은 아닙니다.

**그래서 한 일** — `.github/workflows/keepalive.yml`이 매달 1일 03:23 UTC에 둘 다 합니다. ① 수집·자기 자신 워크플로에 `gh workflow enable`을 호출하고(`actions: write`), ② 빈 기록 커밋을 남깁니다(`contents: write`, 이 워크플로 안에서만). 한쪽이 통하지 않아도 다른 쪽이 통하면 됩니다. 수집 워크플로 자체는 `contents: read`만 가집니다. 기본 브랜치에 푸시 제한(브랜치 보호)을 걸면 ②는 실패합니다.

**실제로 통하는지 보는 법** — 저장소를 만든 지 60일이 지난 뒤 다음 명령이 `active`를 돌려주면 통한 것입니다. `disabled_inactivity`면 통하지 않은 것입니다.

```sh
gh api repos/<소유자>/<저장소>/actions/workflows/collect-globe.yml --jq .state
```

**꺼졌을 때** — `gh workflow enable collect-globe.yml --repo <소유자>/<저장소>`(또는 Actions 탭의 "Enable workflow") 뒤에 한 번 수동 실행하고, `keepalive.yml`도 같은 방식으로 켭니다.

## 수집 도구 원본

수집 도구의 원본은 웨더차트 앱 저장소의 `tool/`에 있습니다. 원본이 바뀌면 이 저장소에도 옮깁니다. 아래 여섯 개는 원본을 한 글자도 고치지 않고 복사한 것입니다.

`build_weather_globe_sample.py` · `build_globe_temperature_pressure.py` · `build_globe_east_asia_clouds.py` · `split_globe_pack.py` · `finalize_globe_pack.py` · `test_globe_collector.py`

원본의 `requirements-globe.txt`(최상위 3개 고정)는 이 저장소에서 `requirements-globe.in`이라는 이름으로 같은 내용을 두고, `requirements-globe.txt`는 그것을 해시로 잠근 파일입니다(위 '의존성 고정과 갱신').

이 저장소에만 있는 파일은 `tool/collect_latest.py`(build 잡), `tool/publish_pack.py`(upload 잡), `tool/lock_requirements.py`(잠금 생성), `tool/check_upstream.py`(원본 비교), 시험 파일들(`test_collect_latest.py`·`test_publish_pack.py`·`test_workflow.py`·`test_requirements_lock.py`·`test_check_upstream.py`·`globe_fakes.py`), `.github/workflows/`의 두 워크플로입니다.

원본과 같은지는 `python tool/check_upstream.py <앱 저장소 폴더>`로 봅니다. 앱 저장소의 `main`(다른 브랜치·커밋은 `--ref`)에서 `git show`로 읽기만 하고, 줄바꿈 차이는 무시하며, `.in`은 앱 저장소의 `requirements-globe.txt`와 견줍니다. 이 저장소 쪽은 작업 폴더의 파일을 그대로 읽으므로 커밋하지 않은 수정도 비교에 들어갑니다. `같음`이 아닌 것(`다름`·`원본 없음`·`복사본 없음`)이 하나라도 있으면 종료 코드 1입니다. 앱 쪽이 바뀌어 `다름`이 나오면 원본을 이 저장소로 옮기고 시험을 다시 돌리세요. 앱 저장소가 있는 PC에서 손으로 돌리는 점검입니다(Actions에는 앱 저장소가 없어 자동으로 돌지 않습니다).

지구 그림(JPEG)은 앱이 이 수집 경로에서 쓰지 않아 복사하지 않았고, 수집기는 빈 `earth.jpg`를 임시 폴더에 만들어 다시 받지 않게 합니다.

## 한계

- **비밀과 의존 패키지가 같은 환경에 있던 위험은 해결했습니다**(잡 분리 + 해시 고정 — 위 '비밀과 외부 코드를 떼어 놓은 구조'). 남은 것은 두 가지입니다. ① 오염된 build 잡은 키를 읽지 못해도 잘못된 날씨 자료를 올리게 만들 수 있습니다(업로드 전 검사는 형식·일관성만 봅니다). ② 저장소 비밀은 이 저장소의 어느 브랜치에서 돌린 워크플로든 받을 수 있습니다(쓰기 권한자 한정). 더 줄이려면 upload 잡에 GitHub **Environment**를 걸고(배포 브랜치를 `main`으로 제한) 비밀을 환경 비밀로 옮기세요. 설정 변경이 필요해 쓰지 않았습니다.
- upload 잡이 실패하면 Actions에서 **Re-run failed jobs**로 upload 잡만 다시 돌릴 수 있습니다(묶음 artifact는 1일 보관). 그사이 더 새 회차가 올라갔다면 upload 잡은 올리지 않고 끝납니다. 하루가 지나면 다음 예약 실행이 새로 묶습니다.
- 알림: 예약 실행 실패 메일은 `cron` 줄을 마지막으로 바꾼 사용자에게 갑니다(공식 문서). 메일을 받을 계정이 첫 푸시를 하세요.
- 새 manifest는 조각을 모두 올리고 **공개 주소에서 조각 1개가 온전히 보이는 것을 확인한 뒤에만** 올립니다. 공개 경로 설정이 잘못돼 있으면 manifest를 올리기 전에 실패로 끝나고 앱이 보던 기존 회차가 그대로 남습니다. 이 경우 같은 회차는 아직 '올린 회차'가 아니므로, 설정을 고친 뒤 upload 잡을 다시 돌리면(위 항목, artifact 1일 보관) 같은 묶음을 다시 올립니다. 조각 확인은 1개만 하므로 나머지 조각까지 공개 주소로 일일이 대조하지는 않습니다(`aws`가 올릴 때 오류를 내지 않았다는 것과 같은 경로의 1개가 맞다는 것에 기댑니다). manifest를 올린 뒤의 마지막 확인(공개 manifest의 `runUtc`)이 실패했다면 둘 중 하나입니다. 올린 manifest는 이미 공개됐는데 확인 요청만 실패했거나(일시 오류), 공개 주소가 아직 옛 manifest나 404를 보여 주는 것입니다. 앱이 새 회차를 보는지는 `curl -s <manifest 주소>`의 `runUtc`로 확인하고, upload 잡을 다시 돌리면 이미 공개됐을 때는 '이미 올린 회차'로 끝나고 아니면 다시 올립니다.
- NOAA의 파일 이름이나 구조가 바뀌면 수집 도구를 고쳐야 합니다. 그때까지 수집은 실패로 끝나고 기존 manifest가 유지됩니다.

## 처음 실행할 때 확인할 것

1. Actions 탭에서 `collect-globe`를 수동 실행(Run workflow)합니다.
2. build 잡 로그에서 "의존성 설치"가 통과하는지(`--require-hashes` — 리눅스 wheel 해시가 러너에서 실제로 맞는지), 시험이 통과하는지, `eccodes`를 불러오는지, `묶음 완료:` 줄의 조각 수·걸린 시간을 봅니다. 마지막 단계의 "묶음 넘기기"가 `globe-pack` artifact를 올립니다.
3. upload 잡 로그에서 `aws` CLI 동작(R2 체크섬 포함), 마지막 `올림 완료:` 줄의 객체 수·바이트를 봅니다. `공개 조각을 확인하지 못했습니다(…)`로 멈췄다면 괄호 안이 이유이고, 3번 다시 시도한 뒤였으며 manifest는 올라가지 않았습니다. `HTTP 404`·`연결 실패(…)`는 공개 주소 설정(`GLOBE_PUBLIC_BASE_URL`, 버킷의 공개 접근)이 틀렸거나 공개 주소 쪽 장애이고, `Content-Encoding이 붙어 있음`·`sha256이 올린 파일과 다름`은 공개 경로가 파일을 바꿔서 내보내는 것입니다. artifact를 풀면 `manifest.json`이 폴더 바로 아래에 있어야 합니다(없으면 "묶음 검사 실패: manifest.json이 없거나…"로 멈춥니다).
4. `curl -sI <manifest 주소>`가 200과 `cache-control: public, max-age=60`을 돌려주고, 조각 주소의 응답에 `content-encoding` 헤더가 없는지 봅니다.
5. 바로 한 번 더 실행하면 build 잡이 `이미 올린 회차입니다`로 끝나고 upload 잡이 건너뛰어지는지 봅니다.

## 라이선스

라이선스 파일을 두지 않았습니다(모든 권리 보유). 위에 적은 NOAA 자료의 이용 조건은 이 저장소의 라이선스와 별개입니다.
