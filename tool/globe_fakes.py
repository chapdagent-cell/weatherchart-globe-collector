"""시험이 함께 쓰는 가짜들: NOAA·공개 주소(FakeWeb), `aws s3 cp`(FakeAws), 조각 묶음(fake_build). 네트워크를 쓰지 않는다."""
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import publish_pack as pp

NOAA = 'https://noaa-gfs-bdp-pds.s3.amazonaws.com'
PUBLIC = 'https://globe.example.test'
ENDPOINT = 'https://acct123.r2.cloudflarestorage.com'
CFG = pp.config({'R2_ACCESS_KEY_ID': 'kid-111', 'R2_SECRET_ACCESS_KEY': 'sec-222',
                 'R2_ENDPOINT': ENDPOINT, 'GLOBE_PUBLIC_BASE_URL': PUBLIC + '/'})
RUN = '2026112900'
RUN_UTC = '2026-11-29T00:00:00Z'  # 앱이 받는 형식이며 R2 회차 폴더 이름도 이 원문이다
UPLOAD_NOW = datetime(2026, 11, 29, 5, 0, tzinfo=timezone.utc)  # upload 잡이 도는 시각(RUN 회차가 올라온 뒤)
RUN_DIR = f'globe/v1/runs/{RUN_UTC}'
MANIFEST_KEY = 'globe/v1/manifest.json'
MANIFEST_URL = f'{PUBLIC}/{MANIFEST_KEY}'
OLD_MANIFEST = b'{"runUtc": "2026-11-28T12:00:00Z"}'


def idx(run, resolution):
    """NOAA f024 색인 파일 주소."""
    return f'{NOAA}/gfs.{run[:8]}/{run[8:]}/atmos/gfs.t{run[8:]}z.pgrb2.{resolution}.f024.idx'


def flag(command, name):
    """명령 인자에서 `--이름 값`의 값."""
    return command[command.index(name) + 1]


class FakeWeb:
    """주소 -> (상태, 헤더, 본문) 표. 없는 주소는 404, ?쿼리는 무시하고 요청을 기록한다."""

    def __init__(self, *runs):
        self.objects, self.calls = {}, []
        for run in runs:
            for resolution in ('1p00', '0p25'):
                self.put(idx(run, resolution), b'')

    def put(self, url, body, status=200, headers=None):
        self.objects[url] = (status, headers or {}, body)

    def __call__(self, url, method='GET'):
        self.calls.append((method, url))
        return self.objects.get(url.split('?')[0], (404, {}, b''))


class FakeAws:
    """`aws s3 cp` 호출 기록기. 성공한 업로드는 공개 주소(web)에도 올라온 것처럼 등록한다."""

    def __init__(self, web, fail=(), flaky=None, serve=None):
        self.web = web
        self.fail = set(fail)  # 언제나 실패하는 키
        self.flaky = dict(flaky or {})  # 키 -> 처음 n번만 실패
        self.serve = serve or (lambda key, data: (200, {}, data))  # 공개 주소가 돌려줄 응답
        self.uploads, self.attempts, self.envs = [], {}, []

    def __call__(self, command, env=None, capture_output=False, text=False):
        key = command[4].split('/', 3)[3]  # s3://<bucket>/<key>
        self.attempts[key] = self.attempts.get(key, 0) + 1
        self.envs.append(env)
        if key in self.fail or self.attempts[key] <= self.flaky.get(key, 0):
            return SimpleNamespace(returncode=1, stderr=f'could not connect {ENDPOINT}/bucket/{key} as kid-111')
        self.uploads.append({'key': key, 'command': command})
        status, headers, body = self.serve(key, Path(command[3]).read_bytes())
        self.web.put(f'{PUBLIC}/{key}', body, status, headers)
        return SimpleNamespace(returncode=0, stderr='')


def write_manifest(path, manifest):
    """split_globe_pack이 manifest.json을 쓰는 방식 그대로(업로더는 이 글과 byte 단위로 같은 것만 받는다)."""
    Path(path).write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def fake_build(run, work):
    """split_globe_pack이 만드는 것과 같은 모양의 조각 폴더(레이어 2개, 조각 2개씩)."""
    pack = work / 'P'
    pack.mkdir()
    layers = {}
    for layer in ('weather', 'temperature_pressure'):
        layers[layer] = []
        for hour in (0, 3):
            name, data = f'{layer}-{hour:03}.bin.gz', f'{layer}:{hour}'.encode()
            (pack / name).write_bytes(data)
            layers[layer].append({'leadHour': hour, 'file': name, 'bytes': len(data), 'rawBytes': len(data),
                                  'sha256': hashlib.sha256(data).hexdigest()})
    run_utc = datetime.strptime(run, '%Y%m%d%H').strftime('%Y-%m-%dT%H:00:00Z')
    write_manifest(pack / 'manifest.json', {'version': 1, 'source': 'NOAA GFS', 'runUtc': run_utc, 'layers': layers})
    return pack
