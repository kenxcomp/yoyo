"""Transport and credential checks through the real listener and control socket."""
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import os
from pathlib import Path
import socket
import stat
import subprocess

from native_bridge_support import BridgeCase, LockCase, RetryCase, inventory, isolated_fixture


class Headers(BridgeCase):
    def test_only_loopback_and_exact_host_and_origin(self):
        service = self.start_bridge("--dev-origin", "http://127.0.0.1:5173")
        self.assertEqual(service["address"], "127.0.0.1")
        for origin in ("t3code://app", "t3code-dev://app", "http://127.0.0.1:5173"):
            with self.subTest(origin=origin):
                status, headers, _ = self.http("GET", "/v1/health", headers=self.headers(origin=origin))
                self.assertEqual(status, 200)
                normalized = {k.lower(): v for k, v in headers.items()}
                self.assertEqual(normalized["access-control-allow-origin"], origin)
                self.assertEqual(normalized["vary"], "Origin")
                self.assertEqual(normalized["cache-control"], "no-store")
                self.assertEqual(normalized["x-content-type-options"], "nosniff")
        for host in ("localhost", f"localhost:{service['port']}", "127.0.0.1", "127.0.0.1:1"):
            with self.subTest(host=host):
                self.assert_http_error(self.http("GET", "/v1/health", headers={**self.headers(), "Host": host}),
                           403, "host_refused", before_route=True)
        for origin in (None, "t3code://app/", "null", "http://localhost:5173"):
            with self.subTest(origin=origin):
                self.assert_http_error(self.http("GET", "/v1/health", headers=self.headers(origin=origin)),
                           403, "origin_refused", before_route=True)

    def test_credentials_are_checked_before_routes_and_owners(self):
        self.start_bridge()
        for path in ("/v1/retry", "/v1/not-a-route"):
            with self.subTest(path=path):
                before = inventory(self.sandbox)
                self.assert_http_error(self.http("GET", path, headers=self.headers(bearer="wrong")),
                           401, "unauthorized", before_route=True)
                self.assert_http_error(self.http("GET", path), 401, "lease_required", before_route=True)
                self.assertEqual(inventory(self.sandbox), before)
        self.pair()
        self.assert_http_error(self.http("GET", "/v1/not-a-route"), 404, "unknown_route")

    def test_ambiguous_framing_and_repeated_headers(self):
        self.start_bridge()
        headers = self.headers()
        headers.update({"Content-Type": "application/json", "Content-Length": "0", "X-Yoyo-Lease": "sample"})
        for name in headers:
            with self.subTest(header=name):
                connection = http.client.HTTPConnection("127.0.0.1", self.discovery["port"], timeout=8)
                try:
                    connection.putrequest("GET", "/v1/health", skip_host=True, skip_accept_encoding=True)
                    connection.putheader(name, headers[name])
                    for key, value in headers.items():
                        connection.putheader(key, value)
                    connection.endheaders()
                    with connection.getresponse() as response:
                        self.assert_http_error((response.status, {}, json.loads(response.read())),
                                   400, "bad_request", before_route=True)
                finally:
                    connection.close()
        for extra in ({"Content-Length": "invalid"}, {"Content-Length": "1"},
                      {"Transfer-Encoding": "chunked"}):
            with self.subTest(extra=extra):
                self.assert_http_error(self.http("GET", "/v1/health", headers={**self.headers(), **extra}),
                           400, "bad_request", before_route=True)

    def test_preflight_answers_only_approved_requests(self):
        self.start_bridge()
        headers = {**self.headers(bearer=None), "Access-Control-Request-Method": "POST",
                   "Access-Control-Request-Headers": "Authorization, Content-Type, X-Yoyo-Lease"}
        for path in ("/v1/consumer", "/v1/not-a-route"):
            with self.subTest(path=path):
                status, returned, body = self.http("OPTIONS", path, headers=headers)
                self.assertEqual(status, 204)
                self.assertIsNone(body)
                returned = {key.lower(): value for key, value in returned.items()}
                self.assertEqual(returned["access-control-allow-origin"], "t3code://app")
                self.assertEqual(returned["access-control-allow-methods"], "GET, POST")
                self.assertEqual(returned["access-control-allow-headers"],
                                 "authorization, content-type, x-yoyo-lease")
        for changes in ({"Access-Control-Request-Method": "DELETE"},
                        {"Access-Control-Request-Headers": "authorization, x-sample"}):
            with self.subTest(changes=changes):
                self.assert_http_error(self.http("OPTIONS", "/v1/consumer", headers={**headers, **changes}),
                           403, "preflight_refused", before_route=True)

    def test_body_rules_and_limits(self):
        self.start_bridge()
        self.pair()
        headers = self.headers()
        self.assert_http_error(self.http("POST", "/v1/consumer", raw=b"{}", headers=headers),
                   415, "unsupported_media_type")
        headers["Content-Type"] = "application/json"
        cases = [
            (b" " * (256 * 1024 + 1), 413, "too_large"),
            (b'{"version":1,"version":1}', 400, "invalid_request"),
            (b'{"version":NaN}', 400, "invalid_request"),
            (b'{"version":' + b"[" * 34 + b"0" + b"]" * 34 + b"}", 400, "invalid_request"),
            (json.dumps({"version": 1, "instanceId": self.discovery["instanceId"],
                         "consumerId": "sample-consumer", "extra": True}).encode(), 400, "invalid_request"),
        ]
        for body, status, code in cases:
            with self.subTest(code=code, size=len(body)):
                self.assert_http_error(self.http("POST", "/v1/consumer", raw=body, headers=headers), status, code)

    def test_slow_and_parallel_clients_are_bounded(self):
        sample = LockCase()
        self.addCleanup(sample.doCleanups)
        sample.setUp()
        snapshot = sample.store.create_snapshot(label="Sample", prompt="Sample",
                                                source_point={"type": "run", "runId": "sample-run"})
        lock = sample.store.path.with_suffix(".lock")
        marker = sample.observe_lock(lock, count=True)
        target = sample.retry_target()
        service = sample.discovery
        with socket.create_connection(("127.0.0.1", service["port"]), timeout=7) as slow:
            slow.sendall(b"GET /v1/health HTTP/1.1\r\n")
            self.assertEqual(sample.http("GET", "/v1/health")[0], 200)
            with slow.makefile("rb") as stream:
                self.assertTrue(stream.readline().startswith(b"HTTP/1.1 400 "))
        revision = sample.get("retry", **target)["revision"]
        holder = sample.hold_lock(lock)
        before = sample.store.load()

        def rename(label):
            return sample.write_action("retry", "snapshot.rename", target, revision,
                                       {"snapshotId": snapshot["id"], "label": label})

        with ThreadPoolExecutor(max_workers=8) as pool:
            jobs = [pool.submit(rename, f"Sample {index}") for index in range(8)]
            try:
                sample.wait(lambda: len(list(marker.iterdir())) == 8, "Eight owner writes must contend")
                sample.assert_http_error(rename("Ninth request"), 503, "capacity")
                marker.with_name("release-lock-observers").touch()
                for job in jobs:
                    sample.assert_http_error(job.result(), 503, "busy")
                self.assertEqual(sample.store.load(), before)
            finally:
                marker.with_name("release-lock-observers").touch()
                holder.communicate(timeout=10)

        with isolated_fixture(RetryCase) as heavy:
            _, session = heavy.retry_fixture()
            marker, release = heavy.git_barrier((), parallel=True, armed=False)
            target = heavy.retry_target()
            marker.with_name("armed").touch()
            query = {**target, "sessionId": session["id"], "candidateId": "c1"}
            with ThreadPoolExecutor(max_workers=2) as workers:
                jobs = [workers.submit(heavy.http, "GET", "/v1/retry", query=query) for _ in range(2)]
                try:
                    heavy.wait(lambda: marker.exists() and len(list(marker.iterdir())) == 2,
                               "Both admitted candidate reads must reach Git")
                    heavy.assert_http_error(heavy.http("GET", "/v1/retry", query=query), 503, "capacity")
                    self.assertEqual(heavy.http("GET", "/v1/health")[0], 200)
                finally:
                    release.touch()
                for job in jobs:
                    self.assertEqual(job.result()[0], 200)


class Credentials(BridgeCase):
    def test_bearer_without_a_live_lease_reaches_nothing(self):
        self.start_bridge()
        self.assertEqual(self.http("GET", "/v1/health")[0], 200)
        for headers in (self.headers(), self.headers(lease="sample-consumer")):
            with self.subTest(lease_present="X-Yoyo-Lease" in headers):
                self.assert_http_error(self.http("GET", "/v1/contexts", headers=headers),
                           401, "lease_required", before_route=True)
        self.pair()
        self.get("contexts", "missing")
        self.assertTrue(self.control("lease.revoke", instanceId=self.discovery["instanceId"],
                                     lease=self.lease)["ok"])
        self.assert_http_error(self.http("GET", "/v1/contexts"), 401, "lease_required", before_route=True)

    def test_lease_issue_renew_revoke_and_expiry(self):
        self.clock()
        self.start_bridge()
        original = self.pair()
        same_consumer = self.issue()
        self.assertTrue(same_consumer["ok"])
        self.assertNotEqual(original, same_consumer["lease"])
        self.assert_http_error(self.http("GET", "/v1/contexts", headers=self.headers(lease=original)),
                   401, "lease_required", before_route=True)
        fields = {"instanceId": self.discovery["instanceId"], "lease": same_consumer["lease"]}
        self.jump(35)
        self.assertEqual(self.control("lease.renew", **fields)["expiresInSeconds"], 45)
        self.jump(50)
        self.assertEqual(self.http("GET", "/v1/contexts", headers=self.headers(lease=fields["lease"]))[0], 200)
        self.jump(81)
        self.assert_http_error(self.http("GET", "/v1/contexts", headers=self.headers(lease=fields["lease"])),
                   401, "lease_required", before_route=True)
        for op in ("lease.revoke", "lease.renew"):
            self.assertEqual(self.control(op, **fields)["error"]["code"], "lease_required")
        for index in range(8):
            self.assertTrue(self.issue(f"consumer-{index}")["ok"])
        self.assertEqual(self.issue("consumer-extra")["error"]["code"], "capacity")

    def test_lease_needs_the_configured_frontend_and_instance(self):
        self.start_bridge()
        self.frontend_digest = "0" * 64
        self.assertEqual(self.issue()["error"]["code"], "frontend_not_configured")
        self.frontend()
        for fields, expected in (({"frontendDigest": "0" * 64}, "frontend_changed"),
                                 ({"instanceId": "another-instance"}, "instance_changed"),
                                 ({"consumerId": "x"}, "invalid_request")):
            with self.subTest(fields=fields):
                self.assertEqual(self.issue(**fields)["error"]["code"], expected)
        self.assertTrue(self.issue()["ok"])

    def test_no_secret_in_output_arguments_environment_errors_or_files(self):
        service = self.start_bridge()
        self.pair()
        secrets = [self.discovery["bearer"].encode(), self.lease.encode()]
        outputs = [self.bridge_run(command).stdout.encode() for command in ("status", "capability", "start")]
        outputs.append(subprocess.check_output(["ps", "eww", "-p", str(service["pid"])]))
        outputs.append(json.dumps(self.http("GET", "/v1/no-route")).encode())
        outputs.extend(path.read_bytes() for path in self.home.rglob("*")
                       if path.is_file() and path != self.discovery_file)
        self.assertFalse(any(secret in output for secret in secrets for output in outputs),
                         "A bridge secret escaped into observable output or storage")

    def test_discovery_modes_owners_symlinks_and_git_checkouts(self):
        self.start_bridge()
        for path, mode in ((self.runtime_directory, 0o700), (self.discovery_file, 0o600),
                           (Path(self.discovery["controlSocket"]), 0o600)):
            with self.subTest(entry=path.name):
                info = path.lstat()
                self.assertEqual(info.st_uid, os.getuid())
                self.assertEqual(stat.S_IMODE(info.st_mode), mode)
                self.assertFalse(path.is_symlink())

        with isolated_fixture(BridgeCase) as checkout:
            checkout.home = checkout.repo("checkout-home")
            checkout.bridge_env.update(HOME=str(checkout.home), XDG_CONFIG_HOME=str(checkout.home / ".config"))
            rejected = checkout.bridge_command("start", outcome="failed", code=1)
            self.assertEqual(rejected["reason"], "runtime_directory_unsafe")
        with isolated_fixture(BridgeCase) as linked:
            linked.start_bridge()
            outside = linked.sandbox / "valid-discovery"
            original = linked.discovery_file.read_bytes()
            linked.discovery_file.rename(outside)
            linked.discovery_file.symlink_to(outside)
            try:
                result = linked.bridge_run("status")
                self.assertNotEqual(json.loads(result.stdout)["outcome"], "running",
                                    "The service must refuse a symlink even when it names valid discovery data")
                self.assertEqual(outside.read_bytes(), original)
                linked.bridge_run("start")
                self.assertEqual(outside.read_bytes(), original)
            finally:
                if linked.discovery_file.is_symlink():
                    linked.discovery_file.unlink()
                if not linked.discovery_file.exists():
                    outside.rename(linked.discovery_file)
        with isolated_fixture(BridgeCase) as foreign:
            directory = foreign.runtime_directory
            directory.mkdir(mode=0o700, parents=True)
            info = directory.stat()
            foreign.bridge_env["SAMPLE_FOREIGN_STAT"] = f"{info.st_dev}:{info.st_ino}"
            foreign.install_shim("""
import os
from functools import wraps
identity = tuple(map(int, os.environ['SAMPLE_FOREIGN_STAT'].split(':')))
def foreign_owner(stat):
    @wraps(stat)
    def wrapped(*args, **kwargs):
        value = stat(*args, **kwargs)
        if (value.st_dev, value.st_ino) != identity:
            return value
        fields = list(value)
        fields[4] = os.getuid() + 1
        return os.stat_result(fields)
    return wrapped
os.stat = foreign_owner(os.stat)
os.lstat = foreign_owner(os.lstat)
os.fstat = foreign_owner(os.fstat)
""")
            rejected = foreign.bridge_command("start", outcome="failed", code=1)
            self.assertEqual(rejected["reason"], "runtime_directory_unsafe")

    def test_interrupted_publication_is_recovered(self):
        import signal

        marker, release = self.replace_barrier(self.discovery_file)
        with ThreadPoolExecutor(max_workers=1) as pool:
            run = pool.submit(self.bridge_run, "start")
            try:
                self.wait(lambda: marker.exists() or run.done(), "Start must reach private publication staging")
                if run.done() and not marker.exists():
                    self.assertEqual(json.loads(run.result().stdout)["outcome"], "started",
                                     "Start must launch a service that publishes discovery")
                self.assertFalse(self.discovery_file.exists())
                os.kill(int(marker.read_text()), signal.SIGKILL)
            finally:
                release.touch()
            self.assertEqual(json.loads(run.result().stdout)["outcome"], "failed")
        self.start_bridge()
        self.assertEqual(self.control("status")["service"]["instanceId"], self.discovery["instanceId"])
        bearer = self.discovery["bearer"].encode()
        self.assertFalse(any(bearer in path.read_bytes() for path in self.runtime_directory.iterdir()
                             if path.is_file() and path != self.discovery_file))
