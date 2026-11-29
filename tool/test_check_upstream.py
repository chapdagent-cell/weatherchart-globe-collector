"""check_upstream 검증: 앱 저장소 원본과 복사본 비교(같음·다름·없음·줄바꿈), 종료 코드, 실제 git 호출 모양을 확인한다."""
import contextlib
import io
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import check_upstream as cu

APP = Path('app-repo')  # 가짜 git은 디스크를 읽지 않는다


class FakeGit:
    """`git -C <앱> rev-parse|show ...` 호출 기록기. blobs는 {'ref:경로': 내용}, refs는 {ref: 짧은 해시}."""

    def __init__(self, blobs, refs=None):
        self.blobs, self.refs, self.commands = blobs, refs or {'main': 'abc1234'}, []

    def __call__(self, command, capture_output=False):
        self.commands.append(command)
        if command[3] == 'rev-parse':
            ref = command[-1].removesuffix('^{commit}')
            if ref not in self.refs:
                return SimpleNamespace(returncode=1, stdout=b'')
            return SimpleNamespace(returncode=0, stdout=self.refs[ref].encode() + b'\n')
        blob = self.blobs.get(command[4])
        return SimpleNamespace(returncode=0 if blob is not None else 128, stdout=b'' if blob is None else blob)


class CompareTest(unittest.TestCase):
    """복사본 하나하나를 앱 저장소 main의 원본과 견준다."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root, self.blobs = Path(tmp.name), {}
        for here, there in cu.COPIES.items():
            data = f'# {here}\n'.encode()
            (self.root / here).parent.mkdir(parents=True, exist_ok=True)
            (self.root / here).write_bytes(data)
            self.blobs[f'main:{there}'] = data
        self.git = FakeGit(self.blobs)

    def compare(self):
        return cu.compare(self.root, APP, 'main', self.git)

    def only_different(self, results):
        return {path: state for path, state in results.items() if state != '같음'}

    def test_identical_copies_are_all_the_same(self):
        results = self.compare()
        self.assertEqual(set(results), set(cu.COPIES))
        self.assertEqual(self.only_different(results), {})

    def test_reads_the_app_repo_with_git_show_of_the_ref(self):
        self.compare()
        self.assertEqual({tuple(c[:4]) for c in self.git.commands}, {('git', '-C', str(APP), 'show')})
        self.assertEqual({c[4] for c in self.git.commands}, set(self.blobs))

    def test_changed_copy_is_reported_as_different(self):
        (self.root / 'tool/split_globe_pack.py').write_bytes(b'# edited here\n')
        self.assertEqual(self.only_different(self.compare()), {'tool/split_globe_pack.py': '다름'})

    def test_changed_original_is_reported_as_different(self):
        self.blobs['main:tool/finalize_globe_pack.py'] = b'# the app moved on\n'
        self.assertEqual(self.only_different(self.compare()), {'tool/finalize_globe_pack.py': '다름'})

    def test_line_endings_alone_are_not_a_difference(self):
        # 윈도우 체크아웃은 CRLF일 수 있다. 내용이 같으면 같은 파일이다(어느 쪽이 CRLF여도).
        (self.root / 'tool/split_globe_pack.py').write_bytes(b'# tool/split_globe_pack.py\r\n')
        self.blobs['main:tool/finalize_globe_pack.py'] = b'# tool/finalize_globe_pack.py\r\n'
        self.assertEqual(self.only_different(self.compare()), {})

    def test_missing_original_is_reported(self):
        del self.blobs['main:tool/build_globe_east_asia_clouds.py']
        self.assertEqual(self.only_different(self.compare()), {'tool/build_globe_east_asia_clouds.py': '원본 없음'})

    def test_missing_copy_is_reported(self):
        (self.root / 'tool/test_globe_collector.py').unlink()
        self.assertEqual(self.only_different(self.compare()), {'tool/test_globe_collector.py': '복사본 없음'})

    def test_requirements_in_is_compared_with_the_apps_requirements_txt(self):
        # 앱의 원본 이름은 .txt다. 같은 이름(.in)의 가짜 원본이 있어도 속지 않는다.
        self.blobs['main:tool/requirements-globe.in'] = (self.root / 'tool/requirements-globe.in').read_bytes()
        self.blobs['main:tool/requirements-globe.txt'] = b'numpy==9.9.9\n'
        self.assertEqual(self.only_different(self.compare()), {'tool/requirements-globe.in': '다름'})


class MainTest(unittest.TestCase):
    """명령줄: 보고 내용, 종료 코드, 잘못된 앱 저장소·ref."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root, self.blobs = Path(tmp.name), {}
        for here, there in cu.COPIES.items():
            (self.root / here).parent.mkdir(parents=True, exist_ok=True)
            (self.root / here).write_bytes(b'same\n')
            self.blobs[f'main:{there}'] = b'same\n'
        self.git = FakeGit(self.blobs)

    def run_main(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cu.main([str(APP), *args], run=self.git, root=self.root)
        return code, out.getvalue()

    def test_all_same_exits_zero_and_names_the_app_commit(self):
        code, text = self.run_main()
        self.assertEqual(code, 0)
        self.assertIn('abc1234', text)
        self.assertNotIn('다름', text)

    def test_difference_exits_one_and_names_the_file(self):
        (self.root / 'tool/split_globe_pack.py').write_bytes(b'edited\n')
        code, text = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn('다름', text)
        self.assertIn('tool/split_globe_pack.py', text)

    def test_a_missing_original_also_fails(self):
        del self.blobs['main:tool/finalize_globe_pack.py']
        self.assertEqual(self.run_main()[0], 1)

    def test_compares_against_the_ref_asked_for(self):
        self.git.refs['release'] = 'def5678'
        self.blobs.update({key.replace('main:', 'release:'): b'older\n' for key in list(self.blobs)})
        code, text = self.run_main('--ref', 'release')
        self.assertEqual(code, 1)
        self.assertIn('def5678', text)

    def test_unknown_ref_stops_before_reading_any_file(self):
        with self.assertRaisesRegex(SystemExit, 'nope'):
            self.run_main('--ref', 'nope')
        self.assertEqual([c[3] for c in self.git.commands], ['rev-parse'])


class ListTest(unittest.TestCase):
    """복사본 목록이 실제 파일·README와 어긋나 점검이 헛돌지 않게 한다."""

    def test_the_six_copies_and_the_requirements_pin_are_listed(self):
        self.assertEqual(sorted(cu.COPIES), sorted(f'tool/{name}' for name in (
            'build_weather_globe_sample.py', 'build_globe_temperature_pressure.py', 'build_globe_east_asia_clouds.py',
            'split_globe_pack.py', 'finalize_globe_pack.py', 'test_globe_collector.py', 'requirements-globe.in')))
        self.assertEqual(cu.COPIES['tool/requirements-globe.in'], 'tool/requirements-globe.txt')

    def test_every_listed_copy_exists_here_and_is_in_the_readme(self):
        readme = (cu.ROOT / 'README.md').read_text(encoding='utf-8')
        for here in cu.COPIES:
            with self.subTest(here=here):
                self.assertTrue((cu.ROOT / here).is_file())
                self.assertIn(Path(here).name, readme)


@unittest.skipUnless(shutil.which('git'), 'git이 없습니다')
class RealGitTest(unittest.TestCase):
    """실제 git으로 임시 앱 저장소를 만들어 `git show <ref>:<경로>` 호출이 그대로 통하는지 본다."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)  # 윈도우에서 읽기 전용 git 객체 때문에
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.app, self.root = base / 'app', base / 'here'
        for here, there in cu.COPIES.items():
            for folder, path in ((self.app, there), (self.root, here)):
                (folder / path).parent.mkdir(parents=True, exist_ok=True)
                (folder / path).write_bytes(f'# {there}\n'.encode())
        self.git('init', '-q', '-b', 'main')
        self.git('add', '.')
        self.git('commit', '-q', '--no-verify', '-m', 'originals')

    def git(self, *args):
        # 사용자 설정(서명·훅·줄바꿈 변환)이 시험에 끼지 않게 필요한 값을 -c로 고정한다.
        subprocess.run(['git', '-C', str(self.app), '-c', 'user.name=t', '-c', 'user.email=t@example.test',
                        '-c', 'commit.gpgsign=false', '-c', f'core.hooksPath={self.app.parent / "no-hooks"}',
                        '-c', 'core.autocrlf=false', *args], check=True, capture_output=True)

    def test_same_files_and_a_changed_copy(self):
        self.assertEqual(set(cu.compare(self.root, self.app, 'main').values()), {'같음'})
        (self.root / 'tool/split_globe_pack.py').write_bytes(b'# edited\r\n')
        results = cu.compare(self.root, self.app, 'main')
        self.assertEqual({p: s for p, s in results.items() if s != '같음'}, {'tool/split_globe_pack.py': '다름'})

    def test_crlf_copy_of_the_same_text_is_the_same(self):
        (self.root / 'tool/split_globe_pack.py').write_bytes(b'# tool/split_globe_pack.py\r\n')
        self.assertEqual(set(cu.compare(self.root, self.app, 'main').values()), {'같음'})

    def test_main_reports_the_app_commit_and_rejects_unknown_ref(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cu.main([str(self.app)], root=self.root), 0)
        head = subprocess.run(['git', '-C', str(self.app), 'rev-parse', '--short', 'main'], check=True,
                              capture_output=True, text=True).stdout.strip()
        self.assertIn(head, out.getvalue())
        with self.assertRaisesRegex(SystemExit, 'nope'):
            cu.main([str(self.app), '--ref', 'nope'], root=self.root)

    def test_a_folder_that_does_not_exist_stops_clearly(self):
        with self.assertRaisesRegex(SystemExit, 'main'):
            cu.main([str(self.root.parent / 'missing')], root=self.root)


if __name__ == '__main__':
    unittest.main()
