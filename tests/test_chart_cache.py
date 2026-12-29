import gzip
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from modules.services import analysis_cache


class ChartCacheTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.session = self.root / 'test-session'
        self.session.mkdir()
        self.override = patch.object(analysis_cache, 'SESSIONS_ROOT', self.root)
        self.override.start()
        self.addCleanup(self.override.stop)

    def test_hit_survives_memory_reset_and_version_replaces_same_file(self):
        compute = Mock(return_value={'series': [[0, 1], [1, 2]]})
        first = analysis_cache.chart_data('test-session', 'overview', 'version-1', compute)
        self.assertEqual(first, analysis_cache.chart_data('test-session', 'overview', 'version-1',
                         Mock(side_effect=AssertionError('cache hit recomputed'))))
        compute.assert_called_once()
        second = analysis_cache.chart_data('test-session', 'overview', 'version-2', lambda: {'series': []})
        self.assertNotEqual(first, second)
        files = list((self.session / 'cache').iterdir())
        self.assertEqual(len(files), 1)
        with gzip.open(files[0], 'rt', encoding='utf-8') as stream:
            self.assertEqual(json.load(stream)['signature'], 'version-2')

    def test_corrupt_cache_rebuilds_and_failed_compute_does_not_publish(self):
        folder = self.session / 'cache'
        folder.mkdir()
        target = folder / 'chart-overview.json.gz'
        target.write_bytes(b'broken')
        self.assertEqual(analysis_cache.chart_data('test-session', 'overview', 'v1', lambda: {'ok': True}), {'ok': True})
        previous = target.read_bytes()
        with self.assertRaises(RuntimeError):
            analysis_cache.chart_data('test-session', 'overview', 'v2', Mock(side_effect=RuntimeError('failed')))
        self.assertEqual(target.read_bytes(), previous)
        self.assertEqual(len(list(folder.iterdir())), 1)

    def test_invalidation_and_path_validation(self):
        analysis_cache.chart_data('test-session', 'overview', 'v1', lambda: {'ok': True})
        analysis_cache.invalidate('test-session')
        self.assertFalse((self.session / 'cache').exists())
        for name in ('../outside', '/absolute', 'video.mp4'):
            with self.assertRaises(ValueError):
                analysis_cache.chart_data('test-session', name, 'v1', lambda: {})
        with self.assertRaises(ValueError):
            analysis_cache.chart_data('../outside', 'overview', 'v1', lambda: {})

    def test_database_only_session_gets_a_cache_folder(self):
        # Qt 收集的測試可能只有資料庫紀錄，尚未建立原始檔案資料夾。
        analysis_cache.chart_data('database-only-session', 'overview', 'v1', lambda: {'series': []})
        target = self.root / 'database-only-session' / 'cache' / 'chart-overview.json.gz'
        self.assertTrue(target.is_file())
        self.assertEqual(analysis_cache.chart_data('database-only-session', 'overview', 'v1',
                         Mock(side_effect=AssertionError('recomputed'))), {'series': []})

    def test_video_version_tracks_paths_without_embedding_video_bytes(self):
        folder = self.session / 'videos'
        folder.mkdir()
        video = folder / 'video1.test.mp4'
        video.write_bytes(b'video bytes')
        first = analysis_cache.video_signature('test-session')
        self.assertEqual(first[0][0], video.name)
        self.assertEqual(first[0][2], video.stat().st_size)
        video.write_bytes(b'updated video bytes')
        self.assertNotEqual(first, analysis_cache.video_signature('test-session'))
        self.assertNotIn('video bytes', json.dumps(first))


if __name__ == '__main__':
    unittest.main()
