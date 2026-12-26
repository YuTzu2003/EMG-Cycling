import io
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from app import app
from modules.blueprints.analysis.video.routes import upload_session_data
from modules.services import normalized_sessions, video_store


class SessionDataUploadTests(unittest.TestCase):
    def setUp(self):
        self.found = ({"patient_id": "P1"}, {"baselines": {"1": {"rms_mv": 2}}})

    def request_upload(self, data):
        with app.test_request_context('/sessions/demo/data/upload', method='POST', data=data):
            return upload_session_data('demo')

    def test_empty_and_invalid_uploads_never_change_data(self):
        for data in ({}, {"video1": (io.BytesIO(b'bad'), 'bad.txt')},
                     {"pedal": (io.BytesIO(b'bad'), 'bad.txt')}):
            with self.subTest(data=list(data)), \
                 patch.object(normalized_sessions, 'load_session', return_value=self.found), \
                 patch.object(normalized_sessions, 'supplement') as supplement, \
                 patch.object(video_store, 'save_uploads') as videos:
                self.assertEqual(self.request_upload(data).status_code, 302)
                supplement.assert_not_called()
                videos.assert_not_called()

    def test_video_only_does_not_replace_csv(self):
        release = MagicMock()
        with patch.object(normalized_sessions, 'load_session', return_value=self.found), \
             patch.object(normalized_sessions, 'supplement') as supplement, \
             patch.object(video_store, 'save_uploads') as videos, \
             patch('modules.services.video_jobs.claim', return_value=release):
            self.request_upload({'video2': (io.BytesIO(b'video'), 'front.mp4')})
            supplement.assert_not_called()
            self.assertEqual(set(videos.call_args.args[1]), {'video2'})
            release.assert_not_called()  # The video worker now owns the lock.

    def test_csv_only_releases_lock_and_leaves_videos_untouched(self):
        release = MagicMock()
        with patch.object(normalized_sessions, 'load_session', return_value=self.found), \
             patch('modules.services.patients.get_patient', return_value={}), \
             patch('modules.blueprints.analysis.emg.importers.build_recording',
                   return_value=({'emg': []}, {'emg': ('emg.csv', b'csv')})), \
             patch.object(normalized_sessions, 'supplement') as supplement, \
             patch.object(video_store, 'save_uploads') as videos, \
             patch('modules.services.video_jobs.claim', return_value=release):
            self.request_upload({'emg': (io.BytesIO(b'csv'), 'emg.csv')})
            supplement.assert_called_once()
            videos.assert_not_called()
            release.assert_called_once()

    def test_csv_and_two_videos_share_one_submission(self):
        with patch.object(normalized_sessions, 'load_session', return_value=self.found), \
             patch('modules.services.patients.get_patient', return_value={}), \
             patch('modules.blueprints.analysis.emg.importers.build_recording',
                   return_value=({'pedal': []}, {'pedal': ('pedal.csv', b'csv')})), \
             patch.object(normalized_sessions, 'supplement') as supplement, \
             patch.object(video_store, 'save_uploads') as videos, \
             patch('modules.services.video_jobs.claim', return_value=MagicMock()):
            self.request_upload({'pedal': (io.BytesIO(b'csv'), 'pedal.csv'),
                                 'video1': (io.BytesIO(b'v1'), 'side.mp4'),
                                 'video2': (io.BytesIO(b'v2'), 'front.mov')})
            self.assertEqual(set(supplement.call_args.args[2]), {'pedal'})
            self.assertEqual(set(videos.call_args.args[1]), {'video1', 'video2'})

    def test_partial_csv_preserves_other_tables_baselines_and_files(self):
        connection = MagicMock()
        cursor = connection.__enter__.return_value.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = (7, datetime.now(timezone.utc))
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            original = folder / 'emg.csv'
            original.write_bytes(b'keep original')
            with patch.object(normalized_sessions, 'session_directory', return_value=folder), \
                 patch.object(normalized_sessions.pg, 'connect', return_value=connection), \
                 patch.object(normalized_sessions, 'invalidate_analysis_cache'), \
                 patch.object(normalized_sessions, '_write_streams') as write:
                normalized_sessions.supplement('demo', {'pedal': []}, {'pedal': ('new.csv', b'csv')})
                self.assertEqual(write.call_args.args[-1], {'pedal'})
                deleted = [call.args[0] for call in cursor.execute.call_args_list
                           if call.args[0].startswith('DELETE')]
                self.assertEqual(deleted, ['DELETE FROM pedal_sample WHERE session_id = %s'])
                self.assertEqual(original.read_bytes(), b'keep original')

    def test_two_videos_queue_together_and_hold_lock_until_completion(self):
        release, executor = MagicMock(), MagicMock()
        with tempfile.TemporaryDirectory() as temp, \
             patch.object(video_store, '_videos_dir', return_value=Path(temp)), \
             patch.object(video_store, '_write_job'), \
             patch.object(video_store, '_EXECUTOR', executor):
            from werkzeug.datastructures import FileStorage
            uploads = {slot: FileStorage(io.BytesIO(b'video'), filename=f'{slot}.mp4')
                       for slot in video_store.SLOTS}
            result = video_store.save_uploads('demo', uploads, release=release)
            self.assertEqual(len(result), 2)
            self.assertEqual(len(executor.submit.call_args.args[2]), 2)
            release.assert_not_called()
            executor.submit.return_value.add_done_callback.call_args.args[0](None)
            release.assert_called_once()

    def test_stream_writer_preserves_time_values_and_skips_omitted_streams(self):
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        cursor = MagicMock()
        copies = [MagicMock() for _ in range(3)]
        cursor.copy.side_effect = copies
        document = {'emg': [{'slot': 1, 'time_s': 1, 'rms_mv': 3}],
                    'pedal': [{'time_s': 2, 'power_w': 100}],
                    'trainer': [{'time_s': 3, 'power_watts': 200}]}
        normalized_sessions._write_streams(cursor, 7, document, start, {'pedal'})
        copies[0].__enter__.return_value.write_row.assert_not_called()
        copies[2].__enter__.return_value.write_row.assert_not_called()
        row = copies[1].__enter__.return_value.write_row.call_args.args[0]
        self.assertEqual((row[0] - start).total_seconds(), 2)
        self.assertEqual(row[1:3], (7, 100))

    def test_failed_csv_write_removes_staged_file_but_preserves_original(self):
        connection = MagicMock()
        cursor = connection.__enter__.return_value.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = (7, datetime.now(timezone.utc))
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            original = folder / 'emg.csv'
            original.write_bytes(b'original')
            with patch.object(normalized_sessions, 'session_directory', return_value=folder), \
                 patch.object(normalized_sessions.pg, 'connect', return_value=connection), \
                 patch.object(normalized_sessions, 'invalidate_analysis_cache'), \
                 patch.object(normalized_sessions, '_write_streams', side_effect=ValueError('bad CSV')):
                with self.assertRaises(ValueError):
                    normalized_sessions.supplement('demo', {}, {'pedal': ('new.csv', b'csv')})
                self.assertEqual(list(folder.iterdir()), [original])
                self.assertEqual(original.read_bytes(), b'original')


if __name__ == '__main__':
    unittest.main()
