"""최신 NOAA GFS 회차를 묶어 Cloudflare R2에 올린다. GitHub Actions가 하루 두 번 부른다.

설정은 모두 환경 변수로 받는다. 공개 저장소이므로 값은 코드와 로그에 남기지 않는다.
  비밀: R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, R2_ENDPOINT
  일반: GLOBE_PUBLIC_BASE_URL(필수), R2_BUCKET(기본 weatherchart-globe), R2_PREFIX(기본 globe/v1)
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from build_weather_globe_sample import root_for_run

TOOL = Path(__file__).resolve().parent
CHUNK_CACHE = 'public, max-age=604800, immutable'  # 회차 폴더의 조각은 바뀌지 않는다
MANIFEST_CACHE = 'public, max-age=60'  # 새 회차를 앱이 1분 안에 보게 한다


def config(env):
    """환경 변수에서 설정을 읽는다. 값은 출력하지 않고 빠진 이름만 알린다."""
    required = ('R2_ACCESS_KEY_ID', 'R2_SECRET_ACCESS_KEY', 'R2_ENDPOINT', 'GLOBE_PUBLIC_BASE_URL')
    # 비밀을 붙여 넣을 때 끼는 공백·줄바꿈은 떼어 낸다.
    value = {name: (env.get(name) or '').strip() for name in (*required, 'R2_BUCKET', 'R2_PREFIX')}
    missing = [name for name in required if not value[name]]
    if missing:
        raise SystemExit('설정이 없습니다: ' + ', '.join(missing))
    for name in ('R2_ENDPOINT', 'GLOBE_PUBLIC_BASE_URL'):
        if not value[name].startswith('https://'):
            raise SystemExit(f'{name}은 https:// 로 시작해야 합니다')
    return {
        'key_id': value['R2_ACCESS_KEY_ID'],
        'secret': value['R2_SECRET_ACCESS_KEY'],
        'endpoint': value['R2_ENDPOINT'],
        'bucket': value['R2_BUCKET'] or 'weatherchart-globe',
        'prefix': (value['R2_PREFIX'] or 'globe/v1').strip('/'),
        'public': value['GLOBE_PUBLIC_BASE_URL'].rstrip('/'),
    }


def manifest_key(cfg):
    """R2와 공개 주소가 함께 쓰는 manifest 경로."""
    return f"{cfg['prefix']}/manifest.json"


def chunk_key(cfg, run_utc, name):
    """조각 경로. 회차 폴더 이름은 manifest의 runUtc 원문이다(YYYYMMDDHH 형식은 앱이 받지 않는다)."""
    return f"{cfg['prefix']}/runs/{run_utc}/{name}"


def http(url, method='GET'):
    """(상태 코드, 소문자 헤더, 본문). HTTP 오류 코드는 값으로, 연결 실패는 예외로 돌려준다."""
    # 기본 Python-urllib 이름은 Cloudflare의 브라우저 검사에서 막히는 일이 있어 일반 자동화 이름을 쓴다.
    request = Request(url, method=method, headers={'User-Agent': 'globe-collector/1'})
    try:
        with urlopen(request, timeout=60) as response:
            return response.status, {k.lower(): v for k, v in response.getheaders()}, response.read()
    except HTTPError as error:
        return error.code, {k.lower(): v for k, v in error.headers.items()}, error.read()


def exists(fetch, url):
    """객체가 있는지 본다. 404·403은 '아직 없음', 그 밖의 오류 상태는 일시 장애로 보고 멈춘다."""
    status = fetch(url, 'HEAD')[0]
    if status == 200:
        return True
    if status in (403, 404):
        return False
    raise RuntimeError(f'GFS 파일 확인 실패(HTTP {status}): {url}')


def latest_run(now, fetch):
    """6시간 단위로 내린 최근 4개 회차 중 1p00·0p25 f024.idx가 모두 있는 가장 새 회차(YYYYMMDDHH)."""
    start = now.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    start -= timedelta(hours=start.hour % 6)
    for back in range(4):
        run = (start - timedelta(hours=6 * back)).strftime('%Y%m%d%H')
        if all(exists(fetch, f'{root_for_run(run, res)}.f024.idx') for res in ('1p00', '0p25')):
            return run
    raise RuntimeError('최근 4개 GFS 회차에 f024까지 올라온 자료가 없습니다')


def published_run(cfg, fetch, query=''):
    """공개 manifest의 runUtc. 아직 없으면(404) None, 그 밖의 오류 상태는 예외."""
    status, _, body = fetch(f"{cfg['public']}/{manifest_key(cfg)}{query}")
    if status == 404:
        return None
    if status != 200:
        raise RuntimeError(f'공개 manifest 확인 실패(HTTP {status})')
    try:
        return json.loads(body)['runUtc']
    except (ValueError, KeyError, TypeError):
        return None  # 깨진 manifest는 새 회차로 덮어써서 고친다


def build_pack(run, work, runner=subprocess.run):
    """세 수집기와 split_globe_pack을 돌려 올릴 조각 폴더 work/P를 만든다."""
    source, pack = work / 'S', work / 'P'
    source.mkdir()
    (source / 'earth.jpg').touch()  # 표본 수집기가 (앱이 쓰지 않는) 지구 그림을 다시 받지 않게 한다

    def script(name, *args):
        return [sys.executable, str(TOOL / name), *map(str, args)]

    for command in (
        script('build_weather_globe_sample.py', '--run', run, '--output', source),
        script('build_globe_temperature_pressure.py', '--run', run, '--output', source / 'temperature_pressure.bin'),
        script('build_globe_east_asia_clouds.py', '--run', run, '--output', source / 'east_asia_clouds.bin'),
        script('split_globe_pack.py', source, pack),
    ):
        runner(command, check=True)
    return pack


def hide(text, cfg):
    """공개 로그에 계정 주소·키가 남지 않게 가린다(Actions 마스킹은 값 전체가 같을 때만 통한다)."""
    secrets = (cfg['endpoint'], urlparse(cfg['endpoint']).hostname, cfg['key_id'], cfg['secret'])
    for secret in filter(None, secrets):
        text = text.replace(secret, '***')
    return text


def upload(pack, manifest, cfg, runner=subprocess.run):
    """조각을 먼저, manifest를 마지막에 올린다. 조각 하나가 3번 다 실패하면 예외로 멈춰 manifest를 올리지 않는다.

    (올린 객체 수, 올린 바이트 수)를 돌려준다.
    """
    env = {
        **os.environ,
        'AWS_ACCESS_KEY_ID': cfg['key_id'],
        'AWS_SECRET_ACCESS_KEY': cfg['secret'],
        'AWS_DEFAULT_REGION': 'auto',  # R2의 리전 값. SDK가 요구할 뿐 R2는 쓰지 않는다
        # AWS CLI 2.22.36부터 기본인 체크섬 trailer를 끈다(S3 호환 서비스와 어긋나는 일을 막는다).
        # 무결성은 올린 뒤 sha256 대조(verify)로 확인한다.
        'AWS_REQUEST_CHECKSUM_CALCULATION': 'when_required',
    }

    def copy(path, key, cache, content_type):
        # Content-Encoding은 일부러 붙이지 않는다. 붙으면 앱이 받을 때 압축이 풀려 sha256 검사가 깨진다.
        command = ['aws', 's3', 'cp', str(path), f"s3://{cfg['bucket']}/{key}",
                   '--endpoint-url', cfg['endpoint'], '--cache-control', cache,
                   '--content-type', content_type, '--only-show-errors']
        for attempt in (1, 2, 3):
            done = runner(command, env=env, capture_output=True, text=True)
            if done.returncode == 0:
                return path.stat().st_size
            print(f'업로드 실패 {attempt}/3: {key}\n{hide(done.stderr, cfg)}', file=sys.stderr)
            if attempt < 3:
                time.sleep(2 * attempt)
        raise RuntimeError(f'업로드 실패: {key}')

    count, size = 0, 0
    for chunks in manifest['layers'].values():
        for chunk in chunks:
            size += copy(pack / chunk['file'], chunk_key(cfg, manifest['runUtc'], chunk['file']),
                         CHUNK_CACHE, 'application/gzip')
            count += 1
    size += copy(pack / 'manifest.json', manifest_key(cfg), MANIFEST_CACHE, 'application/json')
    return count + 1, size


def verify(manifest, cfg, fetch):
    """공개 주소로 manifest의 runUtc와 조각 1개의 sha256·Content-Encoding 없음을 대조한다."""
    query = f'?t={int(time.time())}'  # 가장자리 캐시(최대 60초)가 옛 manifest를 주지 못하게 한다
    # urllib은 Accept-Encoding: identity로 요청하므로 응답에 Content-Encoding이 보이면 전송 압축이 아니라
    # 객체 자체에 붙은 값이다(앱의 sha256 검사를 깨는 경우). gzip으로 요청하면 이 둘을 구분할 수 없다.
    seen = published_run(cfg, fetch, query)
    if seen != manifest['runUtc']:
        raise RuntimeError(f"공개 manifest의 회차({seen})가 올린 회차({manifest['runUtc']})와 다릅니다")
    chunk = next(iter(manifest['layers'].values()))[0]
    status, headers, body = fetch(
        f"{cfg['public']}/{chunk_key(cfg, manifest['runUtc'], chunk['file'])}{query}")
    if status != 200 or hashlib.sha256(body).hexdigest() != chunk['sha256'] or headers.get('content-encoding'):
        raise RuntimeError(f"공개 조각이 올린 파일과 다릅니다(HTTP {status}): {chunk['file']}")


def collect(cfg, now, fetch=http, build=build_pack, runner=subprocess.run):
    """수집 1회: 회차 선택, 이미 올렸으면 종료, 묶기, 업로드, 공개 주소 확인. 새로 올린 runUtc(없으면 None)."""
    started = time.monotonic()
    run = latest_run(now, fetch)
    run_utc = datetime.strptime(run, '%Y%m%d%H').strftime('%Y-%m-%dT%H:00:00Z')
    if published_run(cfg, fetch) == run_utc:
        print(f'이미 올린 회차입니다: {run_utc}')
        return None
    print(f'새 회차를 올립니다: {run_utc}')
    with tempfile.TemporaryDirectory() as work:
        pack = build(run, Path(work))
        manifest = json.loads((pack / 'manifest.json').read_text(encoding='utf-8'))
        if manifest['runUtc'] != run_utc:
            raise RuntimeError(f"묶음 회차({manifest['runUtc']})가 선택한 회차({run_utc})와 다릅니다")
        count, size = upload(pack, manifest, cfg, runner)
    verify(manifest, cfg, fetch)
    print(f'올림 완료: {run_utc} 객체 {count}개 {size:,}바이트 {time.monotonic() - started:.0f}초')
    return run_utc


def main():
    collect(config(os.environ), datetime.now(timezone.utc))


if __name__ == '__main__':
    main()
