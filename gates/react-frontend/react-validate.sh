#!/usr/bin/env bash
# Validation gate for a React frontend. Pack: react-frontend, rules layout-domain-first, layout-public-api,
# server-state-query-only and client-state-zustand.
#
#   react-validate.sh [ROOT]
#
# Checks that the project's ESLint config wires in the pack's rules, by asking eslint for the resolved config of a
# source file (eslint --print-config): boundaries/element-types and boundaries/entry-point at error, every store
# library the pack blocks (and axios) in no-restricted-imports, and fetch in no-restricted-globals.
# It does not lint: js-validate.sh and ts-validate.sh already run `eslint .`.
# Exit codes: 0 pass, 1 findings, 2 not set up (no React, or no src files), 127 eslint or node missing.
set -euo pipefail

ROOT="${1:-.}"
cd "$ROOT"

fail() {
  echo "react-validate: $*" >&2
  exit "${2:-1}"
}

# Not React (or React Native): the pack does not apply.
[ -f package.json ] || fail "no package.json, not set up" 2
command -v node >/dev/null 2>&1 || fail "missing tool: node (the gate never skips a step)" 127
node -e '
  const p = require("./package.json");
  const d = { ...p.dependencies, ...p.devDependencies };
  process.exit(d.react && !d["react-native"] ? 0 : 1);
' || fail "no react dependency (or react-native present), not set up" 2

BIN="$PWD/node_modules/.bin"
[ -x "$BIN/eslint" ] || fail "missing tool: eslint in node_modules/.bin (install dependencies first; the gate never skips a step)" 127

# A source file under any src/ (monorepos nest it) outside the api folders and tests, so the server-state rules apply to it.
sample="$(find . \( -name node_modules -o -name '.?*' \) -prune -o -type f \( -name '*.ts' -o -name '*.tsx' \) -path '*/src/*' ! -path '*/api/*' ! -name '*.test.*' ! -name '*.spec.*' ! -name '*.d.ts' -print | sort | head -n 1)"
[ -n "$sample" ] || fail "no src/**/*.ts(x) source file, not set up" 2

config="$(find . -maxdepth 1 -name 'eslint.config.*' | head -n 1)"
[ -n "$config" ] || fail "no eslint.config.* (flat config): wire in the pack's eslint templates"

resolved="$("$BIN/eslint" --print-config "$sample")" || fail "eslint could not resolve its config for $sample"

printf '%s' "$resolved" | node -e '
  const rules = JSON.parse(require("fs").readFileSync(0, "utf8")).rules || {};
  const problems = [];
  const finding = (rule, what, hint) => problems.push(rule + " eslint.config.mjs " + what + "; fix: " + hint);
  const level = (r) => (Array.isArray(r) ? r[0] : r);
  const isError = (r) => level(r) === 2 || level(r) === "error";
  const names = (r) => {
    const opt = Array.isArray(r) ? r[1] || {} : {};
    return [...(opt.paths || []), ...(opt.patterns || [])].map((x) => (typeof x === "string" ? x : x.name));
  };
  const boundary = { "boundaries/element-types": "layout-domain-first", "boundaries/entry-point": "layout-public-api" };
  for (const [id, rule] of Object.entries(boundary)) {
    if (!isError(rules[id])) finding(rule, id + " is not set to error", "add the template eslint.boundaries.mjs to the flat config");
  }
  const imports = rules["no-restricted-imports"];
  const blocked = ["redux", "@reduxjs/toolkit", "react-redux", "jotai", "recoil", "mobx", "mobx-react", "axios"];
  if (!isError(imports)) finding("client-state-zustand", "no-restricted-imports is not set to error", "add the templates eslint.client-state.mjs and eslint.server-state.mjs");
  else for (const n of blocked.filter((b) => !names(imports).includes(b))) finding("client-state-zustand", "no-restricted-imports does not block " + n, "add " + n + " to the blocked imports (templates: eslint.client-state.mjs, eslint.server-state.mjs)");
  const globals = rules["no-restricted-globals"];
  const hasFetch = Array.isArray(globals) && globals.slice(1).some((g) => g === "fetch" || (g && g.name === "fetch"));
  if (!isError(globals) || !hasFetch) finding("server-state-query-only", "no-restricted-globals does not block fetch", "add the template eslint.server-state.mjs to the flat config");
  for (const p of problems) console.error(p);
  process.exit(problems.length ? 1 : 0);
' || exit 1
echo "react-validate: all checks passed"
