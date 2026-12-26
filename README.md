# ramone-uptime-witness

Checks whether Ramone is reachable from outside Cloudflare and outside the home network, and tells atlas-notify when he has been down for 15 minutes. It replaces the AWS Lambda of the same name with a scheduled GitHub Actions workflow.

## How it works

- `.github/workflows/witness.yml` runs every 5 minutes. GitHub can start a scheduled run several minutes late, so the 15 minute threshold is measured from timestamps, not run counts.
- `witness.py` (Python standard library only) requests `STATUS_URL`. Up means HTTP 200 with `awake: true`. One retry covers a single dropped request.
- One outage sends one `Ramone unreachable` alert, then one `Ramone back up` message on recovery. A send that fails is retried on the next run.
- While the public infra status reports a future `quiet_until`, an outage that has not alerted yet is held at zero, so Gaming Mode does not alert. If that status cannot be read, the witness alerts as normal.
- State lives in `state/state.json` on the `state` branch. It changes only when an outage starts, alerts or ends.
- Alerts reach atlas-notify with `fields.service = ramone-uptime-witness`, the same shape the Lambda sent.

## Configuration

Repository secrets (Settings, Secrets and variables, Actions, Secrets). Everything is a secret so GitHub masks the addresses in the public logs. Enter them in that page only.

| Name | Purpose |
| --- | --- |
| `NOTIFY_TOKEN` | Bearer token for atlas-notify |
| `STATUS_URL` | Ramone status endpoint that returns `awake` |
| `NOTIFY_URL` | atlas-notify alert endpoint |
| `QUIET_STATUS_URL` | Public infra status that reports `quiet_until`. If unset, quiet windows are ignored and Gaming Mode will alert |
| `FORGE_URL` | Optional, see below |

Repository variables, both optional: `DOWN_THRESHOLD_MINUTES` (default 15) and `FORGE_DOWN_THRESHOLD_MINUTES` (default 20).

The workflow never prints any of these values.

A missing secret makes the run fail with a non-zero exit. It never reads as an outage.

## Optional Forge check

The same run can also watch Specular Forge, the standby Home Assistant box, through its own tunnel address. It stays off, and does not affect the Ramone check, until the repository secret `FORGE_URL` exists. It is a secret rather than a variable so GitHub masks it in logs, and the code never prints it.

- Up means HTTP 200 from `FORGE_URL`. Down for 20 minutes (`FORGE_DOWN_THRESHOLD_MINUTES` to change) sends one alert, then one recovery message.
- The alert level is `warning` with `fields.service = forge-uptime-witness`, so atlas-notify posts it to Discord and the drawer but does not text it. The wording says Forge is not running the house yet.
- The Ramone quiet window does not apply: it describes the main PC, not Forge.
- A power cut or home internet outage takes down Ramone and Forge together. That gives one Ramone alert and one Discord-only Forge message, not a pile of texts.
- State is `state/forge.json` on the `state` branch.

## Outside timer (cron-job.org)

GitHub's own schedule ran only 4 times in 22 hours on this repo, so a free cron-job.org job starts this workflow every 5 minutes with a POST to the workflow dispatch endpoint. It uses a fine-grained GitHub token limited to this repository with Actions read and write. The token lives only in that job's settings. The GitHub schedule stays in the workflow as a backup, and the concurrency group stops two runs overlapping.

## Alarm drill

To prove the real alert and recovery path, commit a `drill.json` containing `{"force_down_until": "<UTC time>"}`. Until that time the Ramone check reads as down, so one alert and one recovery message are sent. No address or secret is touched. Delete the file afterwards. Forge is not affected.

## Tests

```
python3 -m unittest discover -s tests -v
```

No network needed.

## Known limits

- If Cloudflare is fully down, atlas-notify is unreachable too, so the alert cannot be delivered. The Lambda had the same limit.
- GitHub disables scheduled workflows in a public repository after 60 days without repository activity. The workflow makes one empty keepalive commit on `main` when the last commit is over 30 days old, so no secret or manual step is needed.
- GitHub emails the repository owner when a scheduled workflow fails, which is the only signal if the witness itself breaks.
