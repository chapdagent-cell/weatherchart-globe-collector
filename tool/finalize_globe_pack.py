"""로컬 GFS 격자 묶음을 검사하고 해시 목록을 원자적으로 기록한다."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile


SIZES = {
    'frames.bin': 9 * 360 * 181 * 7,
    'temperature_pressure.bin': 9 * 360 * 181 * 4,
    'east_asia_clouds.bin': 25 * 241 * 181 * 3,
}


def finalize(directory):
    """완전한 격자만 목록으로 확정하고 실패 시 기존 목록을 보존한다."""
    directory = Path(directory)
    metadata = json.loads((directory / 'manifest.json').read_text(encoding='utf-8'))
    run = datetime.fromisoformat(metadata['runUtc'].replace('Z', '+00:00'))
    if (run.utcoffset() != timezone.utc.utcoffset(run) or run.hour not in (0, 6, 12, 18)
            or run.minute or run.second or run.microsecond
            or metadata['version'] != 1 or metadata['width'] != 360
            or metadata['height'] != 181 or metadata['leadHours'] != list(range(0, 25, 3))):
        raise ValueError('GFS 묶음의 회차 또는 격자 정보가 올바르지 않습니다')
    files = {}
    run_id = run.strftime('%Y%m%d%H')
    for name, expected in SIZES.items():
        path = directory / name
        sidecar = json.loads((directory / (name + '.json')).read_text(encoding='utf-8'))
        if path.stat().st_size != expected:
            raise ValueError(f'GFS 파일 크기 불일치: {name}')
        digest = hashlib.sha256()
        with path.open('rb') as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b''):
                digest.update(chunk)
        checksum = digest.hexdigest()
        if sidecar != {'run': run_id, 'bytes': expected, 'sha256': checksum}:
            raise ValueError(f'GFS 파일 회차 또는 해시 불일치: {name}')
        files[name] = {'bytes': expected, 'sha256': checksum}
    result = {'version': 1, 'source': 'NOAA GFS', 'runUtc': metadata['runUtc'], 'files': files}
    temporary = None
    try:
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=directory,
                                         prefix='.release-', delete=False) as target:
            temporary = Path(target.name)
            json.dump(result, target, ensure_ascii=False, indent=2)
            target.write('\n')
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, directory / 'release.json')
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    args = parser.parse_args()
    print(json.dumps(finalize(args.directory), ensure_ascii=False, indent=2))
