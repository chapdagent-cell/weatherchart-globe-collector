"""검증한 GFS 묶음을 시각·레이어별 gzip 파일로 나눈다."""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile

from finalize_globe_pack import finalize


LAYERS = {
    'weather': ('frames.bin', 9, 360 * 181 * 7, 3),
    'temperature_pressure': ('temperature_pressure.bin', 9, 360 * 181 * 4, 3),
    'east_asia_clouds': ('east_asia_clouds.bin', 25, 241 * 181 * 3, 1),
}


def split(source, target):
    """해시와 회차를 확인한 뒤 새 디렉터리에 시각별 파일을 기록한다."""
    source, target = Path(source), Path(target)
    if target.exists():
        raise FileExistsError('기존 자료 묶음은 덮어쓰지 않습니다')
    release = finalize(source)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix='.globe-', dir=target.parent))
    try:
        layers = {}
        for layer, (name, count, size, step) in LAYERS.items():
            chunks = []
            digest = hashlib.sha256()
            with (source / name).open('rb') as stream:
                for index in range(count):
                    raw = stream.read(size)
                    if len(raw) != size:
                        raise ValueError(f'잘린 격자: {name}')
                    digest.update(raw)
                    encoded = gzip.compress(raw, compresslevel=6, mtime=0)
                    filename = f'{layer}-{index * step:03}.bin.gz'
                    (temporary / filename).write_bytes(encoded)
                    chunks.append({'leadHour': index * step, 'file': filename,
                                   'bytes': len(encoded), 'rawBytes': size,
                                   'sha256': hashlib.sha256(encoded).hexdigest()})
                if stream.read(1):
                    raise ValueError(f'예상보다 긴 격자: {name}')
            if digest.hexdigest() != release['files'][name]['sha256']:
                raise ValueError(f'분할 중 격자가 변경됐습니다: {name}')
            layers[layer] = chunks
        manifest = {'version': 1, 'source': release['source'],
                    'runUtc': release['runUtc'], 'layers': layers}
        (temporary / 'manifest.json').write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        os.rename(temporary, target)
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    return manifest


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('target', type=Path)
    args = parser.parse_args()
    result = split(args.source, args.target)
    print(f"{result['runUtc']} " + ', '.join(
        f'{name}: {len(chunks)} frames' for name, chunks in result['layers'].items()))
