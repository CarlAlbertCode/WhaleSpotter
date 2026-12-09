import unittest,math
from datetime import datetime,timezone
import habitat,wave_physics,habitat_transfer

class ForecastReuseTest(unittest.TestCase):
    def test_precomputed_shoreline_equals_ray_tracing(self):
        cells=habitat.grid()['cells']
        self.assertIsNotNone(wave_physics._fetch_table(id(habitat.grid())))
        for c in cells[::601]:
            for sector in range(16):
                self.assertEqual(wave_physics.wind_fetch(c[0],c[1],sector),wave_physics.wind_fetch_trace(c[0],c[1],sector))

    def test_cached_terrain_preserves_full_precision(self):
        examples=habitat.cell_features();embedding=examples[len(examples)//2][-1]
        cached=habitat.terrain_affinity(embedding)
        self.assertIs(cached,habitat.terrain_affinity(embedding))
        for i in range(0,len(examples),101):
            self.assertEqual(cached[i],habitat_transfer.similarity_embedded(examples[i][-1],embedding))
