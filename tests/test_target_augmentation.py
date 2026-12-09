import unittest
import train_historic as model


class AugmentationTest(unittest.TestCase):
    def test_soft_targets_only_mix_nearby_training_rows(self):
        a = dict.fromkeys(model.NAMES,0.0)
        a.update(latitude=70,longitude=21,season_cos=1)
        b = dict(a,prior_encounters_24h=5)
        distant = dict(a,latitude=72)
        rows = [(a,0),(b,1),(distant,1)]
        result = model.augment_targets(rows)
        self.assertEqual(len(result),4)
        self.assertEqual(result[-1][1],.2)
        self.assertEqual(result[-1][0]['prior_encounters_24h'],1)
        self.assertEqual(a['prior_encounters_24h'],0)
        self.assertEqual(len(rows),3)

    def test_confidence_is_wide_without_evidence(self):
        bins = model.reliability_bins([.1]*100,[0]*100)
        self.assertEqual(bins[0]['samples'],100)
        self.assertLess(bins[0]['high'],5)
        self.assertEqual(bins[4],{'samples':0,'low':0,'high':100})
