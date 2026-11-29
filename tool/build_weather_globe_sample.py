"""Build the fixed NOAA GFS globe sample and Natural Earth texture."""
from io import BytesIO
from pathlib import Path
from datetime import datetime
import argparse
from urllib.request import Request, urlopen
from zipfile import ZipFile
import hashlib
import json
import struct

from eccodes import codes_new_from_message, codes_get, codes_get_values, codes_release
import numpy as np
from PIL import Image

ROOT = 'https://noaa-gfs-bdp-pds.s3.amazonaws.com/gfs.20240828/00/atmos/gfs.t00z.pgrb2.1p00'
OUT = Path('assets/weather_globe')
HOURS = list(range(0, 25, 3))


def root_for_run(run, resolution='1p00'):
    """UTC 회차를 검사하고 서로 같은 GFS 자료 경로를 만든다."""
    parsed = datetime.strptime(run, '%Y%m%d%H')
    if parsed.strftime('%Y%m%d%H') != run or parsed.hour not in (0, 6, 12, 18):
        raise ValueError('GFS 회차는 YYYYMMDD 및 00, 06, 12, 18 UTC여야 합니다')
    return (f'https://noaa-gfs-bdp-pds.s3.amazonaws.com/gfs.{run[:8]}/'
            f'{run[8:]}/atmos/gfs.t{run[8:]}z.pgrb2.{resolution}')


def read(url, headers=None):
    with urlopen(Request(url, headers=headers or {}), timeout=90) as response:
        return response.read()


def three_hour_rain(cumulative, previous):
    """같은 회차의 누적 강수 차이를 0.1mm 단위로 변환한다."""
    if not np.isfinite(cumulative).all() or not np.isfinite(previous).all():
        raise ValueError('강수 누적값에 결측 또는 무한대가 있습니다')
    step = cumulative - previous
    if step.min() < -0.051:
        raise ValueError('강수 누적량이 역전돼 같은 구간으로 환산할 수 없습니다')
    amount = np.rint(np.maximum(step, 0) * 10)
    if amount.max() >= 65535:
        raise ValueError('강수량이 저장 범위를 초과했습니다')
    return amount


def write_payload(path, payload, run):
    """격자와 회차·해시 확인 정보를 같은 임시 묶음에 기록한다."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    sidecar = {'run': run, 'bytes': len(payload), 'sha256': hashlib.sha256(payload).hexdigest()}
    path.with_name(path.name + '.json').write_text(
        json.dumps(sidecar, indent=2) + '\n', encoding='utf-8')


def frame(hour, root=ROOT, run='2024082800'):
    url = f'{root}.f{hour:03}'
    index = [line.split(':') for line in read(url + '.idx').decode().splitlines()]
    instant = f'{hour} hour fcst' if hour else 'anl'
    fields = [('TCDC', 'entire atmosphere', (instant,)),
              ('UGRD', '10 m above ground', (instant,)),
              ('VGRD', '10 m above ground', (instant,))]
    if hour:
        fields.append(('APCP', 'surface', (f'0-{hour} hour acc fcst', '0-1 day acc fcst' if hour == 24 else '')))
    result = []
    for name, level, periods in fields:
        pos = [i for i, row in enumerate(index) if row[3:5] == [name, level] and row[5] in periods][-1]
        start, end = int(index[pos][1]), int(index[pos + 1][1]) - 1
        data = read(url, {'Range': f'bytes={start}-{end}'})
        if len(data) != end - start + 1:
            raise ValueError('서버가 요청한 바이트 범위를 반환하지 않았습니다')
        msg = codes_new_from_message(data)
        try:
            if (codes_get(msg, 'Ni'), codes_get(msg, 'Nj')) != (360, 181):
                raise ValueError('지원하지 않는 GFS 격자')
            if codes_get(msg, 'dataDate') != int(run[:8]) or codes_get(msg, 'dataTime') != int(run[8:]) * 100:
                raise ValueError('GFS 회차 불일치')
            lats = np.asarray(codes_get_values(msg)).reshape(181, 360)
            if (codes_get(msg, 'latitudeOfFirstGridPointInDegrees') != 90 or
                    codes_get(msg, 'longitudeOfFirstGridPointInDegrees') != 0):
                raise ValueError('GFS 격자 시작 좌표 오류')
            result.append(np.roll(lats, 180, axis=1))
        finally:
            codes_release(msg)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', default='2024082800', help='GFS 회차 UTC YYYYMMDDHH')
    parser.add_argument('--output', type=Path, default=OUT)
    args = parser.parse_args()
    root = root_for_run(args.run)
    output = args.output
    output.mkdir(parents=True, exist_ok=True)
    frames = [frame(hour, root, args.run) for hour in HOURS]
    packed = bytearray()
    previous = np.zeros((181, 360))
    for hour, (cloud, u, v, *rain) in zip(HOURS, frames):
        if rain:
            amount = three_hour_rain(rain[0], previous)
            previous = rain[0]
        else:
            amount = np.full(cloud.shape, 65535)
        if not np.isfinite(cloud).all() or cloud.min() < 0 or cloud.max() > 100:
            raise ValueError('GFS 운량 범위 오류')
        for c, r, east, north in zip(np.rint(cloud).flat, amount.flat, np.rint(u*100).flat, np.rint(v*100).flat):
            packed.extend(struct.pack('<BHhh', int(c), int(r), int(east), int(north)))
    write_payload(output / 'frames.bin', packed, args.run)
    run_utc = datetime.strptime(args.run, '%Y%m%d%H').strftime('%Y-%m-%dT%H:00:00Z')
    (output / 'manifest.json').write_text(json.dumps(dict(version=1, width=360, height=181,
        runUtc=run_utc, leadHours=HOURS), indent=2)+'\n', encoding='utf-8')
    path = output / 'earth.jpg'
    if not path.exists():
        archive = ZipFile(BytesIO(read('https://naturalearth.s3.amazonaws.com/50m_raster/NE2_50M_SR_W.zip')))
        name = next(x for x in archive.namelist() if x.lower().endswith('.tif'))
        with Image.open(BytesIO(archive.read(name))) as world:
            world.convert('RGB').resize((2048, 1024), Image.Resampling.LANCZOS).save(path, quality=88)
    print(hashlib.sha256(packed).hexdigest())


if __name__ == '__main__':
    main()
