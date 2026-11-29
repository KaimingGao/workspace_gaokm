"""LightGBM / torch 双份 libomp：只测 rpath 解析，不改 venv。"""

from __future__ import annotations

import os
import tempfile
import unittest

from core.libomp_pin import pin_lightgbm_libomp, plan_libomp_rpath, rpaths_from_otool

_OTOOL_STALE = """
          cmd LC_RPATH
      cmdsize 48
         path /opt/homebrew/opt/libomp/lib (offset 12)
          cmd LC_RPATH
      cmdsize 40
         path /opt/local/lib/libomp (offset 12)
          cmd LC_LOAD_DYLIB
      cmdsize 48
         name @rpath/libomp.dylib (offset 24)
"""

_OTOOL_PINNED = """
          cmd LC_RPATH
      cmdsize 112
         path /venv/torch/lib (offset 12)
"""


class LibompPinTests(unittest.TestCase):
    def test_parser_keeps_only_rpath_entries(self) -> None:
        self.assertEqual(
            rpaths_from_otool(_OTOOL_STALE),
            ["/opt/homebrew/opt/libomp/lib", "/opt/local/lib/libomp"],
        )

    def test_stale_rpaths_move_to_torch(self) -> None:
        add, delete = plan_libomp_rpath(
            rpaths_from_otool(_OTOOL_STALE),
            "/venv/torch/lib",
        )
        self.assertTrue(add)
        self.assertEqual(
            delete,
            ["/opt/homebrew/opt/libomp/lib", "/opt/local/lib/libomp"],
        )

    def test_already_pinned_is_a_noop(self) -> None:
        add, delete = plan_libomp_rpath(
            rpaths_from_otool(_OTOOL_PINNED),
            "/venv/torch/lib",
        )
        self.assertFalse(add)
        self.assertEqual(delete, [])

    def test_torch_rpath_already_present_only_deletes_stale(self) -> None:
        rpaths = ["/venv/torch/lib", "/opt/homebrew/opt/libomp/lib"]
        add, delete = plan_libomp_rpath(rpaths, "/venv/torch/lib")
        self.assertFalse(add)
        self.assertEqual(delete, ["/opt/homebrew/opt/libomp/lib"])

    def test_missing_venv_does_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            pin_lightgbm_libomp(root)
            self.assertFalse(os.path.isdir(os.path.join(root, ".venv")))
