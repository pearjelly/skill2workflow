import assert from "node:assert/strict";
import { test } from "node:test";
import { indexRows } from "./record-index.ts";

test("search reuses an unchanged page and widens back to all records after deletion", () => {
  const rows = [
    { run_id: "Run_100", labels: ["North", "West"], private: "unlisted" },
    { run_id: "Run_101", labels: ["North", "East"] },
    { run_id: "Run_200", labels: ["South", "East"] },
  ];
  const search = indexRows(rows, ["run_id", "labels"]);
  const all = search("");
  assert.equal(search("run_"), all);
  assert.equal(search("un_"), all);
  const north = search("north");
  assert.deepEqual(north.map(entry => entry.row), rows.slice(0, 2));
  assert.equal(search("north, "), north);
  assert.deepEqual(search("north, west").map(entry => entry.row), [rows[0]]);
  assert.deepEqual(search("east").map(entry => entry.row), rows.slice(1));
  assert.equal(search(""), all);
  const empty = search("unlisted");
  assert.deepEqual(empty, []);
  assert.equal(search("missing".repeat(5000)), empty);
  assert.deepEqual(search("run_100north"), []);
  assert.equal(indexRows([], ["run_id"])("run").length, 0);
});
