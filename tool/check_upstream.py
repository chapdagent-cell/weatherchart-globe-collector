"""앱 저장소의 원본과 이 저장소의 복사본이 같은지 본다. 앱 쪽이 바뀌었는데 옮기지 않은 것을 잡는다.

    python tool/check_upstream.py <앱 저장소 폴더> [--ref main]

앱 저장소는 `git show <ref>:<경로>`로 읽기만 한다(작업 폴더가 어느 브랜치에 있든, 고치다 만 파일이 있든 흔들리지 않는다).
이 저장소 쪽은 작업 폴더의 파일을 그대로 읽는다(커밋하지 않은 수정도 비교에 들어간다). 줄바꿈(CRLF/LF) 차이는 무시한다.
`같음`이 아닌 것(다름·원본 없음·복사본 없음)이 하나라도 있으면 종료 코드 1이다.
앱 저장소가 있는 PC에서 손으로 돌린다(Actions에는 앱 저장소가 없어 자동으로는 점검하지 않는다).
"""
import argparse
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# 이 저장소의 복사본 -> 앱 저장소의 원본. 앞의 여섯은 한 글자도 고치지 않은 복사본이다(README '수집 도구 원본').
COPIES = {
    **{f'tool/{name}': f'tool/{name}' for name in (
        'build_weather_globe_sample.py', 'build_globe_temperature_pressure.py', 'build_globe_east_asia_clouds.py',
        'split_globe_pack.py', 'finalize_globe_pack.py', 'test_globe_collector.py')},
    'tool/requirements-globe.in': 'tool/requirements-globe.txt',  # 원본의 최상위 고정은 이 이름이다
}


def _lf(data):
    return data.replace(b'\r\n', b'\n')


def compare(root, app, ref, run=subprocess.run):
    """{복사본 경로: '같음' | '다름' | '원본 없음' | '복사본 없음'}."""
    results = {}
    for here, there in COPIES.items():
        original = run(['git', '-C', str(app), 'show', f'{ref}:{there}'], capture_output=True)
        copy = root / here
        if original.returncode:
            results[here] = '원본 없음'
        elif not copy.is_file():
            results[here] = '복사본 없음'
        else:
            results[here] = '같음' if _lf(copy.read_bytes()) == _lf(original.stdout) else '다름'
    return results


def main(argv=None, run=subprocess.run, root=ROOT):
    parser = argparse.ArgumentParser(description='앱 저장소의 원본과 이 저장소의 복사본을 견줍니다.')
    parser.add_argument('app', type=Path, help='웨더차트 앱 저장소 폴더(읽기만 합니다)')
    parser.add_argument('--ref', default='main', help='견줄 앱 저장소의 브랜치·커밋(기본 main)')
    args = parser.parse_args(argv)
    head = run(['git', '-C', str(args.app), 'rev-parse', '--short', f'{args.ref}^{{commit}}'], capture_output=True)
    if head.returncode:  # 앱 저장소가 아니거나 ref가 없다. 파일마다 '원본 없음'이 줄줄이 나오는 것보다 여기서 멈춘다.
        raise SystemExit(f'앱 저장소({args.app})에서 {args.ref}를 찾을 수 없습니다')
    results = compare(root, args.app, args.ref, run)
    for path, state in results.items():
        print(f'{state}: {path}')
    different = [path for path, state in results.items() if state != '같음']
    summary = f'{len(different)}개가 원본과 다릅니다' if different else '모두 원본과 같습니다'
    print(f'앱 저장소 {args.ref}({head.stdout.decode().strip()}) 기준: {summary}')
    return 1 if different else 0


if __name__ == '__main__':
    raise SystemExit(main())
