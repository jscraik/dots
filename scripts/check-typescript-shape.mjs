/** Check physical source shape using the current project's TypeScript parser. */
import { readFileSync, lstatSync } from "node:fs";
import { createRequire } from "node:module";
import { extname, resolve } from "node:path";
import { parseArgs } from "node:util";

const limits = Object.freeze({ minFile: 150, maxFile: 500, function: 15, depth: 3 });
const extensions = new Set([".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"]);

function loadParser() {
  // Resolve the checked project's pinned compiler even when this CLI lives in Dots.
  const require = createRequire(resolve("package.json"));
  return require("typescript");
}

function scopeOptions(ts) {
  return {
    blocks: new Set([
      ts.SyntaxKind.IfStatement, ts.SyntaxKind.ForStatement, ts.SyntaxKind.ForInStatement,
      ts.SyntaxKind.ForOfStatement, ts.SyntaxKind.WhileStatement, ts.SyntaxKind.DoStatement,
      ts.SyntaxKind.TryStatement, ts.SyntaxKind.SwitchStatement, ts.SyntaxKind.WithStatement,
    ]),
    newScopes: new Set([
      ts.SyntaxKind.ClassDeclaration, ts.SyntaxKind.ClassExpression,
    ]),
  };
}

function functionDepth(ts, node, scope, level = 0, elseIf = false) {
  if (ts.isFunctionLike(node) || scope.newScopes.has(node.kind)) return level;
  const current = level + Number(scope.blocks.has(node.kind) && !elseIf);
  let result = current;
  ts.forEachChild(node, (child) => {
    const sameBranch = ts.isIfStatement(node)
      && child === node.elseStatement && ts.isIfStatement(child);
    result = Math.max(result, functionDepth(ts, child, scope, current, sameBranch));
  });
  return result;
}

function startPosition(ts, node, source) {
  // Modifiers are part of the declaration. Decorators are outside its budget.
  for (const child of node.getChildren(source)) {
    if (child.kind !== ts.SyntaxKind.SyntaxList) return child.getStart(source);
    const modifier = child.getChildren(source).find((item) => !ts.isDecorator(item));
    if (modifier) return modifier.getStart(source);
  }
  return node.getStart(source);
}

function lineAt(source, offset) {
  return source.getLineAndCharacterOfPosition(offset).line + 1;
}

function report(line, rule, message) {
  return { line, rule, message };
}

function functionFindings(ts, node, source, scope) {
  if (!ts.isFunctionLike(node) || !node.body) return [];
  const line = lineAt(source, startPosition(ts, node, source));
  const length = lineAt(source, node.getEnd() - 1) - line + 1;
  const depth = functionDepth(ts, node.body, scope);
  const label = node.name && ts.isIdentifier(node.name) ? node.name.text : "function";
  return [
    ...(length > limits.function
      ? [report(line, "function-size", `${label}: ${length} lines (max ${limits.function})`)] : []),
    ...(depth > limits.depth
      ? [report(line, "function-depth", `${label}: depth ${depth} (max ${limits.depth})`)] : []),
  ];
}

function scanFunctions(ts, source) {
  const scope = scopeOptions(ts);
  const findings = [];
  function visit(node) {
    findings.push(...functionFindings(ts, node, source, scope));
    ts.forEachChild(node, visit);
  }
  visit(source);
  return findings;
}

function isModuleMarker(ts, stmt) {
  return ts.isExportDeclaration(stmt) && stmt.moduleSpecifier === undefined
    && stmt.exportClause && ts.isNamedExports(stmt.exportClause)
    && stmt.exportClause.elements.length === 0;
}

function importNames(ts, stmt) {
  const clause = stmt.importClause;
  if (!clause || stmt.attributes || !ts.isStringLiteral(stmt.moduleSpecifier)) return [];
  const { name, namedBindings } = clause;
  const defaultName = name ? [name.text] : [];
  if (!namedBindings) return defaultName;
  if (ts.isNamespaceImport(namedBindings)) return [...defaultName, namedBindings.name.text];
  return [...defaultName, ...namedBindings.elements.map(({ name }) => name.text)];
}

function trackExport(ts, stmt, localNames) {
  if (!ts.isExportDeclaration(stmt) || stmt.attributes) return false;
  if (stmt.moduleSpecifier) return ts.isStringLiteral(stmt.moduleSpecifier);
  const clause = stmt.exportClause;
  if (!clause || !ts.isNamedExports(clause) || !clause.elements.length) return false;
  for (const element of clause.elements) {
    localNames.add((element.propertyName ?? element.name).text);
  }
  return true;
}

function isShortModule(ts, source) {
  const statements = source.statements;
  if (statements.length === 1 && isModuleMarker(ts, statements[0])) return true;
  const imports = statements.filter((stmt) => ts.isImportDeclaration(stmt));
  const exports = statements.filter((stmt) => !ts.isImportDeclaration(stmt));
  const groups = imports.map((stmt) => importNames(ts, stmt));
  const imported = new Set(groups.flat());
  const localNames = new Set();
  // Side-effect-only imports and unused bindings are outside the re-export exception.
  return exports.length > 0 && groups.every((names) => names.length > 0)
    && exports.every((stmt) => trackExport(ts, stmt, localNames))
    && imported.size === localNames.size && [...localNames].every((name) => imported.has(name));
}

function physicalLines(text) {
  // Normalize CRLF as a single line ending, including when reading old files.
  const parts = text.replaceAll("\r\n", "\n").replaceAll("\r", "\n").split("\n");
  return parts.length - Number(parts.at(-1) === "");
}

function fileFindings(ts, source) {
  const count = physicalLines(source.text);
  if (count > limits.maxFile) return [report(1, "file-size", `${count} lines (max ${limits.maxFile})`)];
  if (count < limits.minFile && !isShortModule(ts, source)) {
    return [report(1, "file-size", `${count} lines (min ${limits.minFile})`)];
  }
  return [];
}

function inspectSource(ts, path, text) {
  const source = ts.createSourceFile(path, text, ts.ScriptTarget.Latest, true);
  if (source.parseDiagnostics.length > 0) {
    return [report(1, "input", "could not parse source")];
  }
  return [...fileFindings(ts, source), ...scanFunctions(ts, source)];
}

function checkFile(ts, path) {
  try {
    if (!lstatSync(path).isFile() || !extensions.has(extname(path))) {
      return [report(1, "input", "expected a regular TypeScript or JavaScript source file")];
    }
    const text = new TextDecoder("utf-8", { fatal: true }).decode(readFileSync(path));
    return inspectSource(ts, path, text);
  } catch {
    // Diagnostics identify the selected path without echoing untrusted source.
    return [report(1, "input", "could not read or inspect source")];
  }
}

function readOptions() {
  const { values, positionals } = parseArgs({
    allowPositionals: true,
    options: { json: { type: "boolean" }, stdin0: { type: "boolean" } },
  });
  if (values.stdin0 && positionals.length) throw new Error("choose explicit paths or --stdin0");
  const paths = values.stdin0 ? readFileSync(0, "utf8").split("\0").filter(Boolean) : positionals;
  if (!paths.length) throw new Error("provide at least one source file");
  return { paths: [...new Set(paths)], json: values.json };
}

function printFindings(paths, findings, json) {
  if (json) {
    console.log(JSON.stringify({ schema_version: 1, files_checked: paths.length, findings }));
    return;
  }
  for (const { path, line, rule, message } of findings) {
    const safePath = path.replaceAll("\r", "\\r").replaceAll("\n", "\\n");
    console.log(`${safePath}:${line}: ${rule}: ${message}`);
  }
}

function main() {
  try {
    const { paths, json } = readOptions();
    const ts = loadParser();
    const findings = paths.flatMap((path) => checkFile(ts, path).map((finding) => ({ path, ...finding })));
    printFindings(paths, findings, json);
    return Number(findings.length > 0);
  } catch (error) {
    const message = error.code === "MODULE_NOT_FOUND" ? "install the project's pinned TypeScript dependency" : error.message;
    console.error(message);
    return 2;
  }
}

process.exitCode = main();
