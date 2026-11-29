"""publish_pack 검증: 설정, 묶음 검사, 업로드 순서와 실패 처리, 공개 주소 대조, 표준 라이브러리만 쓰는지를 네트워크 없이 확인한다."""
import ast
import contextlib
import copy
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from http.client import IncompleteRead
from pathlib import Path
from unittest.mock import MagicMock, call, patch
from urllib.error import HTTPError, URLError

import publish_pack as pp
from globe_fakes import (CFG, ENDPOINT, MANIFEST_KEY, MANIFEST_URL, OLD_MANIFEST, PUBLIC, RUN, RUN_DIR, RUN_UTC,
                         UPLOAD_NOW, FakeAws, FakeWeb, fake_build, flag, write_manifest)


class ConfigTest(unittest.TestCase):
    """설정 읽기. 값은 출력하지 않고 빠진 이름만 알린다."""

    def test_config_reports_only_missing_names(self):
        with self.assertRaises(SystemExit) as caught:
            pp.config({'R2_ACCESS_KEY_ID': 'kid-111'})
        message = str(caught.exception)
        self.assertIn('R2_SECRET_ACCESS_KEY', message)
        self.assertIn('GLOBE_PUBLIC_BASE_URL', message)
        self.assertNotIn('kid-111', message)

    def test_config_requires_https_and_applies_defaults(self):
        base = {'R2_ACCESS_KEY_ID': 'a', 'R2_SECRET_ACCESS_KEY': 'b', 'R2_ENDPOINT': ENDPOINT,
                'GLOBE_PUBLIC_BASE_URL': PUBLIC}
        with self.assertRaises(SystemExit):
            pp.config({**base, 'GLOBE_PUBLIC_BASE_URL': 'http://insecure.test'})
        with self.assertRaises(SystemExit):
            pp.config({**base, 'R2_ENDPOINT': 'acct123.r2.cloudflarestorage.com'})
        config = pp.config({**base, 'R2_BUCKET': '', 'R2_PREFIX': ''})  # 빈 값은 기본값
        self.assertEqual((config['bucket'], config['prefix'], config['public']),
                         ('weatherchart-globe', 'globe/v1', PUBLIC))
        self.assertEqual(pp.config({**base, 'R2_PREFIX': '/a/b/'})['prefix'], 'a/b')

    def test_config_trims_pasted_whitespace(self):
        config = pp.config({'R2_ACCESS_KEY_ID': ' kid-111\n', 'R2_SECRET_ACCESS_KEY': 'sec-222\r\n',
                            'R2_ENDPOINT': f' {ENDPOINT}\n', 'GLOBE_PUBLIC_BASE_URL': f'{PUBLIC}/ \n'})
        self.assertEqual((config['key_id'], config['secret'], config['endpoint'], config['public']),
                         ('kid-111', 'sec-222', ENDPOINT, PUBLIC))
        with self.assertRaises(SystemExit):  # 공백뿐인 값은 없는 것과 같다
            pp.config({'R2_ACCESS_KEY_ID': ' ', 'R2_SECRET_ACCESS_KEY': 'b', 'R2_ENDPOINT': ENDPOINT,
                       'GLOBE_PUBLIC_BASE_URL': PUBLIC})

    def test_config_without_secrets_needs_only_the_public_address(self):
        # build 잡은 비밀이 없다. 공개 주소와 키 머리만으로 이미 올린 회차를 확인한다.
        config = pp.config({'GLOBE_PUBLIC_BASE_URL': PUBLIC + '/', 'R2_PREFIX': '/x/'}, secrets=False)
        self.assertEqual((config['public'], config['prefix']), (PUBLIC, 'x'))
        self.assertFalse(config['key_id'] or config['secret'] or config['endpoint'])
        with self.assertRaisesRegex(SystemExit, 'GLOBE_PUBLIC_BASE_URL') as caught:
            pp.config({}, secrets=False)
        self.assertNotIn('R2_ACCESS_KEY_ID', str(caught.exception))  # 비밀 이름을 요구하지 않는다
        with self.assertRaises(SystemExit):
            pp.config({'GLOBE_PUBLIC_BASE_URL': 'http://insecure.test'}, secrets=False)


class SmallPartsTest(unittest.TestCase):
    """공개 주소의 manifest 읽기, 비밀 가리기, HTTP 도우미."""

    def web_with(self, status, body=b''):
        web = FakeWeb()
        web.put(MANIFEST_URL, body, status=status)
        return web

    def test_published_run_values(self):
        self.assertIsNone(pp.published_run(CFG, FakeWeb()))  # 404는 처음이라는 뜻
        self.assertEqual(pp.published_run(CFG, self.web_with(200, OLD_MANIFEST)), '2026-11-28T12:00:00Z')
        self.assertIsNone(pp.published_run(CFG, self.web_with(200, b'not json')))
        self.assertIsNone(pp.published_run(CFG, self.web_with(200, b'[1]')))
        with self.assertRaises(RuntimeError):
            pp.published_run(CFG, self.web_with(500))

    def test_hide_removes_endpoint_host_and_keys(self):
        text = f'{ENDPOINT}/x acct123.r2.cloudflarestorage.com kid-111 sec-222 ok'
        self.assertEqual(pp.hide(text, CFG), '***/x *** *** *** ok')

    def test_http_returns_status_for_http_errors(self):
        error = HTTPError('https://x.test/a', 404, 'Not Found', {'X-Test': 'y'}, io.BytesIO(b'gone'))
        with patch('publish_pack.urlopen', side_effect=error) as opened:
            self.assertEqual(pp.http('https://x.test/a', 'HEAD'), (404, {'x-test': 'y'}, b'gone'))
        request = opened.call_args.args[0]
        self.assertEqual((request.get_method(), request.get_header('User-agent')), ('HEAD', 'globe-collector/1'))

    def test_http_returns_lowercase_headers_on_success(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        response.getheaders.return_value = [('Content-Encoding', 'gzip')]
        response.read.return_value = b'ok'
        with patch('publish_pack.urlopen', return_value=response):
            self.assertEqual(pp.http('https://x.test/a'), (200, {'content-encoding': 'gzip'}, b'ok'))


class PackCheckTest(unittest.TestCase):
    """build 잡이 넘긴 묶음은 믿지 않는다. 올리기 전에 목록과 실제 파일을 대조하고, R2 키가 될 이름을 거른다."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pack = fake_build(RUN, self.root)
        self.original = self.manifest()

    def manifest(self):
        return json.loads((self.pack / 'manifest.json').read_text(encoding='utf-8'))

    def edit(self, change):
        """원래 manifest에 change를 적용해 다시 쓴다(부분 시험마다 원본에서 시작하므로 되돌릴 필요가 없다)."""
        manifest = copy.deepcopy(self.original)
        change(manifest)
        write_manifest(self.pack / 'manifest.json', manifest)

    def first_chunk(self, manifest):
        return manifest['layers']['weather'][0]

    def assertRejected(self, pattern=''):
        return self.assertRaisesRegex(RuntimeError, pattern)

    def test_accepts_a_consistent_pack(self):
        self.assertEqual(pp.load_pack(self.pack)['runUtc'], RUN_UTC)

    def test_rejects_chunk_with_different_bytes_of_same_size(self):
        chunk = self.first_chunk(self.manifest())
        (self.pack / chunk['file']).write_bytes(b'x' * chunk['bytes'])
        with self.assertRejected('sha256'):
            pp.load_pack(self.pack)

    def test_rejects_chunk_with_different_size(self):
        chunk = self.first_chunk(self.manifest())
        (self.pack / chunk['file']).write_bytes(b'x' * (chunk['bytes'] + 1))
        with self.assertRejected('크기'):
            pp.load_pack(self.pack)

    def test_rejects_missing_chunk_file(self):
        (self.pack / self.first_chunk(self.manifest())['file']).unlink()
        with self.assertRejected('파일이 없'):
            pp.load_pack(self.pack)

    def test_rejects_file_the_manifest_does_not_list(self):
        for extra in ('payload.sh', 'weather-099.bin.gz'):
            with self.subTest(extra=extra):
                (self.pack / extra).write_bytes(b'x')
                with self.assertRejected('목록에 없는'):
                    pp.load_pack(self.pack)
                (self.pack / extra).unlink()
        (self.pack / 'sub').mkdir()
        with self.assertRejected('목록에 없는'):
            pp.load_pack(self.pack)

    def test_rejects_names_that_could_become_other_r2_keys(self):
        # 같은 이름의 실제 파일을 pack 바깥에 두어도(크기·sha256이 맞아도) 이름 규칙이 먼저 막아야 한다.
        chunk = self.first_chunk(self.manifest())
        data = (self.pack / chunk['file']).read_bytes()
        (self.root / 'outside.bin.gz').write_bytes(data)
        for bad in ('../outside.bin.gz', '..\\outside.bin.gz', '/outside.bin.gz', 'sub/weather-000.bin.gz',
                    'weather-000.bin.gz/../x', 'manifest.json', 'WEATHER-000.bin.gz', 'weather-0.bin.gz',
                    'weather-000.bin', 'weather-003.bin.gz', 'weather-000.bin.gz\n::error::x', ''):
            with self.subTest(name=bad):
                self.edit(lambda m, bad=bad: self.first_chunk(m).update(file=bad))
                with self.assertRejected('이름'):
                    pp.load_pack(self.pack)

    def test_rejects_duplicate_chunk(self):
        self.edit(lambda m: m['layers']['weather'].append(dict(self.first_chunk(m))))
        with self.assertRejected('겹'):
            pp.load_pack(self.pack)

    def test_rejects_run_utc_that_is_not_a_plain_six_hour_cycle(self):
        for bad in ('2026-11-29T03:00:00Z', '2026-11-29T00:00:00+00:00', '2026-11-29T00:00:00Z/../..',
                    '2026-11-29T00:00:00Z\n', '20261129', 'x', 20261129, None,
                    '２０２６-１１-２９T00:00:00Z',  # 전각 숫자: \d는 받지만 R2 키가 ASCII 밖으로 나간다
                    '２０２６-11-29T00:00:00Z',  # 연도만 전각: strptime도 받으므로 정규식만이 막는다
                    '2026-99-99T00:00:00Z', '2026-02-30T00:00:00Z'):  # 모양은 맞지만 달력에 없는 날짜
            with self.subTest(run_utc=bad):
                self.edit(lambda m, bad=bad: m.update(runUtc=bad))
                with self.assertRejected('runUtc'):
                    pp.load_pack(self.pack)

    def test_rejects_fields_the_producer_never_writes(self):
        def top(manifest):
            manifest['downloadFrom'] = 'https://evil.example'

        def chunk(manifest):
            self.first_chunk(manifest)['url'] = 'https://evil.example'

        def missing(manifest):
            del self.first_chunk(manifest)['rawBytes']

        for name, change in (('최상위', top), ('조각', chunk), ('빠짐', missing)):
            with self.subTest(change=name):
                self.edit(change)
                with self.assertRejected('항목'):
                    pp.load_pack(self.pack)

    def test_rejects_other_version_or_source(self):
        for field, value in (('version', 2), ('version', True), ('source', 'somewhere else')):
            with self.subTest(field=field, value=value):
                self.edit(lambda m, field=field, value=value: m.update({field: value}))
                with self.assertRejected('version'):
                    pp.load_pack(self.pack)

    def test_rejects_values_of_the_wrong_kind(self):
        # 값마다 어느 검사가 막는지까지 확인한다(나중 검사가 같은 오류를 내서 이 검사가 빠져도 통과하는 일을 막는다).
        for field, value, pattern in (
                ('bytes', True, '조각 값'), ('bytes', '5', '조각 값'), ('bytes', -1, '조각 값'), ('bytes', 1.5, '조각 값'),
                ('rawBytes', None, '조각 값'), ('rawBytes', True, '조각 값'), ('rawBytes', -1, '조각 값'),
                ('leadHour', 0.0, '이름'), ('leadHour', True, '이름'), ('leadHour', 1000, '이름'),
                ('sha256', 'A' * 64, '조각 값'), ('sha256', 'a' * 63, '조각 값'), ('sha256', 7, '조각 값')):
            with self.subTest(field=field, value=value):
                self.edit(lambda m, field=field, value=value: self.first_chunk(m).update({field: value}))
                with self.assertRejected(pattern):
                    pp.load_pack(self.pack)

    def test_rejects_empty_layers(self):
        for layers in ({}, {'weather': []}, {'Weather': [{}]}, {'weather': 'x'}, []):
            with self.subTest(layers=layers):
                self.edit(lambda m, layers=layers: m.update(layers=layers))
                with self.assertRaises(RuntimeError):
                    pp.load_pack(self.pack)

    def test_rejects_layer_names_that_only_start_like_a_valid_one(self):
        # 앞부분만 맞는 이름(weather.x, 끝에 줄바꿈)이 통과하면 조각 이름·R2 키에 그 글자가 섞인다.
        for bad in ('weather.x', 'weather\n', 'weather x', 'weather-x', '1weather', 'Weather', '', 'ｗeather'):
            with self.subTest(layer=bad):
                self.edit(lambda m, bad=bad: m['layers'].update({bad: m['layers'].pop('weather')}))
                with self.assertRejected('레이어'):
                    pp.load_pack(self.pack)

    def test_rejects_manifest_text_that_is_not_what_the_producer_writes(self):
        # 중복 키(파이썬은 나중 값을 쓰지만 다른 파서는 앞의 값을 쓸 수 있다)·다른 공백·이스케이프는 올라가는 글과
        # 검사한 값이 갈라지게 한다. 같은 값이라도 split_globe_pack이 쓰는 글과 다르면 받지 않는다.
        manifest = self.original
        canonical = json.dumps(manifest, ensure_ascii=False, indent=2) + '\n'
        variants = {
            '중복 키': canonical.replace('  "version": 1,\n', '  "version": 1,\n  "version": 1,\n', 1),
            '공백 없는 한 줄': json.dumps(manifest),
            '들여쓰기 4칸': json.dumps(manifest, ensure_ascii=False, indent=4) + '\n',
            '끝 줄바꿈 없음': canonical.rstrip('\n'),
            '이스케이프': canonical.replace('"weather"', '"\\u0077eather"', 1),
            '뒤에 공백': canonical + ' ',
        }
        for name, text in variants.items():
            with self.subTest(variant=name):
                self.assertNotEqual(text, canonical)
                (self.pack / 'manifest.json').write_text(text, encoding='utf-8')
                with self.assertRejected('형식'):
                    pp.load_pack(self.pack)
        (self.pack / 'manifest.json').write_bytes(canonical.replace('\n', '\r\n').encode('utf-8'))  # 줄 끝만 다른 것은 윈도우에서 만든 묶음
        self.assertEqual(pp.load_pack(self.pack)['runUtc'], RUN_UTC)

    def test_rejects_deeply_nested_manifest_without_crashing(self):
        (self.pack / 'manifest.json').write_bytes(b'[' * 100_000 + b']' * 100_000)
        with self.assertRejected('manifest.json을 읽을 수 없'):
            pp.load_pack(self.pack)

    def test_rejects_pack_larger_than_any_real_one(self):
        with patch('publish_pack.MAX_CHUNKS', 3), self.assertRejected('조각이 너무 많'):
            pp.load_pack(self.pack)  # 가짜 묶음은 조각 4개
        with patch('publish_pack.MAX_PACK_BYTES', 10), self.assertRejected('너무 큽'):
            pp.load_pack(self.pack)

    def test_rejects_unreadable_manifest(self):
        manifest = self.pack / 'manifest.json'
        for body in (b'not json', b'[1]', b'"x"', b'\xff\xfe', b''):
            with self.subTest(body=body):
                manifest.write_bytes(body)
                with self.assertRaises(RuntimeError):
                    pp.load_pack(self.pack)
        manifest.unlink()
        with self.assertRejected('manifest.json'):
            pp.load_pack(self.pack)

    def test_rejects_oversized_manifest(self):
        with patch('publish_pack.MAX_MANIFEST_BYTES', 10), self.assertRejected('manifest.json'):
            pp.load_pack(self.pack)

    def test_rejects_symbolic_links(self):
        chunk = self.first_chunk(self.manifest())
        real = self.root / 'real.bin.gz'
        real.write_bytes((self.pack / chunk['file']).read_bytes())  # 크기·sha256이 같은 파일을 가리킨다
        (self.pack / chunk['file']).unlink()
        try:
            (self.pack / chunk['file']).symlink_to(real)
        except (OSError, NotImplementedError):
            self.skipTest('이 환경에서는 심볼릭 링크를 만들 수 없습니다')
        with self.assertRejected('파일이 없'):
            pp.load_pack(self.pack)

    def test_rejects_symbolic_link_as_manifest(self):
        real = self.root / 'real-manifest.json'
        real.write_bytes((self.pack / 'manifest.json').read_bytes())  # 내용이 완전히 같은 manifest를 가리킨다
        (self.pack / 'manifest.json').unlink()
        try:
            (self.pack / 'manifest.json').symlink_to(real)
        except (OSError, NotImplementedError):
            self.skipTest('이 환경에서는 심볼릭 링크를 만들 수 없습니다')
        with self.assertRejected('manifest.json'):
            pp.load_pack(self.pack)

    def test_error_text_cannot_inject_workflow_commands(self):
        # 이름은 build 잡이 정한 값이다. 줄바꿈이 로그에 그대로 찍히면 ::error:: 같은 명령 줄이 만들어진다.
        # 공격자 글이 오류 글까지 닿는 세 길(레이어 이름, 조각 이름, 목록에 없는 파일 이름)을 모두 확인한다.
        attack = 'x\n::add-mask::y'
        self.edit(lambda m: self.first_chunk(m).update(file=attack))
        self.assertNoNewline('조각 이름')
        self.edit(lambda m: m['layers'].update({attack: m['layers'].pop('weather')}))
        self.assertNoNewline('레이어')
        write_manifest(self.pack / 'manifest.json', self.original)
        # 줄바꿈이 든 이름의 파일은 윈도우에서 만들 수 없으므로 폴더 목록에 가짜 항목을 끼워 넣는다.
        listed = list(self.pack.iterdir()) + [Path(attack)]
        with patch.object(Path, 'iterdir', return_value=iter(listed)):
            self.assertNoNewline('목록에 없는')

    def assertNoNewline(self, label):
        with self.assertRaises(RuntimeError) as caught:
            pp.load_pack(self.pack)
        self.assertIn(label, str(caught.exception))
        self.assertNotIn('\n', str(caught.exception), label)

    def test_lists_at_most_ten_unlisted_files(self):
        for number in range(30):
            (self.pack / f'junk-{number:02}.txt').write_bytes(b'x')
        with self.assertRaises(RuntimeError) as caught:
            pp.load_pack(self.pack)
        self.assertIn('30개', str(caught.exception))
        self.assertLess(len(str(caught.exception)), 400)

    def test_limits_stay_small_but_fit_the_real_pack(self):
        # 시험에서는 패치한 값으로 상한 동작을 보므로, 진짜 상한이 느슨해지지 않았는지는 여기서 본다.
        # 실제 묶음: 조각 43개, 약 5.7 MB, manifest 수 KB.
        self.assertTrue(43 <= pp.MAX_CHUNKS <= 200)
        self.assertTrue(6 * 2**20 <= pp.MAX_PACK_BYTES <= 100 * 2**20)
        self.assertTrue(16 * 2**10 <= pp.MAX_MANIFEST_BYTES <= 256 * 2**10)


class PublishTest(unittest.TestCase):
    """묶음 하나를 가짜 R2·가짜 공개 주소로 끝까지 올린다."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pack = fake_build(RUN, Path(tmp.name))
        self.web = FakeWeb()
        self.aws = FakeAws(self.web)
        patcher = patch('publish_pack.time.sleep')
        self.sleep = patcher.start()
        self.addCleanup(patcher.stop)

    def publish(self, aws=None, now=UPLOAD_NOW, fetch=None):
        """now는 upload 잡이 도는 시각(진짜 시계에 기대지 않는다). 찍힌 글은 self.output에 남는다."""
        self.output = io.StringIO()
        with contextlib.redirect_stdout(self.output):
            return pp.publish(CFG, self.pack, fetch=fetch or self.web, runner=aws or self.aws, now=now)

    def chunk_check_fetch(self, *outcomes):
        """공개 조각 확인(조각 주소에 ?t=가 붙은 요청)의 처음 몇 번을 outcomes(HTTP 상태 숫자 또는 예외)로 실패시키는 fetch.

        그다음 요청과 다른 주소는 가짜 공개 주소(self.web)가 답한다. 조각 확인 횟수는 self.chunk_checks에 센다.
        """
        queue, self.chunk_checks = list(outcomes), 0

        def fetch(url, method='GET'):
            if '.bin.gz?t=' in url:
                self.chunk_checks += 1
                if queue:
                    outcome = queue.pop(0)
                    if isinstance(outcome, BaseException):
                        raise outcome
                    return outcome, {}, b''
            return self.web(url, method)

        return fetch

    def test_uploads_chunks_first_manifest_last_with_exact_keys(self):
        self.assertEqual(self.publish(), RUN_UTC)
        self.assertEqual([u['key'] for u in self.aws.uploads], [
            f'{RUN_DIR}/weather-000.bin.gz', f'{RUN_DIR}/weather-003.bin.gz',
            f'{RUN_DIR}/temperature_pressure-000.bin.gz', f'{RUN_DIR}/temperature_pressure-003.bin.gz',
            MANIFEST_KEY])

    def test_commands_carry_headers_and_never_secrets_on_command_line(self):
        self.publish()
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
        self.assertEqual(len(self.aws.envs), 5)  # 조각 4개와 manifest. 올릴 때마다 환경을 새로 만드므로 전부 본다
        for env in self.aws.envs:
            self.assertEqual((env['AWS_ACCESS_KEY_ID'], env['AWS_SECRET_ACCESS_KEY'], env['AWS_DEFAULT_REGION'],
                              env['AWS_REQUEST_CHECKSUM_CALCULATION']),
                             ('kid-111', 'sec-222', 'auto', 'when_required'))

    def test_finish_line_counts_every_object_and_byte(self):
        # README가 이 줄의 객체 수·바이트를 보라고 한다(조각 4개와 manifest).
        self.publish()
        total = sum(entry.stat().st_size for entry in self.pack.iterdir())
        self.assertIn(f'올림 완료: {RUN_UTC} 객체 5개 {total:,}바이트', self.output.getvalue())

    def test_chunk_is_checked_on_the_public_address_before_the_manifest_goes_up(self):
        # manifest가 공개되면 앱이 곧바로 읽는다. 조각이 공개 주소로 온전히 보이는지 먼저 확인하고 그다음에 올린다.
        events = []

        def web(url, method='GET'):
            events.append(('공개', url.split('?')[0]))
            return self.web(url, method)

        def aws(command, **kwargs):
            events.append(('올림', command[4].split('/', 3)[3]))
            return self.aws(command, **kwargs)

        with contextlib.redirect_stdout(io.StringIO()):
            pp.publish(CFG, self.pack, fetch=web, runner=aws, now=UPLOAD_NOW)
        names = ('weather-000.bin.gz', 'weather-003.bin.gz', 'temperature_pressure-000.bin.gz',
                 'temperature_pressure-003.bin.gz')
        self.assertEqual(events, [
            ('공개', MANIFEST_URL),  # 이미 올린 회차인지
            *[('올림', f'{RUN_DIR}/{name}') for name in names],
            ('공개', f'{PUBLIC}/{RUN_DIR}/weather-000.bin.gz'),  # 조각이 공개 주소로 온전히 보이는지
            ('올림', MANIFEST_KEY),
            ('공개', MANIFEST_URL)])  # 올린 manifest가 공개 주소에 보이는지

    def test_public_check_bypasses_edge_cache(self):
        self.publish()
        checks = [url for _, url in self.web.calls if '?t=' in url]
        self.assertEqual(len(checks), 2)
        self.assertIn(f'{RUN_DIR}/weather-000.bin.gz', checks[0])
        self.assertTrue(checks[1].startswith(MANIFEST_URL))

    def test_skips_when_run_already_published(self):
        self.web.put(MANIFEST_URL, f'{{"runUtc": "{RUN_UTC}"}}'.encode())
        self.assertIsNone(self.publish())
        self.assertEqual(self.aws.uploads, [])

    def test_publishes_when_published_run_is_older(self):
        self.web.put(MANIFEST_URL, OLD_MANIFEST)
        self.assertEqual(self.publish(), RUN_UTC)
        self.assertEqual(self.aws.uploads[-1]['key'], MANIFEST_KEY)

    def test_does_not_roll_back_to_an_older_run(self):
        # build와 upload 사이에는 틈이 있다. 실패한 upload 잡만 나중에 다시 돌리면 오래된 묶음이
        # 그사이 올라간 더 새 회차를 덮어쓸 수 있다.
        newer = b'{"runUtc": "2026-11-29T12:00:00Z"}'
        self.web.put(MANIFEST_URL, newer)
        later = datetime(2026, 11, 29, 18, 30, tzinfo=timezone.utc)
        self.assertIsNone(self.publish(now=later))
        self.assertEqual(self.aws.attempts, {})
        self.assertEqual(self.web.objects[MANIFEST_URL][2], newer)
        self.assertIn('새 것', self.output.getvalue())

    def test_overwrites_a_published_run_it_cannot_trust(self):
        # 읽을 수 없거나 미래인 회차를 '더 새 것'으로 믿으면 그 값이 앞으로의 모든 회차를 막는다. 새 회차로 덮어써서 고친다.
        for body in (b'{"runUtc": "2099-01-01T00:00:00Z"}', b'{"runUtc": "garbage"}', b'{"runUtc": 12345}',
                     b'{"runUtc": "2026-11-29T00:00:00+00:00"}'):
            with self.subTest(body=body):
                self.web.put(MANIFEST_URL, body)
                aws = FakeAws(self.web)
                self.assertEqual(self.publish(aws), RUN_UTC)
                self.assertEqual(aws.uploads[-1]['key'], MANIFEST_KEY)

    def test_refuses_a_pack_from_the_future(self):
        # 앞선 시각의 회차를 올리면 그 값이 이후 모든 정상 회차를 '낡은 것'으로 만들어 막는다.
        with self.assertRaisesRegex(RuntimeError, '미래'):
            self.publish(now=datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc))
        self.assertEqual((self.aws.attempts, self.web.calls), ({}, []))
        self.assertEqual(self.publish(now=datetime(2026, 11, 29, 0, 0, tzinfo=timezone.utc)), RUN_UTC)  # 같은 시각은 허용

    def test_waits_longer_before_each_retry_and_not_after_the_last(self):
        aws = FakeAws(self.web, fail={f'{RUN_DIR}/weather-000.bin.gz'})
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(RuntimeError):
            self.publish(aws)
        self.assertEqual(self.sleep.mock_calls, [call(2), call(4)])

    def test_chunk_failure_stops_before_manifest_and_keeps_old_manifest(self):
        self.web.put(MANIFEST_URL, OLD_MANIFEST)
        bad = f'{RUN_DIR}/temperature_pressure-000.bin.gz'
        aws, errors = FakeAws(self.web, fail={bad}), io.StringIO()
        with contextlib.redirect_stderr(errors), self.assertRaises(RuntimeError):
            self.publish(aws)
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
            self.assertEqual(self.publish(aws), RUN_UTC)
        self.assertEqual(aws.attempts[flaky], 3)
        self.assertEqual(aws.uploads[-1]['key'], MANIFEST_KEY)

    def assert_manifest_untouched(self, aws):
        """manifest는 올리려 하지도 않았고, 앱이 보던 옛 manifest가 그대로다."""
        self.assertNotIn(MANIFEST_KEY, aws.attempts)
        self.assertEqual(self.web.objects[MANIFEST_URL][2], OLD_MANIFEST)

    def test_manifest_failure_keeps_old_manifest_after_three_tries(self):
        self.web.put(MANIFEST_URL, OLD_MANIFEST)
        aws = FakeAws(self.web, fail={MANIFEST_KEY})
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaisesRegex(RuntimeError, '업로드 실패'):
            self.publish(aws)
        self.assertEqual(aws.attempts[MANIFEST_KEY], 3)
        self.assertEqual(self.web.objects[MANIFEST_URL][2], OLD_MANIFEST)
        checks = [url for _, url in self.web.calls if '?t=' in url]
        self.assertEqual(len(checks), 1)  # 조각 확인까지만 했고, 올린 manifest를 확인하는 데까지 가지 않았다
        self.assertIn('weather-000.bin.gz', checks[0])

    def test_public_check_rejects_different_chunk_bytes(self):
        self.web.put(MANIFEST_URL, OLD_MANIFEST)
        aws = FakeAws(self.web, serve=lambda key, data: (200, {}, data if key == MANIFEST_KEY else b'tampered'))
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaisesRegex(RuntimeError, '공개 조각.*sha256'):
            self.publish(aws)
        self.assert_manifest_untouched(aws)

    def test_public_check_rejects_content_encoding(self):
        self.web.put(MANIFEST_URL, OLD_MANIFEST)
        aws = FakeAws(self.web, serve=lambda key, data: (200, {'content-encoding': 'gzip'}, data))
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaisesRegex(RuntimeError, '공개 조각.*Content-Encoding'):
            self.publish(aws)
        self.assert_manifest_untouched(aws)

    def test_public_check_rejects_chunk_the_public_address_cannot_serve(self):
        # r2.dev를 켜지 않았거나 공개 주소가 다른 버킷을 가리키면 조각이 안 보인다. 그 설정으로는 manifest를 공개하지 않는다.
        self.web.put(MANIFEST_URL, OLD_MANIFEST)
        aws = FakeAws(self.web, serve=lambda key, data: (404, {}, b'') if key != MANIFEST_KEY else (200, {}, data))
        with contextlib.redirect_stderr(io.StringIO()), \
                self.assertRaisesRegex(RuntimeError, r'HTTP 404.*manifest는 올리지 않았습니다'):
            self.publish(aws)
        self.assert_manifest_untouched(aws)

    def test_public_chunk_check_retries_transient_failures_then_publishes(self):
        # 이 확인이 관문이라 일시 오류(5xx·연결 실패)로 새 회차를 놓치면 안 된다. 조각 올리기처럼 3번까지, 2초·4초 쉬며 시도한다.
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            self.assertEqual(self.publish(fetch=self.chunk_check_fetch(503, URLError('temporary'))), RUN_UTC)
        self.assertEqual(self.chunk_checks, 3)
        self.assertEqual(self.sleep.mock_calls, [call(2), call(4)])
        self.assertEqual(self.aws.uploads[-1]['key'], MANIFEST_KEY)
        self.assertIn('공개 조각 확인 실패 1/3: weather-000.bin.gz (HTTP 503)', errors.getvalue())
        self.assertIn('공개 조각 확인 실패 2/3: weather-000.bin.gz (연결 실패(URLError))', errors.getvalue())

    def test_public_chunk_check_also_retries_a_truncated_download(self):
        # 받다 만 본문은 http.client의 예외이고 OSError가 아니다.
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.publish(fetch=self.chunk_check_fetch(IncompleteRead(b'part'))), RUN_UTC)
        self.assertEqual(self.chunk_checks, 2)

    def test_public_chunk_check_gives_up_after_three_tries_and_keeps_the_old_manifest(self):
        self.web.put(MANIFEST_URL, OLD_MANIFEST)
        hostile = OSError(f'boom\n::error::x {ENDPOINT} kid-111')  # 예외 글에는 줄바꿈과 계정 주소가 들어 있을 수 있다
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors), self.assertRaisesRegex(
                RuntimeError, r'연결 실패\(OSError\).*manifest는 올리지 않았습니다') as caught:
            self.publish(fetch=self.chunk_check_fetch(hostile, hostile, hostile))
        self.assertEqual(self.chunk_checks, 3)
        self.assertEqual(self.sleep.mock_calls, [call(2), call(4)])  # 마지막 실패 뒤에는 쉬지 않는다
        self.assert_manifest_untouched(self.aws)
        for text in (str(caught.exception), errors.getvalue()):  # 로그에는 예외 이름만 나온다
            for leaked in ('boom', '::error::', 'acct123', 'kid-111'):
                self.assertNotIn(leaked, text)

    def test_rerun_after_a_failed_public_check_publishes_the_same_pack(self):
        # README가 약속하는 복구: 공개 주소 설정을 고친 뒤 같은 묶음으로 upload 잡만 다시 돌리면 올라간다.
        self.web.put(MANIFEST_URL, OLD_MANIFEST)
        broken = FakeAws(self.web, serve=lambda key, data: (404, {}, b'') if key != MANIFEST_KEY else (200, {}, data))
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(RuntimeError):
            self.publish(broken)
        self.assert_manifest_untouched(broken)
        fixed = FakeAws(self.web)
        self.assertEqual(self.publish(fixed), RUN_UTC)
        self.assertEqual(fixed.uploads[-1]['key'], MANIFEST_KEY)
        self.assertEqual(self.web.objects[MANIFEST_URL][2], (self.pack / 'manifest.json').read_bytes())

    def test_public_check_error_cannot_inject_workflow_commands(self):
        # 공개 주소가 돌려준 값도 그대로 찍지 않는다(줄바꿈이 ::error:: 같은 로그 명령이 되지 않게).
        seen = b'{"runUtc": "x\\n::add-mask::y"}'
        aws = FakeAws(self.web, serve=lambda key, data: (200, {}, seen) if key == MANIFEST_KEY else (200, {}, data))
        with self.assertRaisesRegex(RuntimeError, '공개 manifest') as caught:
            self.publish(aws)
        self.assertNotIn('\n', str(caught.exception))

    def test_public_check_rejects_manifest_not_visible(self):
        aws = FakeAws(self.web, serve=lambda key, data: (404, {}, b'') if key == MANIFEST_KEY else (200, {}, data))
        with self.assertRaisesRegex(RuntimeError, '공개 manifest'):
            self.publish(aws)

    def test_invalid_pack_touches_neither_r2_nor_the_public_manifest(self):
        # 이 시험이 핵심이다: 대조가 업로드보다 먼저여야 오염된 묶음이 R2에 한 바이트도 닿지 않는다.
        self.web.put(MANIFEST_URL, OLD_MANIFEST)
        (self.pack / 'weather-003.bin.gz').write_bytes(b'tampered')
        with self.assertRaises(RuntimeError):
            self.publish()
        self.assertEqual(self.aws.attempts, {})
        self.assertEqual(self.web.objects[MANIFEST_URL][2], OLD_MANIFEST)
        self.assertEqual(self.web.calls, [])  # 공개 주소를 확인하기 전에 멈췄다


class MainTest(unittest.TestCase):
    """명령줄 진입점."""

    ENV = {'R2_ACCESS_KEY_ID': 'kid-111', 'R2_SECRET_ACCESS_KEY': 'sec-222', 'R2_ENDPOINT': ENDPOINT,
           'GLOBE_PUBLIC_BASE_URL': PUBLIC}

    def test_passes_config_and_pack_folder_to_publish(self):
        with patch.dict(os.environ, self.ENV), patch('publish_pack.shutil.which', return_value='/usr/bin/aws'), \
                patch('publish_pack.publish') as publish:
            pp.main(['somewhere'])
        cfg, pack = publish.call_args.args
        self.assertEqual((cfg['key_id'], cfg['bucket'], pack), ('kid-111', 'weatherchart-globe', Path('somewhere')))

    def test_stops_clearly_without_aws_cli(self):
        with patch.dict(os.environ, self.ENV), patch('publish_pack.shutil.which', return_value=None), \
                patch('publish_pack.publish') as publish, self.assertRaisesRegex(SystemExit, 'aws'):
            pp.main(['somewhere'])
        publish.assert_not_called()


class StdlibOnlyTest(unittest.TestCase):
    """R2 키를 쥔 코드는 PyPI 패키지도 형제 모듈도 불러오지 않는다(서드파티가 키를 읽는 길을 없앤다)."""

    def test_imports_are_standard_library_only(self):
        tree = ast.parse(Path(pp.__file__).read_text(encoding='utf-8'))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported |= {alias.name.split('.')[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom):
                imported.add('.' if node.level else (node.module or '').split('.')[0])
        self.assertTrue({'subprocess', 'hashlib', 'json'} <= imported)  # 검사가 실제로 import를 읽었다
        self.assertEqual(sorted(imported - set(sys.stdlib_module_names)), [])

    def test_starts_without_site_packages_or_sibling_modules(self):
        # -I는 환경 변수·사용자 site·스크립트 폴더를, -S는 설치된 패키지를 경로에서 뺀다(upload 잡의 실행 방식 + 더 엄격).
        # 그래도 import를 지나 설정 검사에서 멈춰야 한다.
        env = {k: v for k, v in os.environ.items() if not k.startswith(('R2_', 'GLOBE_'))}
        done = subprocess.run([sys.executable, '-I', '-S', pp.__file__, 'nowhere'],
                              capture_output=True, text=True, errors='replace', env=env)
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertIn('R2_ACCESS_KEY_ID', done.stderr)
        self.assertNotIn('ModuleNotFoundError', done.stderr)


if __name__ == '__main__':
    unittest.main()
