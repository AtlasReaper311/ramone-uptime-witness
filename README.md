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

## Outside timer (Cloudflare Worker)

GitHub's own schedule was far too sparse on this repo (4 runs in 22 hours). `timer/` holds a tiny Worker that starts the workflow every 5 minutes through the GitHub API. It does no checking. Deploy it from the `timer` folder with `wrangler deploy`, then set the secrets with `wrangler secret put GITHUB_TOKEN` and, optionally, `NOTIFY_URL` and `NOTIFY_TOKEN`. The token is a fine-grained GitHub token limited to this repository with Actions read and write. If GitHub refuses the start, for example after the token expires, the Worker posts a warning to atlas-notify.

## Tests

```
python3 -m unittest discover -s tests -v
node --test timer/worker.test.mjs
```

No network needed.

## Known limits

- If Cloudflare is fully down, atlas-notify is unreachable too, so the alert cannot be delivered. The Lambda had the same limit.
- GitHub disables scheduled workflows in a public repository after 60 days without repository activity. The workflow makes one empty keepalive commit on `main` when the last commit is over 30 days old, so no secret or manual step is needed.
- GitHub emails the repository owner when a scheduled workflow fails, which is the only signal if the witness itself breaks.
