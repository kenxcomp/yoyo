"""Capability reason precedence and renderer liveness."""
import time
from unittest.mock import patch

from native_bridge_support import BridgeCase, CONSUMER, inventory, write_json


class Detecting(BridgeCase):
    def capability(self, reason):
        result = self.bridge_command("capability", outcome="capability", timeout=4)
        self.assertEqual(result["mode"], "embedded" if reason == "connected" else "fallback")
        self.assertEqual(result["reason"], reason)
        self.assertEqual(result["contractVersion"], 1)
        return result

    def hello(self):
        response = self.http("POST", "/v1/consumer", payload={
            "version": 1, "instanceId": self.discovery["instanceId"], "consumerId": CONSUMER,
        })
        self.assertEqual(response[0], 200)
        self.assertEqual(response[2]["data"]["helloExpiresInSeconds"], 45)

    def test_one_case_for_each_reason(self):
        with self.subTest(reason="runtime_unknown"):
            self.capability("runtime_unknown")
            self.runtime(pid=0)
            self.capability("runtime_unknown")
            self.runtime(started="2000-01-01T00:00:00Z")
            self.capability("runtime_unknown")
        with self.subTest(reason="version_unknown"):
            self.runtime("not-a-version")
            self.capability("version_unknown")
        with self.subTest(reason="version_unsupported"):
            self.runtime("0.1.16")
            self.capability("version_unsupported")
        self.runtime()
        with self.subTest(reason="frontend_not_configured"):
            self.capability("frontend_not_configured")
            write_json(self.t3home / "userdata/desktop-settings.json", {"customFrontend": None})
            self.capability("frontend_not_configured")
        with self.subTest(reason="frontend_unknown"):
            write_json(self.t3home / "userdata/desktop-settings.json", {"customFrontend": "invalid"})
            self.capability("frontend_unknown")
        frontend = self.frontend()
        manifest = self.sandbox / "frontend/yoyo-frontend.json"
        with self.subTest(reason="other_frontend"):
            manifest.unlink()
            self.capability("other_frontend")
            write_json(manifest, {"appId": "sample-other"})
            self.capability("other_frontend")
        self.frontend(frontend)
        write_json(manifest, {"appId": "yoyo-t3-frontend"})
        with self.subTest(reason="service_unavailable"):
            self.capability("service_unavailable")
        self.start_bridge()
        with self.subTest(reason="consumer_not_connected"):
            self.capability("consumer_not_connected")
            self.frontend({"server": "http://127.0.0.1:5173", "publicKey": "sample"})
            self.capability("consumer_not_connected")
        self.frontend(frontend)
        with self.subTest(reason="contract_mismatch"):
            self.assertTrue(self.issue(version=2)["ok"])
            self.capability("contract_mismatch")
        self.pair()
        with self.subTest(reason="connected"):
            self.hello()
            self.capability("connected")
        with self.subTest(reason="connection_expired"):
            self.assertTrue(self.control("lease.revoke", instanceId=self.discovery["instanceId"],
                                         lease=self.lease)["ok"])
            self.capability("connection_expired")

    def test_versions(self):
        self.frontend()
        cases = (
            ("0.1.16", "version_unsupported", False),
            ("0.1.17-beta.1", "version_unsupported", False),
            ("0.1.17", "service_unavailable", True),
            ("0.1.17+sample", "service_unavailable", True),
            ("0.1.18", "service_unavailable", True),
            ("0.2.0", "service_unavailable", True),
            ("0.01.17", "version_unknown", False),
        )
        for version, reason, supported in cases:
            with self.subTest(version=version):
                self.runtime(version)
                result = self.capability(reason)["t3"]
                self.assertEqual(result["version"], None if reason == "version_unknown" else version)
                self.assertEqual(result["supported"], supported)
                self.assertEqual(result["minimum"], "0.1.17")

    def test_only_a_live_lease_and_hello_connect(self):
        self.runtime()
        self.clock()
        self.start_bridge()
        self.pair()
        self.capability("consumer_not_connected")
        body = {"version": 1, "instanceId": self.discovery["instanceId"], "consumerId": "another-consumer"}
        self.assert_http_error(self.http("POST", "/v1/consumer", payload=body), 409, "consumer_mismatch")
        self.hello()
        self.capability("connected")
        self.jump(40)
        self.assertTrue(self.control("lease.renew", instanceId=self.discovery["instanceId"],
                                     lease=self.lease)["ok"])
        self.jump(46)
        self.capability("connection_expired")
        self.hello()
        self.capability("connected")
        self.jump(86)
        self.capability("connection_expired")

    def test_detection_is_fast_and_changes_nothing(self):
        self.runtime()
        self.frontend()
        bin_dir = self.sandbox / "bin"
        bin_dir.mkdir()
        executable = bin_dir / "t3"
        executable.write_text("#!/bin/sh\nexec /bin/sleep 12\n")
        executable.chmod(0o700)
        before = inventory(self.sandbox)
        path = str(bin_dir) + ":" + self.bridge_env["PATH"]
        begun = time.monotonic()
        with patch.dict(self.bridge_env, {"PATH": path}):
            result = self.capability("service_unavailable")
        self.assertLess(time.monotonic() - begun, 3)
        self.assertIsNone(result["t3"]["installedVersion"])
        self.assertEqual(inventory(self.sandbox), before)
