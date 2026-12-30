import io
import unittest
from unittest.mock import Mock, patch

from modules.services import worker_process


class WorkerProcessTests(unittest.TestCase):
    def test_existing_worker_is_shared_and_not_stopped(self):
        worker = worker_process.WorkerProcess(io.StringIO())
        with patch.object(worker_process.job_queue, 'available', return_value=True), \
             patch.object(worker_process.subprocess, 'Popen') as spawn, \
             patch.object(worker_process.job_queue, 'leave') as leave:
            worker.ensure_running()
            worker.stop()
        spawn.assert_not_called()
        leave.assert_not_called()

    def test_starts_once_and_restarts_exited_worker(self):
        first, second = Mock(), Mock()
        first.poll.return_value = None
        second.poll.return_value = None
        worker = worker_process.WorkerProcess(io.StringIO())
        with patch.object(worker_process.job_queue, 'available', return_value=False), \
             patch.object(worker_process.subprocess, 'Popen', side_effect=[first, second]) as spawn, \
             patch.object(worker_process.job_queue, 'leave') as leave:
            worker.ensure_running()
            first_id = worker.worker_id
            worker.ensure_running()
            self.assertEqual(spawn.call_count, 1)
            first.poll.return_value = 1
            worker.ensure_running()
            self.assertEqual(spawn.call_count, 2)
            self.assertNotEqual(first_id, worker.worker_id)
            leave.assert_called_once_with(first_id)
            self.assertEqual(spawn.call_args.kwargs['env']['EMG_MANAGED_WORKER_ID'], worker.worker_id)
            self.assertEqual(spawn.call_args.args[0][-1], str(worker_process.ROOT / 'worker.py'))

    def test_shutdown_stops_only_owned_process_and_clears_heartbeat(self):
        worker = worker_process.WorkerProcess(io.StringIO())
        process = Mock(pid=1234)
        process.poll.return_value = None
        worker.process, worker.worker_id = process, 'owned-worker'
        with patch.object(worker_process.os, 'name', 'nt'), \
             patch.object(worker_process.subprocess, 'CREATE_NO_WINDOW', 0, create=True), \
             patch.object(worker_process.subprocess, 'run') as stop, \
             patch.object(worker_process.job_queue, 'leave') as leave:
            worker.stop()
        self.assertEqual(stop.call_args.args[0], ['taskkill', '/PID', '1234', '/T', '/F'])
        leave.assert_called_once_with('owned-worker')
        process.wait.assert_called_once_with(timeout=10)
        self.assertTrue(worker.stopped.is_set())


if __name__ == '__main__':
    unittest.main()
