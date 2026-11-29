"""collect_latest 검증(build 잡): 회차 선택, 중복 건너뛰기, 묶기 인자 규칙을 네트워크 없이 확인한다.

진짜 split 산출물이 업로더의 묶음 검사(publish_pack)를 통과하는지도 여기서 본다(진짜 도구가 필요한 시험이라 이 파일에 둔다).
"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import collect_latest as cl
import finalize_globe_pack
import publish_pack as pp
import split_globe_pack
from build_weather_globe_sample import write_payload
from globe_fakes import (CFG, MANIFEST_KEY, MANIFEST_URL, NOAA, OLD_MANIFEST, PUBLIC, RUN, RUN_DIR, RUN_UTC,
                         UPLOAD_NOW, FakeAws, FakeWeb, fake_build, idx)

NOW = datetime(2026, 11, 29, 4, 37, tzinfo=timezone.utc)  # 04:37 UTC 예약 실행 시각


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


class CollectTest(unittest.TestCase):
    """build 잡의 한 번을 가짜 NOAA·가짜 공개 주소로 끝까지 돌린다. 비밀 없는 설정만 쓰고 R2에는 닿지 않는다."""

    def setUp(self):
        self.cfg = pp.config({'GLOBE_PUBLIC_BASE_URL': PUBLIC}, secrets=False)
        self.web = FakeWeb(RUN)
        self.build = Mock(side_effect=fake_build)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)

    def collect(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return cl.collect(self.cfg, NOW, self.work, fetch=self.web, build=self.build)

    def test_builds_the_newest_run_and_returns_the_pack_folder(self):
        pack = self.collect()
        self.assertEqual(pack, self.work / 'P')
        self.assertEqual(json.loads((pack / 'manifest.json').read_text(encoding='utf-8'))['runUtc'], RUN_UTC)
        self.build.assert_called_once_with(RUN, self.work)

    def test_skips_when_run_already_published(self):
        self.web.put(MANIFEST_URL, f'{{"runUtc": "{RUN_UTC}"}}'.encode())
        self.assertIsNone(self.collect())
        self.assertEqual(self.build.call_count, 0)

    def test_builds_when_published_run_is_older(self):
        self.web.put(MANIFEST_URL, OLD_MANIFEST)
        self.assertEqual(self.collect(), self.work / 'P')

    def test_rejects_pack_of_another_run(self):
        self.build = Mock(side_effect=lambda run, work: fake_build('2026112812', work))
        with self.assertRaisesRegex(RuntimeError, '묶음 회차'):
            self.collect()

    def test_stops_when_no_recent_run_is_complete(self):
        self.web = FakeWeb()
        with self.assertRaises(RuntimeError):
            self.collect()
        self.assertEqual(self.build.call_count, 0)

    def test_only_reads_the_network(self):
        # 올리는 일은 upload 잡의 몫이다. build 쪽 요청은 읽기(HEAD·GET)뿐이다.
        self.collect()
        self.assertEqual({method for method, _ in self.web.calls}, {'HEAD', 'GET'})


class MainTest(unittest.TestCase):
    """명령줄 진입점: 설정은 환경 변수로 받고 결과는 GitHub Actions 단계 출력으로 알린다."""

    def run_main(self, pack, env=None):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'out.txt'
            env = {'GLOBE_PUBLIC_BASE_URL': PUBLIC, 'GITHUB_OUTPUT': str(output), **(env or {})}
            argv = ['collect_latest.py', str(Path(tmp) / 'work')]
            with patch.dict(os.environ, env), patch.object(sys, 'argv', argv), \
                    patch('collect_latest.collect', return_value=pack) as collect:
                cl.main()
                work_exists = Path(argv[1]).is_dir()
            return collect, output.read_text(encoding='utf-8'), work_exists

    def test_reports_publish_true_when_a_pack_was_built(self):
        collect, output, work_exists = self.run_main(Path('somewhere'))
        self.assertEqual(output, 'publish=true\n')
        cfg = collect.call_args.args[0]
        self.assertEqual((cfg['public'], cfg['prefix']), (PUBLIC, 'globe/v1'))
        self.assertTrue(work_exists)  # 작업 폴더가 없으면 만든다

    def test_reports_publish_false_when_nothing_to_upload(self):
        self.assertEqual(self.run_main(None)[1], 'publish=false\n')

    def test_needs_no_secrets_but_the_public_address(self):
        with patch.dict(os.environ, {'GLOBE_PUBLIC_BASE_URL': ''}), patch.object(sys, 'argv', ['c', 'w']), \
                self.assertRaisesRegex(SystemExit, 'GLOBE_PUBLIC_BASE_URL'):
            cl.main()

    def test_runs_without_a_step_output_file(self):
        with patch.dict(os.environ, {'GLOBE_PUBLIC_BASE_URL': PUBLIC}), tempfile.TemporaryDirectory() as tmp, \
                patch.object(sys, 'argv', ['c', tmp]), patch('collect_latest.collect', return_value=None):
            os.environ.pop('GITHUB_OUTPUT', None)  # 러너에서는 항상 있으므로 지우고 확인한다
            cl.main()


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
    """복사해 온 수집 도구와의 접점: 실제 split 산출물이 업로더 검사를 통과해 올라가고, 세 수집기가 --run·--output을 받는다."""

    def test_real_split_output_passes_the_upload_checks_and_uploads(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            source = work / 'S'
            source.mkdir()
            (source / 'manifest.json').write_text(json.dumps(
                {'version': 1, 'width': 360, 'height': 181, 'runUtc': RUN_UTC, 'leadHours': list(range(0, 25, 3))}),
                encoding='utf-8')
            for name, size in finalize_globe_pack.SIZES.items():  # 실제 크기의 가짜 격자를 실제 finalize·split에 통과시킨다
                write_payload(source / name, bytes(size), RUN)
            split_globe_pack.split(source, work / 'P')

            web = FakeWeb()
            aws = FakeAws(web)
            with contextlib.redirect_stdout(io.StringIO()), patch('publish_pack.time.sleep'):
                self.assertEqual(pp.publish(CFG, work / 'P', fetch=web, runner=aws, now=UPLOAD_NOW), RUN_UTC)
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


if __name__ == '__main__':
    unittest.main()
