"""GFS 회차와 3시간 누적 강수의 수집 경계를 검증한다."""
import unittest
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np

from build_weather_globe_sample import root_for_run, three_hour_rain, write_payload
from finalize_globe_pack import finalize
from split_globe_pack import split


class GlobeCollectorTest(unittest.TestCase):
    """회차 혼합과 누적 강수 오류를 거절한다."""

    def test_cycle(self):
        for hour in ('00', '06', '12', '18'):
            root = root_for_run(f'20261121{hour}')
            self.assertIn(f'/gfs.20261121/{hour}/atmos/gfs.t{hour}z.', root)
        for invalid in ('2026112103', '20261131', '2026023000'):
            with self.assertRaises(ValueError):
                root_for_run(invalid)

    def test_precipitation_intervals(self):
        previous = np.array([0.0, 1.0, 4.0])
        current = np.array([0.0, 1.5, 6.25])
        np.testing.assert_array_equal(three_hour_rain(current, previous), [0, 5, 22])
        with self.assertRaises(ValueError):
            three_hour_rain(np.array([0.0]), np.array([1.0]))
        with self.assertRaises(ValueError):
            three_hour_rain(np.array([np.nan]), np.array([0.0]))
        with self.assertRaises(ValueError):
            three_hour_rain(np.array([7000.0]), np.array([0.0]))

    def test_pack_keeps_previous_manifest_on_corruption_or_mixed_cycle(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            metadata = {'runUtc': '2026-11-21T12:00:00Z', 'version': 1,
                        'width': 360, 'height': 181, 'leadHours': list(range(0, 25, 3))}
            (directory / 'manifest.json').write_text(json.dumps(metadata), encoding='utf-8')
            with patch('finalize_globe_pack.SIZES', {'one.bin': 3, 'two.bin': 3}):
                write_payload(directory / 'one.bin', b'one', '2026112112')
                write_payload(directory / 'two.bin', b'two', '2026112112')
                finalize(directory)
                original = (directory / 'release.json').read_bytes()
                (directory / 'two.bin').write_bytes(b'bad')
                with self.assertRaises(ValueError):
                    finalize(directory)
                self.assertEqual((directory / 'release.json').read_bytes(), original)
                write_payload(directory / 'two.bin', b'two', '2026112106')
                with self.assertRaises(ValueError):
                    finalize(directory)
                self.assertEqual((directory / 'release.json').read_bytes(), original)

    def test_split_round_trip_and_never_overwrites_pack(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp) / 'source'
            directory.mkdir()
            target = Path(tmp) / 'split'
            metadata = {'runUtc': '2026-11-21T12:00:00Z', 'version': 1,
                        'width': 360, 'height': 181, 'leadHours': list(range(0, 25, 3))}
            (directory / 'manifest.json').write_text(json.dumps(metadata), encoding='utf-8')
            write_payload(directory / 'one.bin', b'abcdef', '2026112112')
            with patch('finalize_globe_pack.SIZES', {'one.bin': 6}), \
                 patch('split_globe_pack.LAYERS', {'weather': ('one.bin', 2, 3, 3)}):
                result = split(directory, target)
                parts = result['layers']['weather']
                self.assertEqual([item['leadHour'] for item in parts], [0, 3])
                self.assertEqual(b''.join(gzip.decompress((target / item['file']).read_bytes())
                                          for item in parts), b'abcdef')
                with self.assertRaises(FileExistsError):
                    split(directory, target)


if __name__ == '__main__':
    unittest.main()
