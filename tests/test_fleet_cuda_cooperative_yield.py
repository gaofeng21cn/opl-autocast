"""Tests for cooperative idle ComfyUI VRAM yield in `fleet_cuda_pool`."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
import unittest
from unittest import mock

WORKBENCH_SCRIPTS = Path(__file__).resolve().parents[1] / "runtime/workbench/scripts"
if str(WORKBENCH_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(WORKBENCH_SCRIPTS))

import fleet_cuda_pool as fcp  # noqa: E402


class CooperativeComfyYieldTests(unittest.TestCase):
    def _start_fake_comfy(self, queue_doc: dict):
        free_hits: list[dict] = []

        class ComfyHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path == "/queue":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps(queue_doc).encode("utf-8"))
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                if self.path == "/free":
                    ln = int(self.headers.get("Content-Length", "0"))
                    raw = self.rfile.read(ln) if ln else b"{}"
                    free_hits.append(json.loads(raw.decode("utf-8")))
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"{}")
                    return
                self.send_response(404)
                self.end_headers()

        srv = ThreadingHTTPServer(("127.0.0.1", 0), ComfyHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        return srv, free_hits

    def test_skips_when_active_gpu_lease_exists(self) -> None:
        srv, free_hits = self._start_fake_comfy({"queue_running": [], "queue_pending": []})
        try:
            lease_snap = {
                "leases": [
                    {
                        "node_id": "gaofeng-workstation",
                        "state": "leased",
                        "exclusive_tags": ["gpu-exclusive"],
                    }
                ]
            }
            ok = fcp.try_cooperative_comfy_vram_yield(
                "gaofeng-workstation",
                {"lan_host": "127.0.0.1"},
                lease_snap=lease_snap,
                comfy_port=srv.server_port,
                wait_sec=0.0,
            )
            self.assertFalse(ok)
            self.assertEqual(free_hits, [])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_skips_when_comfy_queue_busy(self) -> None:
        srv, free_hits = self._start_fake_comfy({"queue_running": [[0, "job-1"]], "queue_pending": []})
        try:
            with mock.patch.object(fcp, "_node_confirmed_unleased_gpu", return_value=True):
                ok = fcp.try_cooperative_comfy_vram_yield(
                    "gaofeng-workstation",
                    {"lan_host": "127.0.0.1"},
                    comfy_port=srv.server_port,
                    wait_sec=0.0,
                )
            self.assertFalse(ok)
            self.assertEqual(free_hits, [])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_frees_when_unleased_and_queue_idle(self) -> None:
        srv, free_hits = self._start_fake_comfy({"queue_running": [], "queue_pending": []})
        try:
            with mock.patch.object(fcp, "_node_confirmed_unleased_gpu", return_value=True):
                ok = fcp.try_cooperative_comfy_vram_yield(
                    "gaofeng-workstation",
                    {"lan_host": "127.0.0.1"},
                    comfy_port=srv.server_port,
                    wait_sec=0.0,
                )
            self.assertTrue(ok)
            self.assertEqual(free_hits, [{"unload_models": True, "free_memory": True}])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_fail_open_when_comfy_unreachable(self) -> None:
        with mock.patch.object(fcp, "_node_confirmed_unleased_gpu", return_value=True):
            ok = fcp.try_cooperative_comfy_vram_yield(
                "gaofeng-workstation",
                {"lan_host": "127.0.0.1"},
                comfy_port=1,
                wait_sec=0.0,
            )
        self.assertFalse(ok)


class LanFastScreenServicePortsTests(unittest.TestCase):
    def test_fast_screen_accepts_service_port_when_ssh_port_unreachable(self) -> None:
        route = {"lan_host": "192.0.2.10", "ssh": "gpu-node-a", "lan_ssh": "gpu-node-a-lan"}
        with (
            mock.patch.dict(fcp._FAST_LAN_SCREEN_CACHE, {}, clear=True),
            mock.patch.object(fcp, "_tcp_reachable", side_effect=lambda _h, p, _t: p == 18940),
            mock.patch.object(fcp, "_is_same_ipv4_24_subnet", return_value=True),
        ):
            self.assertEqual(fcp._fast_screen_lan_node("gpu-node-a", route), (True, True))

    def test_fast_screen_returns_offline_when_all_probe_ports_unreachable(self) -> None:
        route = {"lan_host": "192.0.2.10", "ssh": "gpu-node-a", "lan_ssh": "gpu-node-a-lan"}
        with (
            mock.patch.dict(fcp._FAST_LAN_SCREEN_CACHE, {}, clear=True),
            mock.patch.object(fcp, "_tcp_reachable", return_value=False) as m_tcp,
            mock.patch.object(fcp, "_is_same_ipv4_24_subnet", return_value=True),
        ):
            self.assertEqual(fcp._fast_screen_lan_node("gpu-node-a", route), (True, False))
            probed_ports = [call.args[1] for call in m_tcp.call_args_list]
            self.assertEqual(probed_ports, [22, 18940, 18930])

    def test_resolve_fast_ssh_alias_falls_back_to_primary_ssh_when_port_22_closed(self) -> None:
        route = {"lan_host": "192.0.2.10", "ssh": "gpu-node-a", "lan_ssh": "gpu-node-a-lan"}
        with mock.patch.object(fcp, "_tcp_reachable", side_effect=lambda _h, p, _t: p == 18940):
            self.assertEqual(fcp.resolve_fast_ssh_alias("gpu-node-a", route), "gpu-node-a")


if __name__ == "__main__":
    unittest.main()
