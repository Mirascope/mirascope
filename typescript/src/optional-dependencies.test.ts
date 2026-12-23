import { expect, it } from "vitest";

import { optionalPeer } from "./optional-dependencies";

it("defers a missing peer error until use and names the install command", () => {
  const load = optionalPeer("mirascope-missing-test-peer");
  expect(load).toThrow("npm install mirascope-missing-test-peer");
});

it("returns the same installed module on repeated calls", () => {
  const load = optionalPeer<typeof import("node:path")>("node:path");
  expect(load()).toBe(load());
});
