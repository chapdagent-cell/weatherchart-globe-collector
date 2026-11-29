"""최신 NOAA GFS 회차를 골라 올릴 조각 묶음(<작업 폴더>/P)을 만든다. GitHub Actions의 build 잡이 부른다.

    python tool/collect_latest.py <작업 폴더>

비밀 없이 돌아야 한다. numpy·Pillow·eccodes 같은 서드파티 패키지를 불러오기 때문이다. 묶음을 R2에 올리는 일은
publish_pack.py(upload 잡)가 한다. 끝나면 GitHub Actions 단계 출력 `publish`에 새 회차를 묶었으면 true,
이미 올린 회차라 할 일이 없으면 false를 적는다.

설정은 환경 변수로 받는다(비밀 아님): GLOBE_PUBLIC_BASE_URL(필수, 이미 올린 회차 확인용), R2_PREFIX(기본 globe/v1)
"""
import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from build_weather_globe_sample import root_for_run
from publish_pack import config, http, published_run

TOOL = Path(__file__).resolve().parent


def exists(fetch, url):
    """객체가 있는지 본다. 404·403은 '아직 없음', 그 밖의 오류 상태는 일시 장애로 보고 멈춘다."""
    status = fetch(url, 'HEAD')[0]
    if status == 200:
        return True
    if status in (403, 404):
        return False
    raise RuntimeError(f'GFS 파일 확인 실패(HTTP {status}): {url}')


def latest_run(now, fetch):
    """6시간 단위로 내린 최근 4개 회차 중 1p00·0p25 f024.idx가 모두 있는 가장 새 회차(YYYYMMDDHH)."""
    start = now.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    start -= timedelta(hours=start.hour % 6)
    for back in range(4):
        run = (start - timedelta(hours=6 * back)).strftime('%Y%m%d%H')
        if all(exists(fetch, f'{root_for_run(run, res)}.f024.idx') for res in ('1p00', '0p25')):
            return run
    raise RuntimeError('최근 4개 GFS 회차에 f024까지 올라온 자료가 없습니다')


def build_pack(run, work, runner=subprocess.run):
    """세 수집기와 split_globe_pack을 돌려 올릴 조각 폴더 work/P를 만든다."""
    source, pack = work / 'S', work / 'P'
    source.mkdir()
    (source / 'earth.jpg').touch()  # 표본 수집기가 (앱이 쓰지 않는) 지구 그림을 다시 받지 않게 한다

    def script(name, *args):
        return [sys.executable, str(TOOL / name), *map(str, args)]

    for command in (
        script('build_weather_globe_sample.py', '--run', run, '--output', source),
        script('build_globe_temperature_pressure.py', '--run', run, '--output', source / 'temperature_pressure.bin'),
        script('build_globe_east_asia_clouds.py', '--run', run, '--output', source / 'east_asia_clouds.bin'),
        script('split_globe_pack.py', source, pack),
    ):
        runner(command, check=True)
    return pack


def collect(cfg, now, work, fetch=http, build=build_pack):
    """build 잡의 한 번: 회차 선택, 이미 올렸으면 종료, 묶기. 올릴 묶음 폴더(이미 올렸으면 None)."""
    started = time.monotonic()
    run = latest_run(now, fetch)
    run_utc = datetime.strptime(run, '%Y%m%d%H').strftime('%Y-%m-%dT%H:00:00Z')
    if published_run(cfg, fetch) == run_utc:
        print(f'이미 올린 회차입니다: {run_utc}')
        return None
    print(f'새 회차를 묶습니다: {run_utc}')
    pack = build(run, work)
    manifest = json.loads((pack / 'manifest.json').read_text(encoding='utf-8'))
    if manifest['runUtc'] != run_utc:
        raise RuntimeError(f"묶음 회차({manifest['runUtc']})가 선택한 회차({run_utc})와 다릅니다")
    count = sum(len(chunks) for chunks in manifest['layers'].values())
    print(f'묶음 완료: {run_utc} 조각 {count}개 {time.monotonic() - started:.0f}초')
    return pack


def set_output(name, value):
    """GitHub Actions 단계 출력. 로컬 실행(GITHUB_OUTPUT 없음)에서는 건너뛴다."""
    path = os.environ.get('GITHUB_OUTPUT')
    if path:
        with open(path, 'a', encoding='utf-8') as output:
            output.write(f'{name}={value}\n')


def main():
    parser = argparse.ArgumentParser(description='최신 GFS 회차를 골라 올릴 묶음을 만든다(비밀 없이).')
    parser.add_argument('work', type=Path, help='작업 폴더(없으면 만든다). 올릴 묶음은 <작업 폴더>/P에 생긴다')
    args = parser.parse_args()
    args.work.mkdir(parents=True, exist_ok=True)
    pack = collect(config(os.environ, secrets=False), datetime.now(timezone.utc), args.work)
    set_output('publish', 'true' if pack else 'false')


if __name__ == '__main__':
    main()
