"""NOAA GFS 샘플의 2m 기온과 해면기압을 재현 가능한 격자로 저장한다."""
import hashlib
import argparse
from pathlib import Path

import numpy as np
from eccodes import codes_get, codes_get_values, codes_new_from_message, codes_release

from build_weather_globe_sample import HOURS, ROOT, read, root_for_run, write_payload


def field(hour, name, level, root=ROOT, run='2024082800'):
    """인덱스에서 같은 회차·시각의 변수만 골라 읽는다."""
    url = f'{root}.f{hour:03}'
    rows = [line.split(':') for line in read(url + '.idx').decode().splitlines()]
    instant = f'{hour} hour fcst' if hour else 'anl'
    matches = [i for i, row in enumerate(rows)
               if row[3:6] == [name, level, instant]]
    if len(matches) != 1:
        raise ValueError(f'고유한 입력 레코드 없음: {hour} {name} {level}')
    i = matches[0]
    start, end = int(rows[i][1]), int(rows[i + 1][1]) - 1
    message = read(url, {'Range': f'bytes={start}-{end}'})
    if len(message) != end - start + 1:
        raise ValueError('서버가 요청한 바이트 범위를 반환하지 않았습니다')
    handle = codes_new_from_message(message)
    try:
        if (codes_get(handle, 'Ni'), codes_get(handle, 'Nj')) != (360, 181):
            raise ValueError('지원하지 않는 GFS 격자')
        if codes_get(handle, 'dataDate') != int(run[:8]) or codes_get(handle, 'dataTime') != int(run[8:]) * 100:
            raise ValueError('GFS 회차 불일치')
        values = np.asarray(codes_get_values(handle)).reshape(181, 360)
        if not np.isfinite(values).all():
            raise ValueError('유효하지 않은 GFS 값')
        return np.roll(values, 180, axis=1)
    finally:
        codes_release(handle)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', default='2024082800', help='GFS 회차 UTC YYYYMMDDHH')
    parser.add_argument('--output', type=Path, default=Path('assets/weather_globe/temperature_pressure.bin'))
    args = parser.parse_args()
    root = root_for_run(args.run)
    target = args.output
    target.parent.mkdir(parents=True, exist_ok=True)
    chunks = []
    for hour in HOURS:
        temperature = field(hour, 'TMP', '2 m above ground', root, args.run) - 273.15
        pressure = field(hour, 'PRMSL', 'mean sea level', root, args.run) / 100
        if not (-100 <= temperature.min() <= temperature.max() <= 65):
            raise ValueError('기온 범위 오류')
        if not (800 <= pressure.min() <= pressure.max() <= 1100):
            raise ValueError('기압 범위 오류')
        packed = np.empty((181, 360, 2), dtype='<i2')
        packed[:, :, 0] = np.rint(temperature * 10).astype('<i2')
        packed[:, :, 1] = np.rint(pressure * 10).astype('<i2')
        chunks.append(packed.tobytes())
    payload = b''.join(chunks)
    write_payload(target, payload, args.run)
    print(f'{target} sha256={hashlib.sha256(payload).hexdigest()} bytes={len(payload)}')


if __name__ == '__main__':
    main()
