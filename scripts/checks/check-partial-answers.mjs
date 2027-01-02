#!/usr/bin/env node
/**
 * An answer that says part of the work is missing must not be shown as a success: a tag save
 * answers 200 with the names it could not keep, and an unfinished cluster deletion carries the
 * commands that end the trust the cluster still holds.
 *
 * Run: node scripts/checks/check-partial-answers.mjs [repo-root]
 */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import { compileStandalone } from "./standalone-ts.mjs";

const root = resolve(process.argv[2] ?? join(dirname(fileURLToPath(import.meta.url)), "..", ".."));
const read = (path) => readFileSync(join(root, "frontend/src", path), "utf8");
const { module, cleanup } = await compileStandalone(root, "partial-answers.ts", "partial-answers");

try {
  const { unsavedTags, unfinishedDeletion } = module;
  const save = (success, assigned_tags, failed_tags) => ({ success, assigned_tags, failed_tags });
  assert.equal(unsavedTags(save(true, ["a"], [])), null);
  assert.match(unsavedTags(save(false, ["a"], ["b b"])), /b b.*other tags were saved/);
  assert.match(unsavedTags(save(false, [], ["a", "b"])), /No tag was changed.*a, b/);

  const unfinished = (detail) => unfinishedDeletion(Object.assign(new Error("x"), { detail }));
  const commands = ["lxc config trust remove aa", "lxc config trust remove bb"];
  assert.deepEqual(unfinished({ code: "cluster_delete_incomplete", commands }), commands);
  assert.deepEqual(unfinished({ code: "cluster_delete_incomplete" }), []);
  for (const other of ["gone", undefined, { code: "something_else", commands }, [commands]]) {
    assert.equal(unfinished(other), null);
  }
  assert.equal(unfinishedDeletion(undefined), null);
} finally {
  cleanup();
}

for (const screen of [
  "components/node-status/node-status-card.tsx",
  "components/dashboard/project-card.tsx",
  "components/dashboard/instance-row.tsx",
]) {
  const text = read(screen);
  const checked = text.indexOf("unsavedTags(saved)");
  assert.ok(checked > 0 && checked < text.indexOf('title: "Tags updated"'), `${screen} must read the answer before it says the tags were updated`);
}
const clusters = read("app/inventory/clusters/page.tsx");
assert.match(clusters, /unfinishedDeletion\(error\)[\s\S]{0,500}setLeftoverTrust\(/, "the clusters page must show the commands of an unfinished deletion");

console.log("Partial answers are shown as partial.");
