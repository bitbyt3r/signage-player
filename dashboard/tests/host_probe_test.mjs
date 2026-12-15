// The software player's host probe (static/host-probe.mjs): user agent extras.
// The page checks themselves need a browser; see the module's comments.
import { test } from "node:test";
import assert from "node:assert/strict";
import { uaTokens } from "../src/static/host-probe.mjs";

test("uaTokens: plain browsers have none", () => {
  for (const ua of [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0",
    "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Safari/605.1.15",
  ]) assert.deepEqual(uaTokens(ua), [], ua);
});

test("uaTokens: an app's own token, and vendor names inside the brackets", () => {
  assert.deepEqual(uaTokens("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36 FWi.ContentPlayer/6.7.0"),
    ["FWi.ContentPlayer/6.7.0"]);
  assert.deepEqual(uaTokens("Mozilla/5.0 (Linux; Poppulo Harmony) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"),
    ["Poppulo Harmony"]);
});
