"""ramone-uptime-witness (GitHub Actions edition).

Checks whether Ramone is reachable from outside Cloudflare and Atlas's own
network, and reports sustained downtime and recovery to atlas-notify.

A scheduled GitHub Actions workflow runs this every 5 minutes (GitHub may
start a run a few minutes late). State survives between runs in a small JSON
file kept on the `state` branch by the workflow. The file only changes on
outage transitions plus one monthly keepalive stamp, so the branch stays quiet.

Behaviour is the same as the AWS Lambda it replaces:

* Up means HTTP 200 with `awake: true` from STATUS_URL.
* Down for DOWN_THRESHOLD_MINUTES alerts once. Further failed runs in the same
  outage stay silent, so one outage is one alert.
* Recovery after an alert sends one "back up" message.
* While the public infra status reports a future `quiet_until`, an outage that
  has not alerted yet is held at zero. If the status cannot be read, the
  witness alerts as normal.

All endpoints come from environment variables. Nothing here prints them.
"""

import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

REQUEST_TIMEOUT_SECONDS = 8
CHECK_ATTEMPTS = 2
CHECK_RETRY_DELAY_SECONDS = 10
KEEPALIVE_DAYS = 30
USER_AGENT = "ramone-uptime-witness"

DEFAULT_STATE = {"first_failure_at": None, "alerted": False}


def now_utc():
    return datetime.now(timezone.utc)


def parse_time(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else None


def fetch_json(url, timeout=REQUEST_TIMEOUT_SECONDS):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if resp.status != 200:
            return None
        return json.loads(resp.read())


def check_ramone(status_url, attempts=CHECK_ATTEMPTS, delay=CHECK_RETRY_DELAY_SECONDS):
    """Up only on 200 with awake: true. One retry guards against a single
    dropped request from a shared runner."""
    for attempt in range(attempts):
        try:
            body = fetch_json(status_url)
            if isinstance(body, dict) and body.get("awake") is True:
                return True
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError, ValueError):
            pass
        if attempt < attempts - 1:
            time.sleep(delay)
    return False


def check_forge(forge_url, attempts=CHECK_ATTEMPTS, delay=CHECK_RETRY_DELAY_SECONDS):
    """Forge's standby Home Assistant answers its login page with HTTP 200
    through its own tunnel. Anything else, or no answer, counts as down.
    Errors are swallowed on purpose: they can carry the address."""
    for attempt in range(attempts):
        try:
            req = urllib.request.Request(forge_url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_SECONDS * 2) as resp:
                if resp.status == 200:
                    return True
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            pass
        if attempt < attempts - 1:
            time.sleep(delay)
    return False


def forced_down(path, now):
    """Alarm drill. A `drill.json` file on main with a future
    `force_down_until` time makes the Ramone check read as down, so the real
    alert and recovery path can be proven without touching any address or
    secret. No file, an old time or a bad file all mean no drill. It affects
    the Ramone check only."""
    try:
        with open(path, encoding="utf-8") as fh:
            until = parse_time(json.load(fh)["force_down_until"])
        return until is not None and until > now
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def quiet_window_active(quiet_status_url, now=None):
    """True only when the public infra status says a planned quiet window is
    still running. Any failure to read it is False, so a broken status page
    can never silence the witness."""
    if not quiet_status_url:
        return False
    try:
        body = fetch_json(quiet_status_url)
        quiet_until = body.get("quiet_until") if isinstance(body, dict) else None
        if not isinstance(quiet_until, str):
            return False
        until = parse_time(quiet_until)
        if until is None:
            return False
        return until > (now or now_utc())
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError, ValueError, AttributeError):
        return False


def send_notify(notify_url, token, level, title, message, service="ramone-uptime-witness"):
    """Best-effort POST to atlas-notify. Returns True on success. A failed
    send leaves `alerted` unset so the next run tries again."""
    payload = json.dumps(
        {
            "source": "alert",
            "level": level,
            "title": title,
            "message": message,
            "fields": {"service": service},
        }
    ).encode()
    req = urllib.request.Request(
        notify_url,
        data=payload,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_SECONDS) as resp:
            return 200 <= resp.status < 300
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        print(f"notify failed: {type(exc).__name__}")
        return False


def load_state(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return {**DEFAULT_STATE, **data}
    except (FileNotFoundError, json.JSONDecodeError):
        return dict(DEFAULT_STATE)


def save_state(path, state):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2, sort_keys=True)
        fh.write("\n")


RAMONE_LABELS = {
    "up_title": "Ramone back up",
    "up_message": "Ramone is responding again.",
    "down_title": "Ramone unreachable",
    "down_level": "failure",
    "down_message": (
        "Ramone has been unreachable for {minutes}+ minutes, "
        "checked from outside Cloudflare by the GitHub Actions witness."
    ),
}

FORGE_LABELS = {
    "up_title": "Forge back up",
    "up_message": "Specular Forge (standby box) is answering again.",
    "down_title": "Forge unreachable",
    # A warning, not a failure: atlas-notify texts only failures, and Forge is
    # not running the house yet, so this goes to Discord and the drawer only.
    "down_level": "warning",
    "down_message": (
        "Specular Forge (the standby box, not running the house yet) has not "
        "answered for {minutes}+ minutes. A power cut or home internet outage "
        "also looks like this."
    ),
}


def step(state, is_up, quiet, notify, now, threshold_minutes, labels=None):
    """Pure transition. `notify(level, title, message)` returns True when sent.
    `quiet` is a callable so the status page is read only when needed."""
    labels = labels or RAMONE_LABELS
    state = dict(state)
    if is_up:
        if state["alerted"]:
            if not notify("success", labels["up_title"], labels["up_message"]):
                return state  # keep alerted so the recovery message is retried
        state["first_failure_at"] = None
        state["alerted"] = False
        return state

    if not state["alerted"] and quiet():
        state["first_failure_at"] = None
        return state

    if state["first_failure_at"] is None:
        state["first_failure_at"] = now.isoformat()

    started = parse_time(state["first_failure_at"]) or now
    elapsed = (now - started).total_seconds() / 60
    if elapsed >= threshold_minutes and not state["alerted"]:
        sent = notify(
            labels["down_level"],
            labels["down_title"],
            labels["down_message"].format(minutes=int(elapsed)),
        )
        if sent:
            state["alerted"] = True
    return state


def apply_keepalive(state, now):
    """GitHub disables scheduled workflows in a repository with no activity
    for 60 days. Stamping the state file monthly keeps the branch active."""
    stamp = state.get("touched")
    try:
        stale = stamp is None or now - parse_time(stamp) > timedelta(days=KEEPALIVE_DAYS)
    except (ValueError, TypeError):
        stale = True
    if stale:
        state = {**state, "touched": now.isoformat(timespec="seconds")}
    return state


def main():
    missing = [k for k in ("STATUS_URL", "NOTIFY_URL", "NOTIFY_TOKEN") if not os.environ.get(k)]
    if missing:
        # A misconfigured repo must fail loudly, never read as "Ramone is down".
        print("missing configuration: " + ", ".join(missing))
        return 2
    status_url = os.environ["STATUS_URL"]
    notify_url = os.environ["NOTIFY_URL"]
    token = os.environ["NOTIFY_TOKEN"]
    quiet_url = os.environ.get("QUIET_STATUS_URL") or ""
    if not quiet_url:
        print("QUIET_STATUS_URL not set: quiet windows are ignored, so Gaming Mode will alert")
    threshold = int(os.environ.get("DOWN_THRESHOLD_MINUTES") or "15")
    state_path = os.environ.get("STATE_FILE", "state/state.json")

    state = load_state(state_path)
    now = now_utc()
    if forced_down(os.environ.get("DRILL_FILE", "drill.json"), now):
        print("drill: Ramone check forced down")
        is_up = False
    else:
        is_up = check_ramone(status_url)
    new_state = step(
        state,
        is_up,
        lambda: quiet_window_active(quiet_url, now),
        lambda level, title, message: send_notify(notify_url, token, level, title, message),
        now,
        threshold,
    )
    new_state = apply_keepalive(new_state, now)
    if new_state != state:
        save_state(state_path, new_state)
    print(f"up={is_up} alerted={new_state['alerted']} down_since={new_state['first_failure_at']}")

    run_forge(notify_url, token, now)
    return 0


def run_forge(notify_url, token, now):
    """Optional second check. Off, and silent, until the FORGE_URL secret is
    set. It never changes the Ramone result: any failure here is contained.
    The Ramone quiet window is about the main PC, so it does not apply."""
    forge_url = os.environ.get("FORGE_URL")
    if not forge_url:
        print("forge check off (FORGE_URL not set)")
        return
    try:
        threshold = int(os.environ.get("FORGE_DOWN_THRESHOLD_MINUTES") or "20")
        path = os.environ.get("FORGE_STATE_FILE", "state/forge.json")
        state = load_state(path)
        is_up = check_forge(forge_url)
        new_state = step(
            state,
            is_up,
            lambda: False,
            lambda level, title, message: send_notify(
                notify_url, token, level, title, message, service="forge-uptime-witness"
            ),
            now,
            threshold,
            labels=FORGE_LABELS,
        )
        if new_state != state:
            save_state(path, new_state)
        print(f"forge up={is_up} alerted={new_state['alerted']}")
    except Exception as exc:  # noqa: BLE001 - must not break the Ramone run
        print(f"forge check error: {type(exc).__name__}")


if __name__ == "__main__":
    sys.exit(main())
