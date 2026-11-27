"""Horizon 版本名时间戳：UI 本地短戳 + HT run_id 墙钟契约。"""

from __future__ import annotations

import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "web" / "static" / "js" / "quant" / "horizon_version_ui.js"
FACTORS = ROOT / "quant" / "services" / "quant_service_factors.py"
HT_DESK = ROOT / "core" / "research" / "horizon_ht_desk.py"


class HorizonVersionStampTests(unittest.TestCase):
    def test_source_uses_local_date_not_naive_iso_slice(self) -> None:
        text = UI.read_text(encoding="utf-8")
        self.assertIn("export function shortStamp", text)
        self.assertIn("export function localFitStamp", text)
        # shortStamp 复用 localFitStamp，禁止只靠 ISO 字符串 slice 当本地时间
        self.assertIn("const full = localFitStamp(raw)", text)
        self.assertIn("new Date(s)", text)
        self.assertIn("d.getHours()", text)
        self.assertIn("勿直接 slice", text)

    def test_ht_run_id_uses_local_wall_clock_like_arm_t(self) -> None:
        """Horizon·T 版本名对齐 Arm·T：本地 strftime，禁止 UTC %Y%m%dT 进 run_id。"""
        factors = FACTORS.read_text(encoding="utf-8")
        desk = HT_DESK.read_text(encoding="utf-8")
        self.assertIn('strftime("%Y-%m-%dT%H:%M:%S")', factors)
        self.assertIn('strftime("%Y%m%d%H%M%S")', factors)
        self.assertIn("started_at.replace(':', '').replace('-', '')", factors)
        self.assertNotIn(
            'datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")',
            factors,
        )
        self.assertIn('strftime("%Y-%m-%dT%H:%M:%S")', desk)
        self.assertNotIn("datetime.now(timezone.utc).isoformat()", desk)

    def test_ht_desk_dropped_raw_minute_seq_helpers(self) -> None:
        """裸 5m 序列路径已退役；只保留 α_τh compact 序列。"""
        desk = HT_DESK.read_text(encoding="utf-8")
        for dead in (
            "def collect_minute_bars_by_code",
            "def _feats_from_path",
            "def _minute_feat_row",
            "def _path_open_to_tau",
            "HT_SESSION_OPEN_HM",
            "minute_bars_by_code",
        ):
            self.assertNotIn(dead, desk)

    def test_local_clock_differs_from_utc_wall_for_sample_iso(self) -> None:
        """系统时区非 UTC 时，本地短戳 ≠ ISO 墙钟切片（与 UI Date 算法一致）。"""
        proc = subprocess.run(
            [
                "node",
                "-e",
                r"""
const iso='2026-11-26T18:22:41Z';
const d=new Date(iso);
const p=n=>String(n).padStart(2,'0');
const local=`${p(d.getMonth()+1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
const naive=`${iso.slice(5,10)} ${iso.slice(11,16)}`;
const offset=d.getTimezoneOffset();
if(offset===0){
  // 机器在 UTC：两种算法重合，只确认可解析
  if(local!==naive){console.error('utc machine mismatch', local, naive); process.exit(2);}
  console.log('ok-utc', local);
  process.exit(0);
}
if(local===naive){console.error('expected local!=naive', local); process.exit(3);}
console.log('ok', local, '!=', naive);
""",
            ],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        self.assertTrue(proc.stdout.strip().startswith("ok"), proc.stdout)


if __name__ == "__main__":
    unittest.main()
