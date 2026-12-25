import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import ts from "typescript";

const source = (await readFile(new URL("../src/pfApi.ts", import.meta.url), "utf8"))
  .replace(/^import .+ from "\.\/api";$/m, "");
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext },
});
const { pfSourceLabel } = await import("data:text/javascript;base64," + Buffer.from(outputText).toString("base64"));

test("PF donor and occupancy source labels follow the supplied evidence", () => {
  assert.equal(pfSourceLabel("unity-cdn"), "Unity CDN");
  assert.equal(pfSourceLabel("unity-bundled"), "Unity 内置");
  assert.equal(pfSourceLabel("bundled"), "APK 内置");
  assert.equal(pfSourceLabel("cdn"), "CDN");
});
