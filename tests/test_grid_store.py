import gzip,json,tempfile,unittest,math
from pathlib import Path
import grid_store

class CompactGridTest(unittest.TestCase):
    def test_packed_and_legacy_grids_preserve_values_and_missing_inputs(self):
        original={'retrievedAt':'2026-11-06T00:00:00+00:00','times':['a'],
                  'fields':{'temperature':[None,6.12345,-1.8,0.],'current':[.00001,1.2,None,-.3]}}
        with tempfile.TemporaryDirectory() as d:
            legacy=Path(d)/'legacy.bin';packed=Path(d)/'packed.bin'
            with gzip.open(legacy,'wt') as out:json.dump(original,out)
            grid_store.write(packed,original)
            for path in (legacy,packed):
                result=grid_store.read(path)
                self.assertEqual(result['times'],original['times'])
                for name,values in original['fields'].items():
                    for actual,expected in zip(result['fields'][name],values):
                        if expected is None:self.assertIsNone(actual)
                        else:self.assertAlmostEqual(actual,expected,places=5)
            again=Path(d)/'again.bin';grid_store.write(again,grid_store.read(packed))
            self.assertEqual(list(grid_store.read(again)['fields']['current']),list(grid_store.read(packed)['fields']['current']))

    def test_truncated_forecast_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            file=Path(d)/'bad.bin'
            with gzip.open(file,'wb') as out:out.write(grid_store.MAGIC+b'{"_fieldLengths":[["a",5]]}\n'+b'1234')
            with self.assertRaises(ValueError):grid_store.read(file)
