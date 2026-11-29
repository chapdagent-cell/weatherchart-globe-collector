# weatherchart-globe-collector

웨더차트 3D 지구본에 쓸 **최신 NOAA GFS 회차**를 하루 두 번 받아 묶어서 Cloudflare R2에 올리는 수집기입니다.

*(English: collects the latest NOAA GFS cycle twice a day, repacks it, and publishes it to Cloudflare R2 for the Weatherchart globe.)*

## 하는 일

```
NOAA 공개 버킷(GRIB2)
  → GitHub Actions (04:37 · 16:37 UTC)
  → tool/collect_latest.py   회차 선택 → 묶기 → 업로드 → 공개 주소 확인
  → R2: <R2_PREFIX>/runs/<회차>/조각  (먼저)
        <R2_PREFIX>/manifest.json     (마지막)
  → 앱이 manifest 주소를 읽어 최신 회차를 재생
```

`collect_latest.py`는 한 번 실행할 때 이 순서로 움직입니다.

1. **회차 선택** — 지금 시각을 6시간 단위(00·06·12·18 UTC)로 내린 최근 4개 회차 중, `1p00`과 `0p25`의 `f024.idx`가 모두 올라온 가장 새 회차를 고릅니다.
2. **중복 확인** — 공개 manifest의 `runUtc`가 고른 회차와 같으면 아무것도 하지 않고 끝냅니다(중복 실행은 무해). 공개 주소가 404면 처음이므로 계속합니다. 404 이외의 오류(403·5xx 등)는 업로드 전에 멈춥니다.
3. **묶기** — 수집기 세 개(`build_weather_globe_sample`·`build_globe_temperature_pressure`·`build_globe_east_asia_clouds`)를 `--run YYYYMMDDHH`로 돌리고 `split_globe_pack`으로 43개 조각과 `manifest.json`을 만듭니다.
4. **업로드** — `aws s3 cp --endpoint-url`로 조각을 먼저, `manifest.json`을 마지막에 올립니다. 조각마다 3번까지 다시 시도하고, 하나라도 끝내 실패하면 manifest를 올리지 않고 실패로 끝냅니다. 그러면 앱이 보던 기존 manifest가 그대로 남습니다.
5. **공개 주소 확인** — 올린 뒤 공개 주소에서 manifest의 `runUtc`와 조각 1개의 sha256(그리고 `Content-Encoding`이 없는지)을 대조합니다.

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

| 이름 | 종류 | 필수 | 기본값 | 설명 |
|---|---|---|---|---|
| `R2_ACCESS_KEY_ID` | Secret | 예 | — | R2 S3 토큰의 Access Key ID. 권한은 "Object Read & Write, 이 버킷만" |
| `R2_SECRET_ACCESS_KEY` | Secret | 예 | — | 같은 토큰의 Secret Access Key |
| `R2_ENDPOINT` | Secret | 예 | — | S3 API 주소(`https://<계정>.r2.cloudflarestorage.com`). 계정 식별자가 들어 있어 비밀로 둡니다 |
| `GLOBE_PUBLIC_BASE_URL` | Variable | 예 | — | 공개 주소의 머리(끝의 `/`는 있어도 없어도 됩니다). manifest는 `<이 값>/<R2_PREFIX>/manifest.json`에 있어야 하고, 앱이 받는 manifest 전체 주소와 같은 곳을 가리켜야 합니다 |
| `R2_BUCKET` | Variable | 아니오 | `weatherchart-globe` | 버킷 이름 |
| `R2_PREFIX` | Variable | 아니오 | `globe/v1` | 객체 키 머리 |

공개 주소(r2.dev, Worker, 사용자 도메인 중 무엇이든)는 코드에 박지 않고 `GLOBE_PUBLIC_BASE_URL` 하나로만 받습니다. 이름이 빠졌거나 `https://`로 시작하지 않으면 값은 출력하지 않고 빠진 이름만 알리고 멈춥니다.

설정하는 곳은 저장소 **Settings → Secrets and variables → Actions**입니다(Secrets 탭에 비밀 3개, Variables 탭에 변수). 명령으로 하려면 다음과 같이 하고, 값은 물어볼 때 붙여 넣습니다(터미널 기록·파일·채팅에 남기지 않습니다).

```sh
gh secret set R2_ACCESS_KEY_ID --repo <소유자>/<저장소>
gh secret set R2_SECRET_ACCESS_KEY --repo <소유자>/<저장소>
gh secret set R2_ENDPOINT --repo <소유자>/<저장소>
gh variable set GLOBE_PUBLIC_BASE_URL --repo <소유자>/<저장소>
```

비밀은 워크플로의 **수집 단계에만** 전달하고, 워크플로에는 `pull_request` 계열 트리거가 없어 포크나 외부 변경에는 비밀이 가지 않습니다. 실행 로그는 공개 저장소라 누구나 볼 수 있으므로, 실패 메시지에서 엔드포인트 주소·키를 가립니다. 비밀을 출력하는 단계를 추가하지 마세요.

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

## 로컬 실행과 시험

`eccodes`가 필요하므로 폴더 안 가상환경에 설치합니다.

```sh
python -m venv .venv
.venv/bin/python -m pip install -r tool/requirements-globe.txt   # Windows: .venv\Scripts\python
.venv/bin/python -m unittest discover -s tool -v
```

시험은 네트워크를 쓰지 않습니다. `test_collect_latest.py`는 가짜 전송과 가짜 `aws`로 회차 선택, 중복 건너뛰기, manifest가 마지막인지, 중간 실패 때 manifest를 올리지 않는지, 키 철자를 확인하고, `test_globe_collector.py`는 복사해 온 수집 도구의 회차·강수 경계를 확인합니다.

로컬에서 `python tool/collect_latest.py`를 직접 돌리면 **실제로 NOAA에서 받고 R2에 올립니다.** 위 환경 변수를 셸에 설정하고(파일에 두지 마세요) `aws` CLI v2가 필요합니다.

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

수집 도구의 원본은 웨더차트 앱 저장소의 `tool/`에 있습니다. 원본이 바뀌면 이 저장소에도 옮깁니다. 아래 일곱 개는 원본을 한 글자도 고치지 않고 복사한 것입니다.

`build_weather_globe_sample.py` · `build_globe_temperature_pressure.py` · `build_globe_east_asia_clouds.py` · `split_globe_pack.py` · `finalize_globe_pack.py` · `test_globe_collector.py` · `requirements-globe.txt`

이 저장소에만 있는 파일은 `tool/collect_latest.py`, `tool/test_collect_latest.py`, `.github/workflows/`의 두 워크플로입니다. 원본과 같은지는 앱 저장소 쪽에서 `git show main:tool/<파일> | sha256sum`으로 구한 값을 이 저장소의 `sha256sum tool/<파일>`과 비교해서 봅니다. 지구 그림(JPEG)은 앱이 이 수집 경로에서 쓰지 않아 복사하지 않았고, 수집기는 빈 `earth.jpg`를 임시 폴더에 만들어 다시 받지 않게 합니다.

## 한계

- **비밀과 의존 패키지가 같은 환경에 있습니다.** 수집 단계의 파이썬 프로세스가 `numpy`·`Pillow`·`eccodes`를 불러오는 동안 R2 키가 환경 변수에 있고, `requirements-globe.txt`는 이 셋만 버전을 고정합니다. `eccodes`가 끌어오는 `eccodeslib`·`cffi`·`attrs` 같은 의존성은 고정하지 않아 매 실행 최신판이 설치됩니다. 의존 패키지가 오염되면 키를 읽을 수 있습니다. 그래서 R2 토큰은 반드시 "이 버킷만 Object Read & Write"로 만드세요(최악의 경우도 이 버킷의 자료를 바꾸거나 지우는 데 그칩니다). 근본 대책은 해시 고정 잠금 파일(`pip install --require-hashes`)이나 빌드(비밀 없음)와 업로드(비밀 있음)를 별도 job으로 나누는 것이며 후속 과제입니다.
- 알림: 예약 실행 실패 메일은 `cron` 줄을 마지막으로 바꾼 사용자에게 갑니다(공식 문서). 메일을 받을 계정이 첫 푸시를 하세요.
- 새 manifest는 조각을 모두 올린 직후 공개되고, 그다음에 공개 주소 확인을 합니다. 공개 경로 설정이 잘못돼 있으면 새 manifest가 노출된 채 실행이 실패합니다(앱은 받지 못한 조각 때문에 이전 회차로 물러납니다). 설정을 고친 뒤에는 같은 회차를 중복으로 보고 건너뛰므로 다시 올릴 필요는 없습니다.
- NOAA의 파일 이름이나 구조가 바뀌면 수집 도구를 고쳐야 합니다. 그때까지 수집은 실패로 끝나고 기존 manifest가 유지됩니다.

## 처음 실행할 때 확인할 것

1. Actions 탭에서 `collect-globe`를 수동 실행(Run workflow)합니다.
2. 로그에서 `eccodes` 설치와 `aws` CLI 동작(R2 체크섬 포함), 걸린 시간, 마지막 `올림 완료:` 줄의 객체 수·바이트를 봅니다.
3. `curl -sI <manifest 주소>`가 200과 `cache-control: public, max-age=60`을 돌려주고, 조각 주소의 응답에 `content-encoding` 헤더가 없는지 봅니다.
4. 바로 한 번 더 실행하면 `이미 올린 회차입니다`로 끝나는지 봅니다.

## 라이선스

라이선스 파일을 두지 않았습니다(모든 권리 보유). 위에 적은 NOAA 자료의 이용 조건은 이 저장소의 라이선스와 별개입니다.
