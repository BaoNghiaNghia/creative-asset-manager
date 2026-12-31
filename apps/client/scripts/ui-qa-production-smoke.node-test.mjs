import assert from "node:assert/strict";
import test from "node:test";

import { runAssertion, runState, waitForDocument } from "./production-ui-smoke.mjs";

function fakePage({ ratio = 1, overflow = 0, skillVersionLabels = [] } = {}) {
  const calls = { clicks: [], waits: [], screenshots: [] };
  return {
    calls,
    locator(selector) {
      return {
        async allTextContents() {
          return skillVersionLabels;
        },
        first() {
          return {
            async count() {
              return 1;
            },
            async click() {
              calls.clicks.push(selector);
            },
            async waitFor() {
              calls.waits.push(selector);
            },
            async focus() {},
            async hover() {},
            async evaluate() {
              return { clientWidth: 100, scrollWidth: 100 + overflow };
            },
          };
        },
      };
    },
    async evaluate() {
      return {
        childWidth: 100 * ratio,
        parentWidth: 100,
        ratio,
      };
    },
    async waitForTimeout() {},
    async screenshot(options) {
      calls.screenshots.push(options.path);
    },
  };
}

test("Production smoke state can click a read-only tab and enforce layout assertions", async () => {
  const page = fakePage();
  const issues = [];

  const filename = await runState(
    page,
    {
      name: "stage3-review",
      click: "#rrugc-tab-stage3",
      waitFor: ".rrugc-stage3",
      assertions: [
        { type: "visible", selector: ".rrugc-stage3" },
        {
          type: "width-ratio",
          selector: ".rrugc-stage3",
          relativeTo: "#rrugc-panel-stage3",
          min: 0.98,
        },
        { type: "no-horizontal-overflow", selector: ".rrugc-stage3" },
      ],
    },
    "realistic-review-ugc",
    "desktop",
    ".",
    issues,
  );

  assert.deepEqual(page.calls.clicks, ["#rrugc-tab-stage3"]);
  assert.ok(page.calls.waits.includes(".rrugc-stage3"));
  assert.equal(page.calls.screenshots.length, 1);
  assert.equal(filename, "desktop--realistic-review-ugc--stage3-review.png");
  assert.deepEqual(issues, []);
});

test("Production smoke records a failed width assertion as a state issue", async () => {
  const page = fakePage({ ratio: 0.5 });
  const issues = [];

  await runState(
    page,
    {
      name: "stage3-review",
      assertions: [
        {
          type: "width-ratio",
          selector: ".rrugc-stage3",
          relativeTo: "#rrugc-panel-stage3",
          min: 0.98,
        },
      ],
    },
    "realistic-review-ugc",
    "desktop",
    ".",
    issues,
  );

  assert.equal(issues.length, 1);
  assert.equal(issues[0].kind, "state");
  assert.match(issues[0].message, /width-ratio failed/);
});

test("Production smoke checks actual Skill upload-time labels without mutating the registry", async () => {
  const valid = fakePage({ skillVersionLabels: ["v18_39_12_10_26", "v19_07_12_10_26"] });
  await runAssertion(valid, {
    type: "skill-upload-versions",
    selector: ".rrugc-skill-compact-subtitle span[title^='Runtime version: ']",
  }, 5_000);
  assert.deepEqual(valid.calls.clicks, []);

  for (const labels of [["v1.2.0"], ["v18_39_12_10_26", "v4.0.0"], []]) {
    await assert.rejects(runAssertion(fakePage({ skillVersionLabels: labels }), {
      type: "skill-upload-versions",
      selector: ".rrugc-skill-compact-subtitle span[title^='Runtime version: ']",
    }, 5_000), /upload-time version/);
  }
});

test("Production smoke rejects horizontal overflow beyond tolerance", async () => {
  const page = fakePage({ overflow: 4 });

  await assert.rejects(
    runAssertion(
      page,
      {
        type: "no-horizontal-overflow",
        selector: ".rrugc-stage3-gallery",
        tolerancePx: 1,
      },
      5_000,
    ),
    /horizontal overflow/,
  );
});

test("Production AI Operations viewport check passes with a responsive layout", async () => {
  const page = fakePage();
  page.evaluate = async () => 0;
  const issues = [];
  await runState(
    page,
    {
      name: "default",
      assertions: [
        { type: "visible", selector: ".ops-tabs-carousel" },
        { type: "no-viewport-overflow", selector: "body" },
      ],
    },
    "ai-operations",
    "mobile",
    ".",
    issues,
  );
  assert.deepEqual(issues, []);
});

test("Production AI Operations viewport check detects horizontal page overflow", async () => {
  const page = fakePage();
  page.evaluate = async () => 12;
  await assert.rejects(
    runAssertion(
      page,
      { type: "no-viewport-overflow", selector: "body", tolerancePx: 1 },
      5_000,
    ),
    /viewport overflow: 12px > 1px/,
  );
});

test("only the two public legal documents use a verified static heading", async () => {
  const base = new URL("https://example.test");
  for (const [path, name] of [["/privacy-policy", "Privacy Policy"], ["/terms-of-service", "Terms of Service"]]) {
    const route = {path, public: true, requiresAuth: false};
    const calls = [];
    const page = {
      url: () => base.origin + path + "/",
      locator: (selector) => ({
        waitFor: async (opt) => calls.push([selector, opt.state]),
        getByRole: (role, opts) => ({
          waitFor: async (opt) => calls.push([role, opts, opt.state]),
        }),
      }),
    };
    await waitForDocument(page, route, base, 100);
    assert.deepEqual(calls.splice(0), [["main", "visible"],
      ["heading", {level: 1, name, exact: true}, "visible"]]);
    for (const change of [{public: false}, {requiresAuth: true}, {path: "/other"}]) {
      await waitForDocument(page, {...route, ...change}, base, 100);
      assert.deepEqual(calls.splice(0), [["html[data-cam-ready='1']", "attached"]]);
    }
    for (const url of [base.origin + "/login", "https://other.test" + path]) {
      await assert.rejects(waitForDocument({...page, url: () => url}, route, base, 100), /expected address/);
    }
  }
});
