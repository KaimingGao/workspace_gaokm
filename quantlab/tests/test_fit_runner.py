"""子进程拟合协议：spec / 进度 / 结果文件与开关解析。"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest import mock

from core.research import fit_runner as fr


class TestFitRunner(unittest.TestCase):
    def test_subprocess_flag(self):
        with mock.patch.dict(os.environ, {"QUANTLAB_FIT_SUBPROCESS": "1"}):
            self.assertTrue(fr.fit_subprocess_enabled())
        with mock.patch.dict(os.environ, {"QUANTLAB_FIT_SUBPROCESS": "0"}):
            self.assertFalse(fr.fit_subprocess_enabled())
        with mock.patch.dict(os.environ, {"QUANTLAB_FIT_SUBPROCESS": ""}):
            self.assertFalse(fr.fit_subprocess_enabled())

    def test_lgb_threads_clamped(self):
        with mock.patch.dict(os.environ, {"QUANTLAB_FIT_LGB_THREADS": "6"}):
            self.assertEqual(fr.fit_lgb_threads(), 6)
        with mock.patch.dict(os.environ, {"QUANTLAB_FIT_LGB_THREADS": "99"}):
            self.assertEqual(fr.fit_lgb_threads(), 8)
        with mock.patch.dict(os.environ, {"QUANTLAB_FIT_LGB_THREADS": "bad"}):
            self.assertEqual(fr.fit_lgb_threads(), fr.DEFAULT_FIT_LGB_THREADS)

    def test_prepare_roundtrip_and_cleanup(self):
        with tempfile.TemporaryDirectory() as td, mock.patch(
            "core.paths.JOBS_DIR", td
        ):
            spec = fr.prepare_fit_job(
                "roll-gate", "jid1", task="roll_gate", params={"folds": 3}
            )
            folder = os.path.join(td, "fit_jobs", "roll-gate_jid1")
            self.assertTrue(os.path.isfile(os.path.join(folder, "spec.json")))
            self.assertEqual(spec["params"], {"folds": 3})
            with open(spec["progress_path"], "w", encoding="utf-8") as f:
                json.dump({"current": 2, "total": 3, "message": "折 2"}, f)
            self.assertEqual(fr.read_progress(spec)["current"], 2)
            with open(spec["result_path"], "w", encoding="utf-8") as f:
                json.dump({"success": True}, f)
            self.assertTrue(fr.read_result(spec)["success"])
            fr.request_cancel(spec)
            self.assertTrue(os.path.isfile(spec["cancel_path"]))
            fr.cleanup_fit_job(spec)
            self.assertFalse(os.path.isfile(spec["result_path"]))
            self.assertFalse(os.path.isfile(os.path.join(folder, "spec.json")))

    def test_run_child_writes_result(self):
        with tempfile.TemporaryDirectory() as td, mock.patch(
            "core.paths.JOBS_DIR", td
        ), mock.patch.dict(os.environ, {"QUANTLAB_FIT_SUBPROCESS": "0"}):
            spec = fr.prepare_fit_job(
                "roll-gate", "jid2", task="roll_gate", params={"folds": 1}
            )
            fake = {"success": True, "task": "roll_gate", "folds": []}
            with mock.patch(
                "core.research.roll_gate.run_roll_gate", return_value=fake
            ) as run:
                rc = fr.run_child(spec)
            self.assertEqual(rc, 0)
            self.assertEqual(fr.read_result(spec), fake)
            self.assertTrue(run.called)

    def test_exit_error_sigsegv_text(self):
        spec = {"log_path": "/nonexistent/child.log"}
        text = fr.exit_error_text(spec, -11)
        self.assertIn("SIGSEGV", text)
        self.assertIn("Web", text)


if __name__ == "__main__":
    unittest.main()
