"""한 시간 간격 동아시아 GFS 저·중·고층 구름 샘플을 만든다."""
from pathlib import Path
import argparse
import hashlib

import numpy as np
from eccodes import codes_get, codes_get_values, codes_new_from_message, codes_release
from build_weather_globe_sample import read, root_for_run, write_payload

ROOT = 'https://noaa-gfs-bdp-pds.s3.amazonaws.com/gfs.20240828/00/atmos/gfs.t00z.pgrb2.0p25'
FIELDS = [('LCDC', 'low cloud layer'), ('MCDC', 'middle cloud layer'),
          ('HCDC', 'high cloud layer')]


def frame(hour, root=ROOT, run='2024082800'):
    """동일 회차의 시각별 운량을 0.25도 격자에서 추출한다."""
    url = f'{root}.f{hour:03}'
    rows = [line.split(':') for line in read(url + '.idx').decode().splitlines()]
    instant = f'{hour} hour fcst' if hour else 'anl'
    fields = []
    for name, level in FIELDS:
        matches = [i for i, row in enumerate(rows) if row[3:6] == [name, level, instant]]
        if len(matches) != 1:
            raise ValueError(f'고유한 운량 필드 없음: {hour} {name}')
        index = matches[0]
        start, end = int(rows[index][1]), int(rows[index + 1][1]) - 1
        payload = read(url, {'Range': f'bytes={start}-{end}'})
        if len(payload) != end - start + 1:
            raise ValueError('GRIB 범위 응답 불일치')
        message = codes_new_from_message(payload)
        try:
            if (codes_get(message, 'Ni'), codes_get(message, 'Nj')) != (1440, 721):
                raise ValueError('GFS 격자 크기 오류')
            if codes_get(message, 'dataDate') != int(run[:8]) or codes_get(message, 'dataTime') != int(run[8:]) * 100:
                raise ValueError('GFS 회차 오류')
            data = np.asarray(codes_get_values(message)).reshape(721, 1440)
            # 북위 60~15도, 동경 95~155도. 격자는 북쪽에서 남쪽 순이다.
            region = data[120:301, 380:621]
            if region.shape != (181, 241) or not np.isfinite(region).all():
                raise ValueError('동아시아 격자 오류')
            if region.min() < 0 or region.max() > 100:
                raise ValueError('운량 범위 오류')
            fields.append(np.rint(region).astype(np.uint8))
        finally:
            codes_release(message)
    return np.stack(fields, axis=-1).tobytes()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', default='2024082800', help='GFS 회차 UTC YYYYMMDDHH')
    parser.add_argument('--output', type=Path, default=Path('assets/weather_globe/east_asia_clouds.bin'))
    args = parser.parse_args()
    root = root_for_run(args.run, '0p25')
    payload = b''.join(frame(hour, root, args.run) for hour in range(25))
    path = args.output
    path.parent.mkdir(parents=True, exist_ok=True)
    write_payload(path, payload, args.run)
    print(f'{path} sha256={hashlib.sha256(payload).hexdigest()} bytes={len(payload)}')


if __name__ == '__main__':
    main()
