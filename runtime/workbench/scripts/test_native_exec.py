#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Regression tests for SE-R1 native_exec bidirectional pipe handling."""
from __future__ import annotations

import sys
import time
import unittest

from workbench_core import native_exec


class NativeExecPipeTest(unittest.TestCase):
    def test_large_binary_stdin_stdout_no_64kb_pipe_deadlock(self) -> None:
        payload = b"A" * (1024 * 1024)
        echo_cmd = [sys.executable, "-c", "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"]
        res = native_exec.run_native_cmd(
            echo_cmd,
            input_data=payload,
            text=False,
            timeout_sec=10.0,
            check=True,
        )
        self.assertEqual(res.stdout, payload)
        out = native_exec.check_output_compat(
            echo_cmd,
            input=payload,
            stderr=native_exec.PIPE_SENTINEL,
            timeout=10.0,
        )
        self.assertEqual(out, payload)

    def test_large_stdin_timeout_reaps_process_group(self) -> None:
        payload = b"B" * (1024 * 1024)
        t0 = time.monotonic()
        with self.assertRaises(native_exec.NativeTimeoutError):
            native_exec.run_native_cmd(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                input_data=payload,
                text=False,
                timeout_sec=0.4,
            )
        self.assertLess(time.monotonic() - t0, 3.0)


if __name__ == "__main__":
    unittest.main()
