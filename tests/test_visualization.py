"""Regression tests for bounded visualization sampling."""

import unittest

from visualization import (
    visual_density,
    visual_sample,
    preview_window,
)


class VisualizationTests(unittest.TestCase):

    def setUp(self):
        self.entries = list(range(1092))

    def test_exact_copy_sample_density(self):
        for density in (48, 96, 192, 320):
            sample = visual_sample(self.entries, density)

            self.assertEqual(len(sample), density)
            self.assertEqual(len(set(sample)), density)

    def test_copy_sample_is_stable(self):
        self.assertEqual(
            visual_sample(self.entries, 192),
            visual_sample(self.entries, 192),
        )

    def test_preview_pagination_and_wraparound(self):
        sample, offset = preview_window(self.entries, 192, 0)

        self.assertEqual(len(sample), 192)
        self.assertEqual(offset, 24)

        next_sample, _ = preview_window(
            self.entries, 192, offset
        )

        self.assertNotEqual(sample, next_sample)

        wrapped, _ = preview_window(
            self.entries, 192, 1090
        )

        self.assertEqual(wrapped[:4], [1090, 1091, 0, 1])

    def test_preview_eventually_visits_every_file(self):
        seen = set()
        offset = 0

        for _ in range(100):
            sample, offset = preview_window(
                self.entries, 192, offset
            )

            seen.update(sample)

        self.assertEqual(seen, set(self.entries))

    def test_small_and_empty_collections(self):
        self.assertEqual(visual_sample([], 192), [])
        self.assertEqual(preview_window([], 192), ([], 0))
        self.assertEqual(preview_window([1, 2], 320), ([1, 2], 0))

    def test_invalid_density(self):
        self.assertEqual(visual_density("invalid"), 192)
        self.assertEqual(visual_density(10000), 192)


if __name__ == "__main__":
    unittest.main(verbosity=2)
