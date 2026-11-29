"""잠금 파일 검증: 모든 패키지가 해시와 함께 고정돼 있고, 그 해시가 리눅스 x86_64 wheel의 것이며, 최상위 고정과 어긋나지 않는지 본다."""
import re
import unittest
from pathlib import Path

import lock_requirements as lr

TOOL = Path(__file__).resolve().parent
LOCK = (TOOL / 'requirements-globe.txt').read_text(encoding='utf-8')
TOP = (TOOL / 'requirements-globe.in').read_text(encoding='utf-8')
HASH_LINE = re.compile(r'    --hash=sha256:([0-9a-f]{64})')
LINUX_TAG = re.compile(r'manylinux(?:_2_(\d+)|(1|2010|2014))_x86_64')
LEGACY_GLIBC = {'1': 5, '2010': 12, '2014': 17}  # manylinux1·2010·2014가 뜻하는 glibc 2.N의 N


def parse_lock(text):
    """[(wheel 파일, 이름, 버전, [해시])]. 주석 한 줄(wheel) + `이름==버전 \\` + 해시 줄들 꼴이 아닌 줄은 ValueError."""
    entries, wheel = [], None
    for line in text.splitlines():
        if not line.strip():
            continue
        found = re.fullmatch(r'# (\S+\.whl)', line)
        header = re.fullmatch(r'([A-Za-z0-9][A-Za-z0-9._-]*)==([A-Za-z0-9.!+_-]+) \\', line)
        digest = HASH_LINE.fullmatch(line)
        if found:
            wheel = found.group(1)
        elif line.startswith('#'):
            continue  # 머리말 주석
        elif header and wheel:
            entries.append((wheel, header.group(1), header.group(2), []))
            wheel = None
        elif digest and entries and not wheel:
            entries[-1][3].append(digest.group(1))
        else:
            raise ValueError(f'잠금 파일에 올 수 없는 줄: {line!r}')
    return entries


class LockFileTest(unittest.TestCase):
    def setUp(self):
        self.entries = parse_lock(LOCK)

    def test_every_package_is_pinned_exactly_and_has_a_hash(self):
        names = [lr.canonical(name) for _, name, _, _ in self.entries]
        self.assertGreaterEqual(len(names), 9)
        self.assertEqual(len(names), len(set(names)))
        for _, name, _, hashes in self.entries:
            self.assertTrue(hashes, name)

    def test_nothing_but_pins_and_hashes_is_in_the_file(self):
        # parse_lock이 알 수 없는 줄(-r, -e, URL, >=, 색인 지정 등)을 거절한다. 거절하는지부터 확인한다.
        for bad in ('numpy>=2', '-r other.txt', '--index-url https://example.test', 'numpy @ https://example.test/x.whl'):
            with self.assertRaises(ValueError, msg=bad):
                parse_lock(f'# numpy-2.5.5-py3-none-any.whl\n{bad}\n')
        self.assertTrue(parse_lock(LOCK))

    def test_covers_every_top_level_pin_with_the_same_version(self):
        top = {}
        for line in TOP.splitlines():
            if line.strip() and not line.startswith('#'):
                match = re.fullmatch(r'([A-Za-z0-9._-]+)==([A-Za-z0-9.!+_-]+)', line.strip())
                self.assertTrue(match, f'최상위 고정은 이름==버전이어야 합니다: {line!r}')
                top[lr.canonical(match.group(1))] = match.group(2)
        self.assertEqual(sorted(top), ['eccodes', 'numpy', 'pillow'])
        locked = {lr.canonical(name): version for _, name, version, _ in self.entries}
        for name, version in top.items():
            self.assertEqual(locked.get(name), version, name)

    def test_hashes_belong_to_wheels_that_install_on_linux_x86_64_cpython_313(self):
        for wheel, name, version, _ in self.entries:
            with self.subTest(wheel=wheel):
                parts = wheel[:-len('.whl')].split('-')
                self.assertEqual((lr.canonical(parts[0]), parts[1]), (lr.canonical(name), version))
                python, abi, platform = parts[-3:]
                if (python, abi, platform) == ('py3', 'none', 'any'):
                    continue
                self.assertEqual((python, abi), ('cp313', 'cp313'))  # 자유 스레드(cp313t)·다른 파이썬은 받지 않는다
                glibc = []
                for tag in platform.split('.'):
                    match = LINUX_TAG.fullmatch(tag)
                    self.assertTrue(match, f'리눅스 x86_64 manylinux 태그가 아닙니다: {tag}')
                    glibc.append(int(match.group(1)) if match.group(1) else LEGACY_GLIBC[match.group(2)])
                self.assertLessEqual(min(glibc), 28)  # 머리말이 약속한 glibc 2.28 이상에서 설치된다

    def test_includes_the_linux_only_native_library_a_windows_resolution_would_miss(self):
        # pip download --platform을 윈도우에서 돌리면 환경 표식을 윈도우 기준으로 읽어 eccodeslib를 빠뜨린다.
        self.assertIn('eccodeslib', {lr.canonical(name) for _, name, _, _ in self.entries})

    def test_file_is_exactly_what_the_generator_writes(self):
        # 손으로 고친 흔적(순서·형식·주석)이 있으면 다시 만들어 보는 것과 달라진다.
        rows = [(name, version, wheel, hashes[0]) for wheel, name, version, hashes in self.entries]
        self.assertTrue(all(len(hashes) == 1 for _, _, _, hashes in self.entries))
        self.assertEqual(lr.render(rows), LOCK)


class GeneratorTest(unittest.TestCase):
    def test_canonical_name(self):
        self.assertEqual((lr.canonical('Pillow'), lr.canonical('Eccodes_Lib.x')), ('pillow', 'eccodes-lib-x'))

    def test_parse_pins_accepts_only_exact_pins(self):
        self.assertEqual(lr.parse_pins('# c\nnumpy==2.5.5\n\npillow==13.0.0\n'), [('numpy', '2.5.5'), ('pillow', '13.0.0')])
        for bad in ('numpy>=2', 'numpy==2.*', 'numpy', 'git+https://example.test/x.git', 'numpy==2 ; python_version>"3"'):
            with self.assertRaises(ValueError, msg=bad):
                lr.parse_pins(bad)

    def test_pick_wheel_matches_the_package_and_version_only(self):
        files = ['numpy-2.5.5-cp313-cp313-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl',
                 'numpy-2.5.50-cp313-cp313-manylinux_2_28_x86_64.whl', 'numpy_extra-2.5.5-py3-none-any.whl',
                 'Pillow-13.0.0-cp313-cp313-manylinux_2_28_x86_64.whl', 'notes.txt']
        self.assertEqual(lr.pick_wheel('numpy', '2.5.5', files), files[0])
        self.assertEqual(lr.pick_wheel('pillow', '13.0.0', files), files[3])
        for name, version in (('numpy', '9.9.9'), ('scipy', '1.0')):
            with self.assertRaises(ValueError):
                lr.pick_wheel(name, version, files)
        with self.assertRaises(ValueError):  # 한 패키지에 wheel이 둘이면 어느 것인지 정할 수 없다
            lr.pick_wheel('numpy', '2.5.5', files + ['numpy-2.5.5-py3-none-any.whl'])

    def test_render_sorts_by_name_and_round_trips(self):
        rows = [('Pillow', '13.0.0', 'pillow-13.0.0-cp313-cp313-manylinux_2_28_x86_64.whl', 'b' * 64),
                ('attrs', '26.1.0', 'attrs-26.1.0-py3-none-any.whl', 'a' * 64)]
        text = lr.render(rows)
        self.assertEqual([name for _, name, _, _ in parse_lock(text)], ['attrs', 'Pillow'])
        self.assertEqual([(wheel, hashes) for wheel, _, _, hashes in parse_lock(text)],
                         [(rows[1][2], ['a' * 64]), (rows[0][2], ['b' * 64])])
        self.assertTrue(text.startswith('# 해시 고정 잠금 파일'))


if __name__ == '__main__':
    unittest.main()
