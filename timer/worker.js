// Outside timer for the Ramone witness workflow.
//
// GitHub's own schedule ran about once every four hours on this repo, so this
// Worker starts the workflow every 5 minutes instead. It does no checking. The
// workflow still does all the work, so Ramone and Forge are checked from
// GitHub's runners, outside the home network.
//
// Secrets (set with `wrangler secret put`, never in code):
//   GITHUB_TOKEN  fine-grained token for this one repository, Actions read and write
// Optional, to hear when the timer cannot start the workflow:
//   NOTIFY_URL, NOTIFY_TOKEN  atlas-notify endpoint and bearer token

const REPO = "AtlasReaper311/ramone-uptime-witness";
const WORKFLOW = "witness.yml";
const REF = "main";

export async function dispatch(env, fetchImpl = fetch) {
  const res = await fetchImpl(
    `https://api.github.com/repos/${REPO}/actions/workflows/${WORKFLOW}/dispatches`,
    {
      method: "POST",
      headers: {
        Authorization: `Bearer ${env.GITHUB_TOKEN}`,
        Accept: "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
        "User-Agent": "ramone-witness-timer",
      },
      body: JSON.stringify({ ref: REF }),
    },
  );
  return res.status; // 204 on success
}

export async function alertFailure(env, status, fetchImpl = fetch) {
  if (!env.NOTIFY_URL || !env.NOTIFY_TOKEN) return false;
  try {
    const res = await fetchImpl(env.NOTIFY_URL, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${env.NOTIFY_TOKEN}`,
        "Content-Type": "application/json",
        "User-Agent": "ramone-witness-timer",
      },
      body: JSON.stringify({
        source: "alert",
        level: "warning",
        title: "Witness timer cannot start the workflow",
        message:
          `GitHub answered ${status}. The Ramone witness is not being started. ` +
          "A 401 or 403 usually means the token expired or lost its permission.",
        fields: { service: "ramone-witness-timer" },
      }),
    });
    return res.ok;
  } catch {
    return false;
  }
}

export default {
  async scheduled(_event, env, ctx) {
    ctx.waitUntil(
      (async () => {
        let status = 0;
        try {
          status = await dispatch(env);
        } catch {
          status = 0;
        }
        if (status !== 204) {
          console.log(`dispatch failed: ${status}`);
          await alertFailure(env, status);
        }
      })(),
    );
  },
};
