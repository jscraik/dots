import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

const validator = fileURLToPath(new URL("../scripts/check-typescript-shape.mjs", import.meta.url));

function source(code, count = 150) {
  const used = code.split("\n").length - 1;
  return code + "// fixture\n".repeat(count - used);
}

function fixture(t, code, name = "module.ts") {
  const directory = mkdtempSync(join(tmpdir(), "dots-ts-shape-"));
  t.after(() => rmSync(directory, { recursive: true }));
  const path = join(directory, name);
  writeFileSync(path, code);
  return path;
}

function run(args, input) {
  return spawnSync(process.execPath, [validator, ...args], {
    encoding: "utf8", input, timeout: 15_000,
  });
}

function assertRules(t, code, rules, name) {
  const path = fixture(t, code, name);
  const result = run(["--json", path]);
  assert.equal(result.status, Number(Boolean(rules.length)), result.stderr || result.stdout);
  assert.deepEqual(JSON.parse(result.stdout).findings.map(({ rule }) => rule), rules);
}

test("honours inclusive file limits and CRLF", (t) => {
  for (const [count, rules] of [[149, ["file-size"]], [150, []], [500, []], [501, ["file-size"]]]) {
    assertRules(t, source("export function sample() { return 1; }\n", count).replaceAll("\n", "\r\n"), rules);
  }
});

test("counts a multiline signature and body together", (t) => {
  const code = "export function sample(\n  value: number,\n) {\n" + "\n".repeat(10) + "  return value;\n}\n";
  assertRules(t, source(code), []);
  assertRules(t, source(code.replace("  return", "\n  return")), ["function-size"]);
});

test("excludes decorators from a method's physical line limit", (t) => {
  const code = "class Example {\n  @logged\n  public read() {\n" + "\n".repeat(12)
    + "    return 1;\n  }\n}\n";
  assertRules(t, source(code), []);
});

test("counts control-flow, with else if at the original depth", (t) => {
  const code = [
    "function run() {", "  if (a) { return 1; }", "  else if (b) {", "    try {",
    "      for (const item of xs) {", "        return item;", "      }",
    "    } finally { finish(); }", "  }", "}",
  ].join("\n") + "\n";
  assertRules(t, source(code), []);
  assertRules(t, source(code.replace("return item;", "if (item) return item;")), ["function-depth"]);
});

test("checks JavaScript and TSX as source, including arrow functions", (t) => {
  const braces = "const display = () => {\n" + "\n".repeat(14) + "return <div />;\n};\n";
  assertRules(t, source(braces), ["function-size"], "display.tsx");
  assertRules(t, source("export const display = () => String(1);\n"), [], "display.mjs");
});

test("allows short pure re-exports and explicit module markers", (t) => {
  assertRules(t, "export { Item } from './item';\n", []);
  assertRules(t, "export type { Item } from './item';\n", []);
  assertRules(t, "import { Item } from './item';\nexport { Item };\n", []);
  assertRules(t, "import type { Item } from './item';\nexport type { Item as Alias };\n", []);
  assertRules(t, "import { Item } from './item';\nexport { Missing };\n", ["file-size"]);
  assertRules(t, "import { Item } from './item';\nexport { Item };\nregister();\n", ["file-size"]);
  assertRules(t, "import './register';\nexport { Item } from './item';\n", ["file-size"]);
  assertRules(t, "export {};\n", []);
  assertRules(t, "export { Item } from './item';\nregister();\n", ["file-size"]);
  assertRules(t, "export const item = 1;\n", ["file-size"]);
});

test("fails malformed and empty selections and accepts NUL paths", (t) => {
  const file = fixture(t, "const =\n", "bad source.ts");
  const result = run(["--json", "--stdin0"], `${file}\0`);
  assert.equal(result.status, 1, result.stderr);
  assert.equal(JSON.parse(result.stdout).findings[0].rule, "input");
  assert.equal(run(["--stdin0"], "").status, 2);
});

test("checker obeys its own source-shape rules", () => {
  const result = run([validator]);
  assert.equal(result.status, 0, result.stdout || result.stderr);
});
