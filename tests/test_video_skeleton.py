import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from modules.blueprints.analysis.video import analysis
from modules.blueprints.analysis.video.people import Clip
from modules.blueprints.analysis.video.routes import _restore_skeleton


class SkeletonTracksTests(unittest.TestCase):
    def test_normalizes_coordinates_and_omits_uncertain_or_missing_joints(self):
        rider = np.zeros((2, 17, 3))
        rider[:, 5] = [100, 50, .9]
        rider[:, 6] = [100, 50, .1]
        rider[:, 7] = [np.nan, 50, .9]
        clip = Clip(np.array([1.2, 1.24]), 200, 100, [rider], np.zeros((2, 2)), 'CPU')
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'front.mp4'
            path.write_bytes(b'video')
            track = analysis.pose_track(path, clip, rider)
        self.assertEqual(track['file'], ['front.mp4', 5])
        self.assertEqual(track['rows'][0][0], 1.2)
        self.assertEqual(track['rows'][0][1][5], [.5, .5])
        self.assertIsNone(track['rows'][0][1][6])
        self.assertIsNone(track['rows'][0][1][7])

    def test_legacy_side_uses_original_video_time_and_correct_leg(self):
        result = {'source_start_s': 5, 'side': 'L',
                  'rows': [[.2, None, 100, None, {'hip': [.4, .5], 'knee': [.5, .6]}]]}
        tracks = analysis.saved_pose_tracks('demo', 'video1', result)
        row = tracks['video1']['rows'][0]
        self.assertEqual(row[0], 5.2)
        self.assertEqual(row[1][11], [.4, .5])
        self.assertEqual(row[1][13], [.5, .6])
        self.assertIsNone(row[1][12])

    def test_replaced_front_video_cannot_reuse_stale_skeleton(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'new.mp4'
            path.write_bytes(b'new video')
            result = {'front': {'slot': 'video2', 'file': ['old.mp4', 4]},
                      'poses': {'video2': {'file': ['old.mp4', 4], 'rows': [[0, []]]}}}
            with patch.object(analysis.video_store, 'get_web_path', return_value=path):
                self.assertEqual(analysis.saved_pose_tracks('demo', 'video1', result), {})

    def test_current_front_and_side_tracks_are_both_returned(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'source.mp4'
            path.write_bytes(b'video')
            track = {'file': ['source.mp4', 5], 'rows': [[0, []]]}
            result = {'front': {'slot': 'video2', 'file': ['source.mp4', 5]},
                      'poses': {'video1': track, 'video2': track}}
            with patch.object(analysis.video_store, 'get_web_path', return_value=path):
                found = analysis.saved_pose_tracks('demo', 'video1', result)
                self.assertEqual(set(found), {'video1', 'video2'})
                self.assertNotIn('file', found['video2'])

    def test_old_rider_picture_is_removed_from_response(self):
        self.assertEqual(analysis.saved_stability('demo', {'stability': {
            'front': {'picture': 'data:image/jpeg;base64,old', 'error': 'no signals'}}}),
            {'front': {'error': 'no signals'}})

    def test_front_pose_is_retained_when_stability_measurement_is_insufficient(self):
        rider = np.zeros((2, 17, 3))
        clip = Clip(np.array([0., .04]), 200, 100, [rider], np.zeros((2, 2)), 'CPU')
        result = {'front': {'slot': 'video2', 'lag_s': 0}}
        with patch.object(analysis, 'right_crank', return_value=np.zeros(2)), \
             patch.object(analysis.stability, 'find_front_rider', return_value=rider), \
             patch.object(analysis, 'pose_track', return_value={'rows': [[0, []]]}), \
             patch.object(analysis.stability, 'measure_front', side_effect=ValueError('insufficient')):
            measured = analysis._front(Path('front.mp4'), clip, result)
            self.assertEqual(measured, {'error': 'insufficient'})
            self.assertIn('video2', result['poses'])

    def test_restore_adds_front_pose_even_when_side_skeleton_already_exists(self):
        rider = np.zeros((2, 17, 3))
        clip = Clip(np.array([0., .04]), 200, 100, [rider], np.zeros((2, 2)), 'CPU')
        result = {'rows': [[0]], 'poses': {}, 'skeleton_revision': 'old'}
        front = {'slot': 'video2', 'lag_s': 0}
        from modules.blueprints.analysis.video import people, stability, routes
        with patch.object(routes.video_store, 'latest_video_analysis', return_value=('video1', result)), \
             patch.object(analysis, 'analyzed_front', return_value=front), \
             patch.object(people, 'detect', return_value=clip), \
             patch.object(stability, 'find_front_rider', return_value=rider), \
             patch.object(analysis, 'right_crank', return_value=np.zeros(2)), \
             patch.object(analysis, 'pose_track', return_value={'rows': [[0, []]]}), \
             patch.object(routes.video_store, 'get_web_path', return_value=Path('source.mp4')), \
             patch.object(routes.video_store, 'get_skeleton_path', return_value=Path('existing.mp4')), \
             patch.object(routes.video_store, 'save_video_analysis') as save, \
             patch.object(routes, '_render_skeleton') as render:
            _restore_skeleton('demo', 'videos', lambda *args: None)
            self.assertIn('video2', result['poses'])
            save.assert_called_once()
            render.assert_not_called()


if __name__ == '__main__':
    unittest.main()
