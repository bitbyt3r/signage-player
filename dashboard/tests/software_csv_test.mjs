// The Software tab's CSV reader (static/software.js).
import { test } from "node:test";
import assert from "node:assert/strict";
import { csvDevices, parseCsv } from "../src/static/software.js";

test("parseCsv: quotes, escaped quotes, CRLF, blank lines, BOM", () => {
  const rows = parseCsv('﻿id,name\r\nlobby-1,"Lobby, left"\r\n\r\nhall,"The ""big"" one"\nlast,');
  assert.deepEqual(rows, [["id", "name"], ["lobby-1", "Lobby, left"], ["hall", 'The "big" one'], ["last", ""]]);
});

test("parseCsv: semicolons and tabs", () => {
  assert.deepEqual(parseCsv("a;b;c\n1;2;3"), [["a", "b", "c"], ["1", "2", "3"]]);
  assert.deepEqual(parseCsv("a\tb\n1\t2"), [["a", "b"], ["1", "2"]]);
});

test("csvDevices: header in any order, or positional", () => {
  assert.deepEqual(csvDevices(parseCsv("Program,Device ID,Name\nMain,tv-1,TV one")),
    [{ row: 2, id: "tv-1", name: "TV one", program: "Main" }]);
  assert.deepEqual(csvDevices(parseCsv("tv-1,TV one,Main,by the door\ntv-2")), [
    { row: 1, id: "tv-1", name: "TV one", program: "Main", notes: "by the door" },
    { row: 2, id: "tv-2", name: "", program: "", notes: "" }]);
});
