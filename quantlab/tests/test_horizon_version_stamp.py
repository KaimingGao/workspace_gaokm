"""Horizon 版本名时间戳：UTC fitted_at → 本地短戳（源码契约 + 本地换算对照）。"""

from __future__ import annotations

import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "web" / "static" / "js" / "quant" / "horizon_version_ui.js"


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
