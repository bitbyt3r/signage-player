// Photos window helpers and the zip writer: node --test tests/photos_test.mjs
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { lastPhotos, nextVersion, photoName, rebuild } from "../src/static/photos.js";
import { crc32, listZip, readEntry, writeZip } from "../src/static/zip.js";

const enc = (s) => new TextEncoder().encode(s), dec = (b) => new TextDecoder().decode(b);

test("versions count up from the graphic's own version", () => {
  assert.equal(nextVersion("1.0.0", ["1.0.0"]), "1.0.0-photos.1");
  assert.equal(nextVersion("1.0.0-photos.2", ["1.0.0", "1.0.0-photos.2", "1.0.0-photos.9", "1.1.0-photos.20"]), "1.0.0-photos.10");
  assert.equal(nextVersion("1.1.0", ["1.0.0-photos.3", "1.1.0"]), "1.1.0-photos.1");
});

test("bringing photos back picks the newest saved set", () => {
  const v = (version, uploaded) => ({ version, uploaded, manifest: { v_signage: { photos: { index: "photos.json", dir: "photos" } } } });
  const all = [v("1.1.0", 9), v("1.0.0-photos.1", 5), v("1.0.0-photos.2", 5), v("1.0.0", 1)];
  assert.equal(lastPhotos(all, "1.1.0").version, "1.0.0-photos.2");
  assert.equal(lastPhotos([v("1.0.0", 1)], "1.0.0"), null);
});

test("file names are safe and renumbered", () => {
  assert.equal(photoName(3, "IMG 12 (1).HEIC", "jpg"), "003-img-12-1.jpg");
  assert.equal(photoName(1, "007-cat.jpg", "jpg"), "001-cat.jpg");
  assert.equal(photoName(2, "写真.png", "jpg"), "002-photo.jpg");
});

test("a rebuilt package swaps the photos and keeps the rest", async () => {
  const files = [
    { name: "x/g.ograf.json", data: enc('{"id":"g","version":"1.0.0","main":"g.mjs"}') }, { name: "x/g.mjs", data: enc("code") },
    { name: "x/photos.json", data: enc('{"photos":["photos/001-old.jpg"]}') }, { name: "x/photos/001-old.jpg", data: enc("old") }];
  const out = rebuild({ files, root: "x/", manifestFile: "g.ograf.json", cfg: { index: "photos.json", dir: "photos" }, version: "1.0.0-photos.1",
    photos: [{ name: "B.png", ext: "jpg", data: enc("b") }, { name: "001-old.jpg", ext: "jpg", data: enc("old") }] });
  assert.deepEqual(out.map((f) => f.name), ["x/g.ograf.json", "x/g.mjs", "x/photos.json", "x/photos/001-b.jpg", "x/photos/002-old.jpg"]);
  assert.equal(JSON.parse(dec(out[0].data)).version, "1.0.0-photos.1");
  assert.deepEqual(JSON.parse(dec(out[2].data)).photos, ["photos/001-b.jpg", "photos/002-old.jpg"]);

  const buf = await new Blob(writeZip(out)).arrayBuffer();
  for (const [i, e] of listZip(buf).entries()) {
    assert.equal(e.name, out[i].name);
    assert.deepEqual(await readEntry(buf, e), out[i].data);
  }
  // Python (what the server and the players unzip with) agrees, checksums included.
  const f = join(mkdtempSync(join(tmpdir(), "zip-")), "a.zip"); writeFileSync(f, new Uint8Array(buf));
  assert.equal(execFileSync("python3", ["-c", "import sys,zipfile; z=zipfile.ZipFile(sys.argv[1]); print(z.testzip(), len(z.namelist()))", f]).toString().trim(), "None 5");
});

test("crc32", () => assert.equal(crc32(enc("123456789")), 0xcbf43926));
