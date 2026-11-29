"""collect_latest 검증: 회차 선택, 중복 건너뛰기, 업로드 순서와 실패 처리, 키 철자를 네트워크 없이 확인한다."""
import contextlib
import hashlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch
from urllib.error import HTTPError

import collect_latest as cl
import finalize_globe_pack
import split_globe_pack
from build_weather_globe_sample import write_payload

NOAA = 'https://noaa-gfs-bdp-pds.s3.amazonaws.com'
PUBLIC = 'https://globe.example.test'
ENDPOINT = 'https://acct123.r2.cloudflarestorage.com'
CFG = cl.config({'R2_ACCESS_KEY_ID': 'kid-111', 'R2_SECRET_ACCESS_KEY': 'sec-222',
                 'R2_ENDPOINT': ENDPOINT, 'GLOBE_PUBLIC_BASE_URL': PUBLIC + '/'})
NOW = datetime(2026, 11, 29, 4, 37, tzinfo=timezone.utc)  # 04:37 UTC 예약 실행 시각
RUN = '2026112900'
RUN_UTC = '2026-11-29T00:00:00Z'  # 앱이 받는 형식이며 R2 회차 폴더 이름도 이 원문이다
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
    (pack / 'manifest.json').write_text(json.dumps(
        {'version': 1, 'source': 'NOAA GFS', 'runUtc': run_utc, 'layers': layers}), encoding='utf-8')
    return pack


class LatestRunTest(unittest.TestCase):
    """최근 4개 회차 중 두 해상도의 f024.idx가 모두 있는 가장 새 회차를 고른다."""

    def test_picks_newest_run_and_uses_exact_idx_url(self):
        web = FakeWeb(RUN, '2026112818')
        self.assertEqual(cl.latest_run(NOW, web), RUN)
        self.assertEqual(web.calls[0], ('HEAD', f'{NOAA}/gfs.20261129/00/atmos/gfs.t00z.pgrb2.1p00.f024.idx'))

    def test_skips_run_missing_one_resolution(self):
        web = FakeWeb('2026112818')
        web.put(idx(RUN, '1p00'), b'')  # 0p25는 아직 없다
        self.assertEqual(cl.latest_run(NOW, web), '2026112818')

    def test_forbidden_counts_as_missing_but_server_error_stops(self):
        web = FakeWeb('2026112818')
        web.put(idx(RUN, '1p00'), b'', status=403)
        self.assertEqual(cl.latest_run(NOW, web), '2026112818')
        web.put(idx(RUN, '1p00'), b'', status=503)
        with self.assertRaises(RuntimeError):
            cl.latest_run(NOW, web)

    def test_floors_to_six_hours(self):
        web = FakeWeb(RUN, '2026112906')
        self.assertEqual(cl.latest_run(datetime(2026, 11, 29, 5, 59, 59, tzinfo=timezone.utc), web), RUN)
        self.assertEqual(cl.latest_run(datetime(2026, 11, 29, 6, 0, 0, tzinfo=timezone.utc), web), '2026112906')

    def test_looks_back_only_four_runs(self):
        self.assertEqual(cl.latest_run(NOW, FakeWeb('2026112806')), '2026112806')  # 네 번째
        with self.assertRaises(RuntimeError):
            cl.latest_run(NOW, FakeWeb('2026112800'))  # 다섯 번째

    def test_converts_non_utc_clock(self):
        # 05:37 KST = 전날 20:37 UTC. 변환하지 않으면 날짜가 11-29로 읽혀 아직 없는 미래 회차(00Z)를 고른다.
        kst = timezone(timedelta(hours=9))
        web = FakeWeb(RUN, '2026112818')
        self.assertEqual(cl.latest_run(datetime(2026, 11, 29, 5, 37, tzinfo=kst), web), '2026112818')


class PublishedRunTest(unittest.TestCase):
    """공개 manifest의 runUtc를 읽는다. 404는 처음이라는 뜻이다."""

    def web_with(self, status, body=b''):
        web = FakeWeb()
        web.put(MANIFEST_URL, body, status=status)
        return web

    def test_values(self):
        self.assertIsNone(cl.published_run(CFG, FakeWeb()))
        self.assertEqual(cl.published_run(CFG, self.web_with(200, OLD_MANIFEST)), '2026-11-28T12:00:00Z')
        self.assertIsNone(cl.published_run(CFG, self.web_with(200, b'not json')))
        self.assertIsNone(cl.published_run(CFG, self.web_with(200, b'[1]')))
        with self.assertRaises(RuntimeError):
            cl.published_run(CFG, self.web_with(500))


class CollectTest(unittest.TestCase):
    """한 번의 수집 흐름을 가짜 NOAA·가짜 R2·가짜 공개 주소로 끝까지 돌린다."""

    def setUp(self):
        self.web = FakeWeb(RUN)
        self.aws = FakeAws(self.web)
        self.build = Mock(side_effect=fake_build)
        sleep = patch('collect_latest.time.sleep')
        sleep.start()
        self.addCleanup(sleep.stop)

    def collect(self, aws=None):
        with contextlib.redirect_stdout(io.StringIO()):
            return cl.collect(CFG, NOW, fetch=self.web, build=self.build, runner=aws or self.aws)

    def test_uploads_chunks_first_manifest_last_with_exact_keys(self):
        self.assertEqual(self.collect(), RUN_UTC)
        self.assertEqual([u['key'] for u in self.aws.uploads], [
            f'{RUN_DIR}/weather-000.bin.gz', f'{RUN_DIR}/weather-003.bin.gz',
            f'{RUN_DIR}/temperature_pressure-000.bin.gz', f'{RUN_DIR}/temperature_pressure-003.bin.gz',
            MANIFEST_KEY])

    def test_commands_carry_headers_and_never_secrets_on_command_line(self):
        self.collect()
        for upload in self.aws.uploads:
            command, is_manifest = upload['command'], upload['key'] == MANIFEST_KEY
            self.assertEqual(flag(command, '--cache-control'),
                             'public, max-age=60' if is_manifest else 'public, max-age=604800, immutable')
            self.assertEqual(flag(command, '--content-type'),
                             'application/json' if is_manifest else 'application/gzip')
            self.assertEqual(flag(command, '--endpoint-url'), ENDPOINT)
            self.assertNotIn('--content-encoding', command)
            self.assertTrue(command[4].startswith('s3://weatherchart-globe/'))
            self.assertNotIn('kid-111', ' '.join(command))
            self.assertNotIn('sec-222', ' '.join(command))
        env = self.aws.envs[0]
        self.assertEqual((env['AWS_ACCESS_KEY_ID'], env['AWS_SECRET_ACCESS_KEY'], env['AWS_DEFAULT_REGION'],
                          env['AWS_REQUEST_CHECKSUM_CALCULATION']),
                         ('kid-111', 'sec-222', 'auto', 'when_required'))

    def test_public_check_bypasses_edge_cache(self):
        self.collect()
        checks = [url for _, url in self.web.calls if '?t=' in url]
        self.assertEqual(len(checks), 2)
        self.assertTrue(checks[0].startswith(MANIFEST_URL))
        self.assertIn(f'{RUN_DIR}/weather-000.bin.gz', checks[1])

    def test_skips_when_run_already_published(self):
        self.web.put(MANIFEST_URL, f'{{"runUtc": "{RUN_UTC}"}}'.encode())
        self.assertIsNone(self.collect())
        self.assertEqual(self.build.call_count, 0)
        self.assertEqual(self.aws.uploads, [])

    def test_publishes_when_published_run_is_older(self):
        self.web.put(MANIFEST_URL, OLD_MANIFEST)
        self.assertEqual(self.collect(), RUN_UTC)
        self.assertEqual(self.aws.uploads[-1]['key'], MANIFEST_KEY)

    def test_chunk_failure_stops_before_manifest_and_keeps_old_manifest(self):
        self.web.put(MANIFEST_URL, OLD_MANIFEST)
        bad = f'{RUN_DIR}/temperature_pressure-000.bin.gz'
        aws, errors = FakeAws(self.web, fail={bad}), io.StringIO()
        with contextlib.redirect_stderr(errors), self.assertRaises(RuntimeError):
            self.collect(aws)
        self.assertEqual([u['key'] for u in aws.uploads],
                         [f'{RUN_DIR}/weather-000.bin.gz', f'{RUN_DIR}/weather-003.bin.gz'])
        self.assertEqual(aws.attempts[bad], 3)
        self.assertNotIn(MANIFEST_KEY, aws.attempts)  # 올리기를 시도조차 하지 않았다
        self.assertEqual(self.web.objects[MANIFEST_URL][2], OLD_MANIFEST)
        for secret in ('acct123', 'kid-111'):  # 공개 로그에 계정 주소·키가 남지 않는다
            self.assertNotIn(secret, errors.getvalue())

    def test_retries_transient_failure_then_finishes_with_manifest(self):
        flaky = f'{RUN_DIR}/weather-003.bin.gz'
        aws = FakeAws(self.web, flaky={flaky: 2})
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.collect(aws), RUN_UTC)
        self.assertEqual(aws.attempts[flaky], 3)
        self.assertEqual(aws.uploads[-1]['key'], MANIFEST_KEY)

    def test_public_check_rejects_different_chunk_bytes(self):
        aws = FakeAws(self.web, serve=lambda key, data: (200, {}, data if key == MANIFEST_KEY else b'tampered'))
        with self.assertRaisesRegex(RuntimeError, '공개 조각'):
            self.collect(aws)

    def test_public_check_rejects_content_encoding(self):
        aws = FakeAws(self.web, serve=lambda key, data: (200, {'content-encoding': 'gzip'}, data))
        with self.assertRaisesRegex(RuntimeError, '공개 조각'):
            self.collect(aws)

    def test_public_check_rejects_manifest_not_visible(self):
        aws = FakeAws(self.web, serve=lambda key, data: (404, {}, b'') if key == MANIFEST_KEY else (200, {}, data))
        with self.assertRaisesRegex(RuntimeError, '공개 manifest'):
            self.collect(aws)

    def test_rejects_pack_of_another_run_before_uploading(self):
        self.build = Mock(side_effect=lambda run, work: fake_build('2026112812', work))
        with self.assertRaisesRegex(RuntimeError, '묶음 회차'):
            self.collect()
        self.assertEqual(self.aws.uploads, [])

    def test_stops_when_no_recent_run_is_complete(self):
        self.web = FakeWeb()
        with self.assertRaises(RuntimeError):
            self.collect()
        self.assertEqual(self.build.call_count, 0)


class BuildPackTest(unittest.TestCase):
    """세 수집기와 split의 인자 규칙(--output이 폴더인지 파일인지)을 지킨다."""

    def test_commands_follow_collector_contract(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)

            def runner(command, check):
                self.assertTrue(check)
                calls.append(command)
                if len(calls) == 1:  # 빈 earth.jpg가 있어야 지구 그림을 다시 받지 않는다
                    self.assertEqual((work / 'S' / 'earth.jpg').stat().st_size, 0)
                if Path(command[1]).name == 'split_globe_pack.py':
                    self.assertFalse((work / 'P').exists())  # split은 기존 폴더를 덮어쓰지 않는다

            pack = cl.build_pack(RUN, work, runner)
            source = work / 'S'
            self.assertEqual(pack, work / 'P')
        self.assertEqual([Path(c[1]).name for c in calls], [
            'build_weather_globe_sample.py', 'build_globe_temperature_pressure.py',
            'build_globe_east_asia_clouds.py', 'split_globe_pack.py'])
        self.assertTrue(all(c[0] == sys.executable and Path(c[1]).is_file() for c in calls))
        self.assertEqual(calls[0][2:], ['--run', RUN, '--output', str(source)])
        self.assertEqual(calls[1][2:], ['--run', RUN, '--output', str(source / 'temperature_pressure.bin')])
        self.assertEqual(calls[2][2:], ['--run', RUN, '--output', str(source / 'east_asia_clouds.bin')])
        self.assertEqual(calls[3][2:], [str(source), str(pack)])


class RealToolsTest(unittest.TestCase):
    """복사해 온 수집 도구와의 접점: 실제 split 산출물이 올라가고, 세 수집기가 --run·--output을 받는다."""

    def test_uploads_real_split_output(self):
        def build(run, work):  # 실제 크기의 가짜 격자를 실제 finalize·split에 통과시킨다
            source = work / 'S'
            source.mkdir()
            (source / 'manifest.json').write_text(json.dumps(
                {'version': 1, 'width': 360, 'height': 181, 'runUtc': RUN_UTC, 'leadHours': list(range(0, 25, 3))}),
                encoding='utf-8')
            for name, size in finalize_globe_pack.SIZES.items():
                write_payload(source / name, bytes(size), run)
            split_globe_pack.split(source, work / 'P')
            return work / 'P'

        web = FakeWeb(RUN)
        aws = FakeAws(web)
        with contextlib.redirect_stdout(io.StringIO()), patch('collect_latest.time.sleep'):
            self.assertEqual(cl.collect(CFG, NOW, fetch=web, build=build, runner=aws), RUN_UTC)
        keys = [u['key'] for u in aws.uploads]
        self.assertEqual(len(keys), 9 + 9 + 25 + 1)
        self.assertEqual(keys[-1], MANIFEST_KEY)
        self.assertTrue(all(key.startswith(f'{RUN_DIR}/') and key.endswith('.bin.gz') for key in keys[:-1]))
        for name in ('weather-024', 'temperature_pressure-024', 'east_asia_clouds-024'):
            self.assertIn(f'{RUN_DIR}/{name}.bin.gz', keys)

    def test_collectors_accept_run_and_output_arguments(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ('build_weather_globe_sample.py', 'build_globe_temperature_pressure.py',
                         'build_globe_east_asia_clouds.py'):
                # 06시 단위가 아닌 회차는 네트워크 전에 거절된다. 인자 오류라면 종료 코드가 2다.
                done = subprocess.run(
                    [sys.executable, str(cl.TOOL / name), '--run', '2026112903', '--output', str(Path(tmp) / 'x')],
                    capture_output=True, text=True, errors='replace')
                self.assertEqual(done.returncode, 1, (name, done.stderr))
                self.assertIn('ValueError', done.stderr)


class SmallPartsTest(unittest.TestCase):
    """설정 읽기, 비밀 가리기, HTTP 도우미."""

    def test_config_reports_only_missing_names(self):
        with self.assertRaises(SystemExit) as caught:
            cl.config({'R2_ACCESS_KEY_ID': 'kid-111'})
        message = str(caught.exception)
        self.assertIn('R2_SECRET_ACCESS_KEY', message)
        self.assertIn('GLOBE_PUBLIC_BASE_URL', message)
        self.assertNotIn('kid-111', message)

    def test_config_requires_https_and_applies_defaults(self):
        base = {'R2_ACCESS_KEY_ID': 'a', 'R2_SECRET_ACCESS_KEY': 'b', 'R2_ENDPOINT': ENDPOINT,
                'GLOBE_PUBLIC_BASE_URL': PUBLIC}
        with self.assertRaises(SystemExit):
            cl.config({**base, 'GLOBE_PUBLIC_BASE_URL': 'http://insecure.test'})
        with self.assertRaises(SystemExit):
            cl.config({**base, 'R2_ENDPOINT': 'acct123.r2.cloudflarestorage.com'})
        config = cl.config({**base, 'R2_BUCKET': '', 'R2_PREFIX': ''})  # 빈 값은 기본값
        self.assertEqual((config['bucket'], config['prefix'], config['public']),
                         ('weatherchart-globe', 'globe/v1', PUBLIC))
        self.assertEqual(cl.config({**base, 'R2_PREFIX': '/a/b/'})['prefix'], 'a/b')

    def test_config_trims_pasted_whitespace(self):
        config = cl.config({'R2_ACCESS_KEY_ID': ' kid-111\n', 'R2_SECRET_ACCESS_KEY': 'sec-222\r\n',
                            'R2_ENDPOINT': f' {ENDPOINT}\n', 'GLOBE_PUBLIC_BASE_URL': f'{PUBLIC}/ \n'})
        self.assertEqual((config['key_id'], config['secret'], config['endpoint'], config['public']),
                         ('kid-111', 'sec-222', ENDPOINT, PUBLIC))
        with self.assertRaises(SystemExit):  # 공백뿐인 값은 없는 것과 같다
            cl.config({'R2_ACCESS_KEY_ID': ' ', 'R2_SECRET_ACCESS_KEY': 'b', 'R2_ENDPOINT': ENDPOINT,
                       'GLOBE_PUBLIC_BASE_URL': PUBLIC})

    def test_hide_removes_endpoint_host_and_keys(self):
        text = f'{ENDPOINT}/x acct123.r2.cloudflarestorage.com kid-111 sec-222 ok'
        self.assertEqual(cl.hide(text, CFG), '***/x *** *** *** ok')

    def test_http_returns_status_for_http_errors(self):
        error = HTTPError('https://x.test/a', 404, 'Not Found', {'X-Test': 'y'}, io.BytesIO(b'gone'))
        with patch('collect_latest.urlopen', side_effect=error) as opened:
            self.assertEqual(cl.http('https://x.test/a', 'HEAD'), (404, {'x-test': 'y'}, b'gone'))
        request = opened.call_args.args[0]
        self.assertEqual((request.get_method(), request.get_header('User-agent')), ('HEAD', 'globe-collector/1'))

    def test_http_returns_lowercase_headers_on_success(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        response.getheaders.return_value = [('Content-Encoding', 'gzip')]
        response.read.return_value = b'ok'
        with patch('collect_latest.urlopen', return_value=response):
            self.assertEqual(cl.http('https://x.test/a'), (200, {'content-encoding': 'gzip'}, b'ok'))


if __name__ == '__main__':
    unittest.main()
