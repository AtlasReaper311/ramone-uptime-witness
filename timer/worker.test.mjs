import assert from "node:assert/strict";
import { test } from "node:test";
import { alertFailure, dispatch } from "./worker.js";

const env = { GITHUB_TOKEN: "t", NOTIFY_URL: "https://n.test/x", NOTIFY_TOKEN: "nt" };

test("dispatch posts to the workflow endpoint on main with the token", async () => {
  let seen;
  const status = await dispatch(env, async (url, init) => {
    seen = { url, init };
    return { status: 204 };
  });
  assert.equal(status, 204);
  assert.match(seen.url, /actions\/workflows\/witness\.yml\/dispatches$/);
  assert.equal(seen.init.headers.Authorization, "Bearer t");
  assert.deepEqual(JSON.parse(seen.init.body), { ref: "main" });
});

test("alert is skipped without notify settings", async () => {
  assert.equal(await alertFailure({ GITHUB_TOKEN: "t" }, 401, async () => assert.fail("no call")), false);
});

test("alert is a warning with its own service name and never includes the token", async () => {
  let body;
  const ok = await alertFailure(env, 401, async (_u, init) => {
    body = init.body;
    return { ok: true };
  });
  assert.equal(ok, true);
  const parsed = JSON.parse(body);
  assert.equal(parsed.level, "warning");
  assert.equal(parsed.fields.service, "ramone-witness-timer");
  assert.ok(!body.includes("Bearer") && !body.includes(env.NOTIFY_TOKEN + "\""));
});

test("a failing alert never throws", async () => {
  assert.equal(await alertFailure(env, 500, async () => { throw new Error("x"); }), false);
});
