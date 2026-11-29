"""requirements-globe.in(최상위 고정)을 리눅스 러너용 해시 고정 잠금 파일 requirements-globe.txt로 바꾼다.

실행: python tool/lock_requirements.py   (uv·pip·인터넷이 필요하다. 설명은 README '의존성 고정과 갱신')

잠금 파일은 GitHub Actions의 ubuntu-latest(Linux x86_64)와 CPython 3.13에서만 설치된다. 해시도 그 wheel의 값이다.
 ① uv가 그 대상 기준으로 하위 의존성까지 풀어 `이름==버전` 목록을 만든다. pip download --platform으로는 풀 수 없다:
    pip은 환경 표식을 이 컴퓨터 기준으로 평가해서, 윈도우에서는 eccodeslib 같은 리눅스 전용 의존성이 빠진다.
 ② pip가 같은 대상에서 고를 wheel을 이름==버전마다 내려받아 sha256을 구한다(pip hash와 같은 값).
    wheel만 받고(--only-binary) 내려받은 파일은 열어 보거나 실행하지 않고 해시만 계산한다.
"""
import hashlib
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TOOL = Path(__file__).resolve().parent
INDEX = 'https://pypi.org/simple'
# pip의 --platform은 적은 태그만 인정한다(manylinux_2_28만 적으면 manylinux2014 wheel을 못 찾는다). 낮은 쪽까지 나열한다.
PLATFORMS = [f'manylinux_2_{minor}_x86_64' for minor in range(28, 16, -1)] + ['manylinux2014_x86_64']
HEADER = """\
# 해시 고정 잠금 파일. tool/lock_requirements.py가 requirements-globe.in에서 만든다. 손으로 고치지 마세요.
# 대상: Linux x86_64(glibc 2.28 이상)와 CPython 3.13 — GitHub Actions ubuntu-latest + setup-python 3.13.
# 해시는 바로 위 주석에 적은 wheel 파일의 sha256이다(pip hash와 같은 값). 다른 플랫폼에서는 설치가 거부된다.
# 설치: python -m pip install --require-hashes --only-binary=:all: -r tool/requirements-globe.txt
# 갱신: README '의존성 고정과 갱신'.
"""


def canonical(name):
    """패키지 이름 정규화(PEP 503): Pillow와 pillow, eccodes_lib와 eccodes-lib를 같게 본다."""
    return re.sub(r'[-_.]+', '-', name).lower()


def parse_pins(text):
    """`uv pip compile` 출력에서 (이름, 버전) 목록. `이름==버전` 줄만 받고 다른 꼴은 오류로 멈춘다."""
    pins = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        match = re.fullmatch(r'([A-Za-z0-9][A-Za-z0-9._-]*)==([A-Za-z0-9.!+_-]+)', line)
        if not match:
            raise ValueError(f'이름==버전 꼴이 아닌 줄: {line!r}')
        pins.append(match.groups())
    return pins


def pick_wheel(name, version, filenames):
    """내려받은 파일 이름 중 이 패키지·버전의 wheel 하나. 없거나 둘 이상이면 오류."""
    found = [f for f in filenames if f.endswith('.whl') and canonical(f.split('-')[0]) == canonical(name)
             and f.split('-')[1] == version]
    if len(found) != 1:
        raise ValueError(f'{name}=={version}의 wheel이 {len(found)}개입니다: {found}')
    return found[0]


def render(rows):
    """(이름, 버전, wheel 파일, sha256) 목록을 잠금 파일 글로 만든다. 이름순으로 정렬해 갱신 차이가 작게 한다."""
    lines = [HEADER]
    for name, version, wheel, digest in sorted(rows, key=lambda row: canonical(row[0])):
        lines += [f'# {wheel}', f'{name}=={version} \\', f'    --hash=sha256:{digest}', '']
    return '\n'.join(lines)


def resolve(source):
    """uv로 리눅스 x86_64·CPython 3.13 기준의 전체 `이름==버전` 목록을 얻는다."""
    uv = shutil.which('uv')
    if not uv:
        raise SystemExit('uv가 필요합니다: https://docs.astral.sh/uv/')
    done = subprocess.run(
        [uv, 'pip', 'compile', str(source), '--no-config', '--python-platform', 'x86_64-manylinux_2_28',
         '--python-version', '3.13', '--only-binary', ':all:', '--index-url', INDEX,
         '--no-header', '--no-annotate', '--quiet'], check=True, capture_output=True, text=True)
    return parse_pins(done.stdout)


def download(pins, directory):
    """pip가 같은 대상에서 고를 wheel을 빈 폴더에 내려받는다(--no-deps: 목록이 이미 전부다)."""
    command = [sys.executable, '-m', 'pip', 'download', '--isolated', '--no-deps', '--only-binary=:all:',
               '--index-url', INDEX, '--python-version', '3.13', '--implementation', 'cp', '--abi', 'cp313',
               '--dest', str(directory), '--quiet']
    for platform in PLATFORMS:
        command += ['--platform', platform]
    subprocess.run(command + [f'{name}=={version}' for name, version in pins], check=True)


def main():
    source, target = TOOL / 'requirements-globe.in', TOOL / 'requirements-globe.txt'
    pins = resolve(source)
    with tempfile.TemporaryDirectory() as tmp:
        download(pins, tmp)
        names = sorted(path.name for path in Path(tmp).iterdir())
        rows = []
        for name, version in pins:
            wheel = pick_wheel(name, version, names)
            rows.append((name, version, wheel, hashlib.sha256((Path(tmp) / wheel).read_bytes()).hexdigest()))
    target.write_text(render(rows), encoding='utf-8', newline='\n')
    for name, version, wheel, digest in rows:
        print(f'{name}=={version}  {wheel}  sha256:{digest[:12]}…')


if __name__ == '__main__':
    main()
