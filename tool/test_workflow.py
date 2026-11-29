"""워크플로 구조 검증: 비밀이 upload 잡의 마지막 단계에만 가고, 그 잡이 PyPI 패키지를 설치하지 않는지 글로 확인한다.

YAML 파서(서드파티)를 쓰지 않으므로 들여쓰기 규칙(잡 2칸, 단계 `      - `)에 기댄다. 형식이 달라지면 시험이 먼저 알린다.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COLLECT = (ROOT / '.github' / 'workflows' / 'collect-globe.yml').read_text(encoding='utf-8')
SHA_PIN = re.compile(r'[\w.-]+/[\w./-]+@[0-9a-f]{40}')
SECRET_NAMES = {'R2_ACCESS_KEY_ID', 'R2_SECRET_ACCESS_KEY', 'R2_ENDPOINT'}


def code(text):
    """주석을 뺀 줄 목록."""
    return [re.sub(r'(^|\s)#.*$', '', line).rstrip() for line in text.splitlines()]


def jobs(text):
    """{잡 이름: 그 잡의 줄들}. `jobs:` 아래 들여쓰기 2칸 키를 잡 이름으로 본다."""
    lines = code(text)
    sections, name = {}, None
    for line in lines[lines.index('jobs:') + 1:]:
        found = re.fullmatch(r'  ([\w-]+):', line)
        if found:
            name = found.group(1)
            sections[name] = []
        elif name:
            sections[name].append(line)
    return sections


def steps(lines):
    """잡의 줄들을 단계별 글로 나눈다(`      - `로 시작하는 줄이 새 단계)."""
    found = []
    for line in lines:
        if line.startswith('      - '):
            found.append([line])
        elif found:
            found[-1].append(line)
    return ['\n'.join(step) for step in found]


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        self.jobs = {name: '\n'.join(lines) for name, lines in jobs(COLLECT).items()}
        self.build, self.upload = self.jobs['build'], self.jobs['upload']
        self.upload_steps = steps(jobs(COLLECT)['upload'])

    def test_has_exactly_the_two_jobs(self):
        self.assertEqual(sorted(self.jobs), ['build', 'upload'])

    def test_triggers_never_hand_secrets_to_outside_code(self):
        lines = code(COLLECT)
        header = lines[lines.index('on:') + 1:lines.index('permissions:')]
        self.assertEqual(sorted(re.findall(r'^  (\w+):', '\n'.join(header), re.M)), ['schedule', 'workflow_dispatch'])

    def test_token_is_read_only(self):
        text = '\n'.join(code(COLLECT))
        self.assertIn('permissions:\n  contents: read\n', text)
        self.assertNotRegex(text, r':\s*write\b')  # 쓰기 권한 값(overwrite 같은 입력 이름은 아니다)
        self.assertEqual(text.count('permissions:'), 1)  # 잡마다 권한을 따로 넓히지 않는다

    def test_secrets_exist_only_in_the_step_that_runs_the_uploader(self):
        text = '\n'.join(code(COLLECT))
        self.assertEqual(set(re.findall(r'secrets\.(\w+)', text)), SECRET_NAMES)
        self.assertNotIn('secrets', self.build)  # build 잡에는 비밀이라는 말조차 없다
        holders = [step for step in self.upload_steps if 'secrets' in step]
        self.assertEqual(len(holders), 1)
        # 잡·워크플로 수준 env에 둔 참조(모든 단계가 받는다)나 다른 단계의 참조가 없어야 한다: 참조는 전부 이 단계 안에 있다.
        self.assertEqual(text.count('secrets.'), holders[0].count('secrets.'))
        self.assertIn('tool/publish_pack.py', holders[0])
        for name in SECRET_NAMES:
            self.assertEqual(holders[0].count(f'secrets.{name}'), 1)

    def test_upload_job_runs_after_build_only_when_something_was_packed(self):
        self.assertIn('needs: build', self.upload)
        self.assertIn("if: needs.build.outputs.publish == 'true'", self.upload)
        self.assertIn('publish: ${{ steps.collect.outputs.publish }}', self.build)
        self.assertIn('id: collect', self.build)
        # 출력 이름이 어긋나면 upload가 영영 건너뛰어진다(조용한 실패). 파이썬 쪽 이름과 같아야 한다.
        source = (ROOT / 'tool' / 'collect_latest.py').read_text(encoding='utf-8')
        self.assertIn("set_output('publish',", source)

    def test_upload_job_runs_only_the_uploader_and_uses_only_two_actions(self):
        # 설치 도구 이름을 막는 목록(pip·curl…)은 빠뜨린 도구(pipx, curl | sh)를 못 잡는다. 허용 목록으로 지킨다.
        runs = re.findall(r'^\s*(?:- )?run: (.+)$', self.upload, re.M)  # `- run:`(이름 없는 단계)도 잡는다
        self.assertEqual(runs, ['python3 -I -u tool/publish_pack.py "$RUNNER_TEMP/pack"'])
        self.assertEqual(sorted(re.findall(r'uses: (actions/[\w-]+)@', self.upload)),
                         ['actions/checkout', 'actions/download-artifact'])

    def test_job_outputs_never_reach_a_shell_command(self):
        # build 잡이 정하는 값(출력)은 if 조건에서만 쓴다. run 줄에 ${{ }}를 쓰면 그 값이 셸 명령이 된다(스크립트 주입).
        text = '\n'.join(code(COLLECT))
        for line in code(COLLECT):
            if re.match(r'\s*(- )?run:', line):
                self.assertNotIn('${{', line)
        self.assertEqual(re.findall(r'\$\{\{[^}]*\bneeds\.', text), [])
        self.assertEqual(text.count('needs.build.outputs'), 1)  # upload 잡의 if 한 곳뿐

    def test_checkouts_do_not_keep_the_token_in_the_workspace(self):
        checkouts = [step for name in ('build', 'upload') for step in steps(jobs(COLLECT)[name])
                     if 'actions/checkout@' in step]
        self.assertEqual(len(checkouts), 2)
        for step in checkouts:
            self.assertIn('persist-credentials: false', step)

    def test_upload_job_takes_its_code_from_a_fresh_checkout_not_from_the_artifact(self):
        positions = [self.upload.index(token) for token in
                     ('actions/checkout@', 'actions/download-artifact@', 'tool/publish_pack.py')]
        self.assertEqual(positions, sorted(positions))
        self.assertNotIn('path: .', self.upload)  # 묶음을 저장소 폴더 위에 풀지 않는다
        self.assertIn('path: ${{ runner.temp }}/pack', self.upload)

    def test_build_job_installs_only_hash_locked_wheels_then_tests_then_collects(self):
        installs = [line for line in self.build.splitlines() if 'pip install' in line]
        self.assertEqual(len(installs), 1)
        self.assertIn('--require-hashes --only-binary=:all: -r tool/requirements-globe.txt', installs[0])
        runs = [line.split('run: ', 1)[1].strip("'") for line in self.build.splitlines() if 'run: ' in line]
        self.assertEqual(runs, [
            'python -m pip install --require-hashes --only-binary=:all: -r tool/requirements-globe.txt',
            'python -m unittest discover -s tool -v',
            'python tool/collect_latest.py "$RUNNER_TEMP/globe"'])

    def test_artifact_name_and_folder_agree_between_the_jobs(self):
        self.assertEqual(re.findall(r'name: (globe-pack)\b', self.build), ['globe-pack'])
        self.assertEqual(re.findall(r'name: (globe-pack)\b', self.upload), ['globe-pack'])
        # collect_latest는 <작업 폴더>/P에 묶음을 만든다. 작업 폴더가 $RUNNER_TEMP/globe이므로 artifact 경로는 .../globe/P다.
        self.assertIn('path: ${{ runner.temp }}/globe/P', self.build)
        self.assertIn('if-no-files-found: error', self.build)
        # 이 조건이 없으면 이미 올린 회차(묶음 없음)마다 위 설정 때문에 build 잡이 실패한다.
        step = next(step for step in steps(jobs(COLLECT)['build']) if 'actions/upload-artifact@' in step)
        self.assertIn("if: steps.collect.outputs.publish == 'true'", step)
        self.assertIn('retention-days: 1', step)

    def test_build_step_that_packs_gets_only_public_settings(self):
        collect = next(step for step in steps(jobs(COLLECT)['build']) if 'id: collect' in step)
        names = set(re.findall(r'^\s+([A-Z][A-Z0-9_]+):', collect, re.M))
        self.assertEqual(names, {'PYTHONUNBUFFERED', 'GLOBE_PUBLIC_BASE_URL', 'R2_PREFIX'})
        self.assertEqual(set(re.findall(r'\$\{\{ (\w+)\.', collect)), {'vars'})


class YamlPitfallTest(unittest.TestCase):
    """파서 없이도 잡을 수 있는 YAML 함정: 따옴표 없는 값 안의 `: `나 끝의 `:`는 매핑으로 읽혀 워크플로가 통째로 무효가 된다."""

    def test_plain_values_never_contain_a_mapping_marker(self):
        checked = 0
        for path in sorted((ROOT / '.github' / 'workflows').glob('*.yml')):
            for line in code(path.read_text(encoding='utf-8')):
                found = re.fullmatch(r'\s*(?:- )?[\w-]+: (.+)', line)
                if found and found.group(1)[0] not in '\'"|>[{&*!%@`':
                    checked += 1
                    value = found.group(1)
                    self.assertTrue(': ' not in value and not value.endswith(':'), (path.name, line))
        self.assertGreater(checked, 20)  # 검사가 실제로 값을 읽었다


class PinTest(unittest.TestCase):
    def test_every_action_in_every_workflow_is_pinned_to_a_commit_with_a_version_note(self):
        files = sorted((ROOT / '.github' / 'workflows').glob('*.yml'))
        self.assertTrue(files)
        found = 0
        for path in files:
            for line in path.read_text(encoding='utf-8').splitlines():
                if re.match(r'\s*(- )?uses:', line):
                    found += 1
                    self.assertRegex(line.split('uses:', 1)[1].strip(), SHA_PIN.pattern + r' # v\d+(\.\d+)*$', (path.name, line))
        self.assertGreaterEqual(found, 5)  # 검사가 실제로 uses 줄을 읽었다


if __name__ == '__main__':
    unittest.main()
