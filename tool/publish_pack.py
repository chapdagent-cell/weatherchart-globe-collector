"""build 잡이 만든 묶음을 검사해 Cloudflare R2에 올린다. GitHub Actions의 upload 잡이 부른다.

    python3 -I tool/publish_pack.py <manifest.json과 조각이 든 폴더>

R2 키를 쥔 채 도는 유일한 코드다. 그래서 표준 라이브러리와 러너에 이미 있는 aws CLI만 쓴다(PyPI 패키지·형제 모듈을
불러오지 않는다. 시험이 import 목록을 지킨다). 묶음은 서드파티 패키지가 돌던 build 잡의 산출물이라 믿지 않고,
올리기 전에 목록과 실제 파일을 대조한다. collect_latest.py(build 잡)도 설정·공개 주소 도우미를 여기서 가져다 쓴다.

설정은 모두 환경 변수로 받는다. 공개 저장소이므로 값은 코드와 로그에 남기지 않는다.
  비밀: R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, R2_ENDPOINT
  일반: GLOBE_PUBLIC_BASE_URL(필수), R2_BUCKET(기본 weatherchart-globe), R2_PREFIX(기본 globe/v1)
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from datetime import datetime, timezone
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

SECRETS = ('R2_ACCESS_KEY_ID', 'R2_SECRET_ACCESS_KEY', 'R2_ENDPOINT')
CHUNK_CACHE = 'public, max-age=604800, immutable'  # 회차 폴더의 조각은 바뀌지 않는다
MANIFEST_CACHE = 'public, max-age=60'  # 새 회차를 앱이 1분 안에 보게 한다

# 묶음 검사 기준. 실제 묶음은 조각 43개·약 5.7 MB이고 manifest는 수 KB다. 이보다 훨씬 크면 이상으로 보고 올리지 않는다.
RUN_UTC = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T(?:00|06|12|18):00:00Z')  # [0-9]: \d는 다른 문자의 숫자도 받는다
LAYER_NAME = re.compile(r'[a-z][a-z0-9_]*')
SHA256 = re.compile(r'[0-9a-f]{64}')
MANIFEST_KEYS = {'version', 'source', 'runUtc', 'layers'}  # split_globe_pack이 쓰는 항목 그대로
CHUNK_KEYS = {'leadHour', 'file', 'bytes', 'rawBytes', 'sha256'}
MAX_CHUNKS, MAX_PACK_BYTES, MAX_MANIFEST_BYTES = 200, 100 * 2**20, 256 * 2**10


def config(env, secrets=True):
    """환경 변수에서 설정을 읽는다. 값은 출력하지 않고 빠진 이름만 알린다.

    secrets=False는 비밀이 없는 build 잡용이다. 이미 올린 회차를 공개 주소로 확인하는 데 필요한 것만 요구한다.
    """
    required = (*SECRETS, 'GLOBE_PUBLIC_BASE_URL') if secrets else ('GLOBE_PUBLIC_BASE_URL',)
    # 비밀을 붙여 넣을 때 끼는 공백·줄바꿈은 떼어 낸다.
    value = {name: (env.get(name) or '').strip() for name in (*required, 'R2_BUCKET', 'R2_PREFIX')}
    missing = [name for name in required if not value[name]]
    if missing:
        raise SystemExit('설정이 없습니다: ' + ', '.join(missing))
    for name in ('R2_ENDPOINT', 'GLOBE_PUBLIC_BASE_URL'):
        if name in required and not value[name].startswith('https://'):
            raise SystemExit(f'{name}은 https:// 로 시작해야 합니다')
    return {
        'key_id': value.get('R2_ACCESS_KEY_ID'),
        'secret': value.get('R2_SECRET_ACCESS_KEY'),
        'endpoint': value.get('R2_ENDPOINT'),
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


def hide(text, cfg):
    """공개 로그에 계정 주소·키가 남지 않게 가린다(Actions 마스킹은 값 전체가 같을 때만 통한다)."""
    secrets = (cfg['endpoint'], urlparse(cfg['endpoint']).hostname, cfg['key_id'], cfg['secret'])
    for secret in filter(None, secrets):
        text = text.replace(secret, '***')
    return text


def _require(condition, message):
    if not condition:
        raise RuntimeError(f'묶음 검사 실패: {message}')


def _is_int(value, high):
    """JSON 정수(불리언 제외)이고 0 이상 high 이하인가."""
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= high


def _regular_file(path):
    """심볼릭 링크가 아닌 일반 파일인가."""
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except OSError:
        return False


def _cycle_time(run_utc):
    """'YYYY-MM-DDTHH:00:00Z'를 UTC 시각으로. 형식이나 달력에 맞지 않으면 ValueError(문자열이 아니면 TypeError)."""
    return datetime.strptime(run_utc, '%Y-%m-%dT%H:00:00Z').replace(tzinfo=timezone.utc)


def _is_run_utc(value):
    """앱이 받는 회차 표기인가: ASCII 숫자, 00·06·12·18시, 달력에 있는 날짜."""
    if not (isinstance(value, str) and RUN_UTC.fullmatch(value)):
        return False
    try:
        _cycle_time(value)
    except ValueError:
        return False
    return True


def load_pack(pack):
    """build 잡이 넘긴 묶음을 올리기 전에 검사하고 manifest를 돌려준다. 어긋나면 RuntimeError(아무것도 올리지 않는다).

    조각 이름은 R2 키가 되므로 `<레이어>-<시각 3자리>.bin.gz` 꼴만 받고, 크기·sha256은 목록이 아니라 실제 파일로 대조한다.
    목록에 없는 항목·파일도 받지 않는다. manifest.json은 검사한 값을 split_globe_pack과 같은 방식으로 쓴 글과 같아야 한다
    (올라가는 글과 검사한 값이 갈라지는 중복 키·다른 이스케이프를 거른다). 오류 글에 넣는 이름은 repr로 감싸
    줄바꿈이 로그 명령(::error:: 등)이 되지 않게 한다.
    """
    pack = Path(pack)
    path = pack / 'manifest.json'
    _require(_regular_file(path) and path.stat().st_size <= MAX_MANIFEST_BYTES, 'manifest.json이 없거나 너무 큽니다')
    try:
        text = path.read_text(encoding='utf-8')
        manifest = json.loads(text)
        canonical = json.dumps(manifest, ensure_ascii=False, indent=2) + '\n'
    except (ValueError, RecursionError) as error:  # 깊이 중첩된 JSON은 RecursionError
        raise RuntimeError(f'묶음 검사 실패: manifest.json을 읽을 수 없습니다({type(error).__name__})') from None
    _require(isinstance(manifest, dict) and set(manifest) == MANIFEST_KEYS, 'manifest 항목이 정해진 것과 다릅니다')
    _require(text == canonical, 'manifest.json이 split_globe_pack이 쓰는 형식 그대로가 아닙니다')
    _require(_is_int(manifest['version'], 1) and manifest['version'] == 1 and manifest['source'] == 'NOAA GFS',
             'version·source가 다릅니다')
    run_utc = manifest['runUtc']
    _require(_is_run_utc(run_utc), 'runUtc 형식이나 날짜가 올바르지 않습니다')
    layers = manifest['layers']
    _require(isinstance(layers, dict) and layers, 'layers가 비었습니다')
    sizes, total = {}, 0
    for layer, chunks in layers.items():
        _require(LAYER_NAME.fullmatch(layer) and isinstance(chunks, list) and chunks, f'레이어가 올바르지 않습니다: {layer!r}')
        for chunk in chunks:
            _require(isinstance(chunk, dict) and set(chunk) == CHUNK_KEYS, f'조각 항목이 정해진 것과 다릅니다: {layer!r}')
            hour, name = chunk['leadHour'], chunk['file']
            _require(_is_int(hour, 999) and name == f'{layer}-{hour:03}.bin.gz',
                     f'조각 이름이 정해진 꼴이 아닙니다: {name!r}')
            _require(name not in sizes, f'조각 이름이 겹칩니다: {name!r}')
            _require(len(sizes) < MAX_CHUNKS, '조각이 너무 많습니다')
            _require(_is_int(chunk['bytes'], 2**31) and _is_int(chunk['rawBytes'], 2**31)
                     and isinstance(chunk['sha256'], str) and SHA256.fullmatch(chunk['sha256']),
                     f'조각 값이 올바르지 않습니다: {name!r}')
            file = pack / name
            _require(_regular_file(file), f'조각 파일이 없거나 일반 파일이 아닙니다: {name!r}')
            size = file.stat().st_size
            _require(size == chunk['bytes'], f'조각 크기가 목록과 다릅니다: {name!r}')
            total += size
            _require(total <= MAX_PACK_BYTES, '묶음이 너무 큽니다')
            with file.open('rb') as stream:
                digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            _require(digest == chunk['sha256'], f'조각 sha256이 목록과 다릅니다: {name!r}')
            sizes[name] = size
    extra = sorted(entry.name for entry in pack.iterdir() if entry.name not in sizes and entry.name != 'manifest.json')
    _require(not extra, f'목록에 없는 파일이 {len(extra)}개 있습니다: {extra[:10]!r}')
    return manifest


def _aws_copy(cfg, runner):
    """`aws s3 cp` 한 번(실패하면 3번까지)을 하는 함수를 만든다. 그 함수는 올린 바이트 수를 돌려준다."""
    env = {
        **os.environ,
        'AWS_ACCESS_KEY_ID': cfg['key_id'],
        'AWS_SECRET_ACCESS_KEY': cfg['secret'],
        'AWS_DEFAULT_REGION': 'auto',  # R2의 리전 값. SDK가 요구할 뿐 R2는 쓰지 않는다
        # AWS CLI 2.22.36부터 기본인 체크섬 trailer를 끈다(S3 호환 서비스와 어긋나는 일을 막는다).
        # 무결성은 올리기 전 묶음 대조(load_pack)와 올린 뒤 공개 주소 sha256 대조(verify_chunk)로 확인한다.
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

    return copy


def upload_chunks(pack, manifest, cfg, runner=subprocess.run):
    """조각을 모두 올린다. 하나가 3번 다 실패하면 예외로 멈춘다. (올린 조각 수, 올린 바이트 수)."""
    copy = _aws_copy(cfg, runner)
    count, size = 0, 0
    for chunks in manifest['layers'].values():
        for chunk in chunks:
            size += copy(pack / chunk['file'], chunk_key(cfg, manifest['runUtc'], chunk['file']),
                         CHUNK_CACHE, 'application/gzip')
            count += 1
    return count, size


def upload_manifest(pack, cfg, runner=subprocess.run):
    """manifest.json을 올린다(올린 바이트 수). 3번 다 실패하면 예외로 멈추고 앱이 보던 옛 manifest가 남는다."""
    return _aws_copy(cfg, runner)(pack / 'manifest.json', manifest_key(cfg), MANIFEST_CACHE, 'application/json')


def _chunk_problem(url, chunk, fetch):
    """공개 조각이 올린 파일 그대로 보이면 None, 아니면 문제를 한 줄로. 글에는 고정 문구·숫자·예외 이름만 넣는다."""
    # urllib은 Accept-Encoding: identity로 요청하므로 응답에 Content-Encoding이 보이면 전송 압축이 아니라
    # 객체 자체에 붙은 값이다(앱의 sha256 검사를 깨는 경우). gzip으로 요청하면 이 둘을 구분할 수 없다.
    try:
        status, headers, body = fetch(f'{url}?t={int(time.time())}')
    except (OSError, HTTPException) as error:  # 연결·DNS·TLS·시간 초과, 받다 만 본문. 예외 글은 줄바꿈·주소가 섞일 수 있어 찍지 않는다
        return f'연결 실패({type(error).__name__})'
    if status != 200:
        return f'HTTP {status}'
    if headers.get('content-encoding'):
        return 'Content-Encoding이 붙어 있음'
    if hashlib.sha256(body).hexdigest() != chunk['sha256']:
        return 'sha256이 올린 파일과 다름'
    return None


def verify_chunk(manifest, cfg, fetch):
    """공개 주소로 조각 1개를 대조한다(sha256·Content-Encoding 없음). manifest를 올리기 전에 거치는 관문이다.

    일시 오류로 새 회차를 놓치지 않게 조각 올리기처럼 3번까지 시도한다. 끝내 어긋나면 예외로 멈춰 manifest를 올리지 않는다.
    """
    chunk = next(iter(manifest['layers'].values()))[0]
    url = f"{cfg['public']}/{chunk_key(cfg, manifest['runUtc'], chunk['file'])}"
    for attempt in (1, 2, 3):
        problem = _chunk_problem(url, chunk, fetch)
        if problem is None:
            return
        print(f"공개 조각 확인 실패 {attempt}/3: {chunk['file']} ({problem})", file=sys.stderr)
        if attempt < 3:
            time.sleep(2 * attempt)
    raise RuntimeError(f"공개 조각을 확인하지 못했습니다({problem}): {chunk['file']} (manifest는 올리지 않았습니다)")


def verify_manifest(manifest, cfg, fetch):
    """올린 manifest가 공개 주소에서 올린 회차로 보이는지 대조한다."""
    seen = published_run(cfg, fetch, f'?t={int(time.time())}')  # 가장자리 캐시(최대 60초)가 옛 manifest를 주지 못하게 한다
    if seen != manifest['runUtc']:
        raise RuntimeError(f"공개 manifest의 회차({seen!r})가 올린 회차({manifest['runUtc']})와 다릅니다")


def _is_newer(published, run_utc, now):
    """공개 manifest의 회차가 이 묶음보다 새 것인가. 읽을 수 없거나 미래인 값은 믿지 않는다(새 회차로 덮어써서 고친다)."""
    try:
        when = _cycle_time(published)
    except (TypeError, ValueError):
        return False
    return _cycle_time(run_utc) < when <= now


def publish(cfg, pack, fetch=http, runner=subprocess.run, now=None):
    """묶음 검사, 이미 올렸거나 더 새 회차가 올라가 있으면 종료, 조각 업로드, 공개 주소로 조각 확인, manifest 업로드,
    공개 주소로 manifest 확인. 새로 올린 runUtc(없으면 None).

    manifest는 앱이 곧바로 읽으므로 조각이 공개 주소로 온전히 보이는 것을 확인한 뒤에만 올린다.
    build와 upload 사이에는 틈이 있고 upload만 다시 실행할 수도 있다. 그래서 오래된 묶음이 더 새 공개 회차를 덮어쓰지
    않게 하고, 미래 회차는 받지 않는다(받으면 그 값이 앞으로의 모든 회차를 '낡은 것'으로 만들어 막는다).
    """
    started = time.monotonic()
    now = now or datetime.now(timezone.utc)
    pack = Path(pack)
    manifest = load_pack(pack)  # R2·공개 주소에 닿기 전에 먼저
    run_utc = manifest['runUtc']
    if _cycle_time(run_utc) > now:
        raise RuntimeError(f'묶음 회차({run_utc})가 지금({now:%Y-%m-%dT%H:%MZ})보다 미래입니다')
    published = published_run(cfg, fetch)
    if published == run_utc:
        print(f'이미 올린 회차입니다: {run_utc}')
        return None
    if _is_newer(published, run_utc, now):
        print(f'공개 manifest의 회차({published!r})가 묶음 회차({run_utc})보다 새 것이라 올리지 않습니다')
        return None
    print(f'새 회차를 올립니다: {run_utc}')
    count, size = upload_chunks(pack, manifest, cfg, runner)
    verify_chunk(manifest, cfg, fetch)  # 이게 실패하면 manifest는 올라가지 않아 앱이 보던 옛 회차가 그대로 남는다
    size += upload_manifest(pack, cfg, runner)
    verify_manifest(manifest, cfg, fetch)
    print(f'올림 완료: {run_utc} 객체 {count + 1}개 {size:,}바이트 {time.monotonic() - started:.0f}초')
    return run_utc


def main(argv=None):
    parser = argparse.ArgumentParser(description='build 잡이 만든 묶음을 검사해 R2에 올린다.')
    parser.add_argument('pack', type=Path, help='manifest.json과 조각 파일이 든 폴더')
    args = parser.parse_args(argv)
    cfg = config(os.environ)
    if not shutil.which('aws'):
        raise SystemExit('aws CLI를 찾을 수 없습니다')
    publish(cfg, args.pack)


if __name__ == '__main__':
    main()
