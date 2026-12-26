"""Run with: python3 -m unittest discover -s tests (no network needed)."""
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import witness as w  # noqa: E402

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)


def ago(minutes):
    return (NOW - timedelta(minutes=minutes)).isoformat()


class Recorder:
    def __init__(self, ok=True):
        self.sent = []
        self.ok = ok

    def __call__(self, level, title, message):
        self.sent.append(level)
        return self.ok


def run(state, up, quiet=False, rec=None):
    rec = rec or Recorder()
    out = w.step({**w.DEFAULT_STATE, **state}, up, lambda: quiet, rec, NOW, 15)
    return out, rec


class Transitions(unittest.TestCase):
    def test_first_failure_starts_clock_without_alert(self):
        out, rec = run({}, False)
        self.assertEqual(out["first_failure_at"], NOW.isoformat())
        self.assertEqual(rec.sent, [])

    def test_alerts_once_after_threshold(self):
        out, rec = run({"first_failure_at": ago(16)}, False)
        self.assertEqual(rec.sent, ["failure"])
        self.assertTrue(out["alerted"])
        out, rec = run(out, False)
        self.assertEqual(rec.sent, [])

    def test_under_threshold_does_not_alert(self):
        _, rec = run({"first_failure_at": ago(10)}, False)
        self.assertEqual(rec.sent, [])

    def test_failed_send_is_retried_next_run(self):
        out, rec = run({"first_failure_at": ago(20)}, False, rec=Recorder(ok=False))
        self.assertFalse(out["alerted"])
        out, rec = run(out, False)
        self.assertEqual(rec.sent, ["failure"])

    def test_recovery_sends_once_and_resets(self):
        out, rec = run({"first_failure_at": ago(40), "alerted": True}, True)
        self.assertEqual(rec.sent, ["success"])
        self.assertEqual(out, w.DEFAULT_STATE)

    def test_failed_recovery_send_is_retried(self):
        out, _ = run({"first_failure_at": ago(40), "alerted": True}, True, rec=Recorder(ok=False))
        self.assertTrue(out["alerted"])

    def test_up_with_no_outage_sends_nothing(self):
        out, rec = run({}, True)
        self.assertEqual(rec.sent, [])
        self.assertEqual(out, w.DEFAULT_STATE)


class QuietHandling(unittest.TestCase):
    def test_quiet_holds_clock_at_zero(self):
        out, rec = run({"first_failure_at": ago(20)}, False, quiet=True)
        self.assertEqual(rec.sent, [])
        self.assertIsNone(out["first_failure_at"])

    def test_after_window_needs_full_threshold(self):
        out, _ = run({"first_failure_at": ago(20)}, False, quiet=True)
        out, rec = run(out, False, quiet=False)
        self.assertEqual(rec.sent, [])

    def test_already_alerted_outage_is_not_silenced_by_quiet(self):
        out, rec = run({"first_failure_at": ago(40), "alerted": True}, True, quiet=True)
        self.assertEqual(rec.sent, ["success"])

    def test_quiet_not_read_when_up(self):
        called = []
        w.step(dict(w.DEFAULT_STATE), True, lambda: called.append(1) or True, Recorder(), NOW, 15)
        self.assertEqual(called, [])


class FakeResponse:
    def __init__(self, body, status=200):
        self.status = status
        self._body = json.dumps(body).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Probes(unittest.TestCase):
    def patch(self, **kw):
        return mock.patch.object(w.urllib.request, "urlopen", **kw)

    def test_awake_true_is_up(self):
        with self.patch(return_value=FakeResponse({"awake": True})):
            self.assertTrue(w.check_ramone("https://s.test/", delay=0))

    def test_awake_false_or_error_is_down(self):
        with self.patch(return_value=FakeResponse({"awake": False})):
            self.assertFalse(w.check_ramone("https://s.test/", delay=0))
        with self.patch(return_value=FakeResponse({"awake": True}, status=503)):
            self.assertFalse(w.check_ramone("https://s.test/", delay=0))
        with self.patch(side_effect=urllib.error.URLError("x")):
            self.assertFalse(w.check_ramone("https://s.test/", delay=0))

    def test_retry_recovers_from_single_blip(self):
        seq = [urllib.error.URLError("x"), FakeResponse({"awake": True})]
        with self.patch(side_effect=seq):
            self.assertTrue(w.check_ramone("https://s.test/", delay=0))

    def test_quiet_window_parsing(self):
        future = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat().replace("+00:00", "Z")
        with self.patch(return_value=FakeResponse({"quiet_until": future})):
            self.assertTrue(w.quiet_window_active("https://s.test/"))
        for body in ({"quiet_until": ago(5)}, {"quiet_until": None}, {}, {"quiet_until": "nope"},
                     {"quiet_until": "2099-01-01T00:00:00"}):
            with self.patch(return_value=FakeResponse(body)):
                self.assertFalse(w.quiet_window_active("https://s.test/"))
        with self.patch(return_value=FakeResponse({"quiet_until": future}, status=500)):
            self.assertFalse(w.quiet_window_active("https://s.test/"))
        with self.patch(side_effect=urllib.error.URLError("x")):
            self.assertFalse(w.quiet_window_active("https://s.test/"))

    def test_notify_payload_and_auth(self):
        captured = {}

        def fake(req, timeout):
            captured["req"] = req
            return FakeResponse({})

        with self.patch(side_effect=fake):
            self.assertTrue(w.send_notify("https://n.test/x", "tok", "failure", "T", "M"))
        req = captured["req"]
        self.assertEqual(req.get_header("Authorization"), "Bearer tok")
        self.assertEqual(json.loads(req.data)["fields"], {"service": "ramone-uptime-witness"})

    def test_notify_failure_returns_false_and_hides_url(self):
        with self.patch(side_effect=urllib.error.URLError("secret-host")), \
             mock.patch("builtins.print") as pr:
            self.assertFalse(w.send_notify("https://n.test/x", "tok", "failure", "T", "M"))
        self.assertNotIn("secret-host", str(pr.call_args))


class StateFile(unittest.TestCase):
    def test_roundtrip_and_missing(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "state.json")
            self.assertEqual(w.load_state(path), w.DEFAULT_STATE)
            w.save_state(path, {"first_failure_at": "x", "alerted": True})
            self.assertTrue(w.load_state(path)["alerted"])

    def test_keepalive_only_when_stale(self):
        fresh = {**w.DEFAULT_STATE, "touched": ago(60)}
        self.assertEqual(w.apply_keepalive(fresh, NOW), fresh)
        stale = {**w.DEFAULT_STATE, "touched": (NOW - timedelta(days=31)).isoformat()}
        self.assertNotEqual(w.apply_keepalive(stale, NOW), stale)
        self.assertIn("touched", w.apply_keepalive(dict(w.DEFAULT_STATE), NOW))



class Config(unittest.TestCase):
    def test_missing_config_fails_loudly(self):
        with mock.patch.dict(os.environ, {"STATUS_URL": "", "NOTIFY_URL": "", "NOTIFY_TOKEN": ""}):
            self.assertEqual(w.main(), 2)



class ForgeCheck(unittest.TestCase):
    def rec_run(self, state, up):
        rec = Recorder()
        out = w.step({**w.DEFAULT_STATE, **state}, up, lambda: False, rec, NOW, 20, labels=w.FORGE_LABELS)
        return out, rec

    def test_forge_alert_is_a_warning_not_a_failure(self):
        seen = []

        def notify(level, title, message):
            seen.append((level, title, message))
            return True

        w.step({**w.DEFAULT_STATE, "first_failure_at": ago(25)}, False, lambda: False, notify, NOW, 20,
               labels=w.FORGE_LABELS)
        self.assertEqual(seen[0][0], "warning")
        self.assertIn("not running the house yet", seen[0][2])

    def test_forge_recovery(self):
        out, rec = self.rec_run({"first_failure_at": ago(40), "alerted": True}, True)
        self.assertEqual(rec.sent, ["success"])

    def test_forge_probe(self):
        with mock.patch.object(w.urllib.request, "urlopen", return_value=FakeResponse({})):
            self.assertTrue(w.check_forge("https://f.test/", delay=0))
        with mock.patch.object(w.urllib.request, "urlopen", return_value=FakeResponse({}, status=530)):
            self.assertFalse(w.check_forge("https://f.test/", delay=0))
        with mock.patch.object(w.urllib.request, "urlopen", side_effect=urllib.error.URLError("x")):
            self.assertFalse(w.check_forge("https://f.test/", delay=0))

    def test_forge_off_without_secret(self):
        with mock.patch.dict(os.environ, {"FORGE_URL": ""}), mock.patch.object(w, "check_forge") as c:
            w.run_forge("https://n.test/", "t", NOW)
        c.assert_not_called()

    def test_forge_errors_never_escape_or_leak(self):
        with tempfile.TemporaryDirectory() as d, \
             mock.patch.dict(os.environ, {"FORGE_URL": "https://secret-forge.test/", "FORGE_STATE_FILE": d + "/f.json"}), \
             mock.patch.object(w, "check_forge", side_effect=RuntimeError("secret-forge.test")), \
             mock.patch("builtins.print") as pr:
            w.run_forge("https://n.test/", "t", NOW)
        self.assertNotIn("secret-forge", str(pr.call_args_list))

    def test_forge_state_and_service_field(self):
        captured = {}

        def fake(req, timeout):
            captured["body"] = json.loads(req.data)
            return FakeResponse({})

        with tempfile.TemporaryDirectory() as d, \
             mock.patch.dict(os.environ, {"FORGE_URL": "https://f.test/", "FORGE_STATE_FILE": d + "/f.json"}), \
             mock.patch.object(w, "check_forge", return_value=False), \
             mock.patch.object(w.urllib.request, "urlopen", side_effect=fake):
            w.save_state(d + "/f.json", {"first_failure_at": ago(30), "alerted": False})
            w.run_forge("https://n.test/x", "t", NOW)
            self.assertTrue(w.load_state(d + "/f.json")["alerted"])
        self.assertEqual(captured["body"]["fields"], {"service": "forge-uptime-witness"})
        self.assertEqual(captured["body"]["level"], "warning")



class QuietUnset(unittest.TestCase):
    def test_empty_quiet_url_means_not_quiet_without_network(self):
        with mock.patch.object(w.urllib.request, "urlopen", side_effect=AssertionError("no network")):
            self.assertFalse(w.quiet_window_active(""))



class Drill(unittest.TestCase):
    def write(self, d, body):
        path = os.path.join(d, "drill.json")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(body)
        return path

    def test_future_time_forces_down(self):
        with tempfile.TemporaryDirectory() as d:
            path = self.write(d, json.dumps({"force_down_until": (NOW + timedelta(minutes=5)).isoformat()}))
            self.assertTrue(w.forced_down(path, NOW))

    def test_past_missing_or_bad_file_means_no_drill(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(w.forced_down(os.path.join(d, "none.json"), NOW))
            self.assertFalse(w.forced_down(self.write(d, json.dumps({"force_down_until": ago(1)})), NOW))
            self.assertFalse(w.forced_down(self.write(d, "not json"), NOW))
            self.assertFalse(w.forced_down(self.write(d, json.dumps({"force_down_until": "2099-01-01T00:00:00"})), NOW))
            self.assertFalse(w.forced_down(self.write(d, json.dumps({})), NOW))


if __name__ == "__main__":
    unittest.main()
