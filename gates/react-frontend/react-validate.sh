#!/usr/bin/env bash
# Validation gate for a React frontend. Pack: react-frontend, rules layout-domain-first, layout-public-api,
# server-state-query-only and client-state-zustand.
#
#   react-validate.sh [ROOT]
#
# Checks every package.json that uses React, root or nested, with the nearest eslint and ESLint config above it.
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

command -v node >/dev/null 2>&1 || fail "missing tool: node (the gate never skips a step)" 127

# Prints nothing and succeeds when the package.json given uses React (not React Native).
uses_react() {
  node -e '
    let p = {};
    try { p = JSON.parse(require("fs").readFileSync(process.argv[1], "utf8")) || {}; } catch { process.exit(1); }
    const d = { ...p.dependencies, ...p.devDependencies };
    process.exit(d.react && !d["react-native"] ? 0 : 1);
  ' "$1"
}

# nearest DIR GLOB: the first match of GLOB in DIR or a folder above it, up to the repo root.
nearest() {
  local dir="$1" hit
  while :; do
    hit="$(find "$dir" -maxdepth 3 -path "$dir/$2" | sort | head -n 1)"
    if [ -n "$hit" ]; then
      printf '%s\n' "$hit"
      return 0
    fi
    [ "$dir" != "." ] || return 1
    dir="$(dirname "$dir")"
  done
}

# React findings in the resolved ESLint config on stdin; argument 1 is the config file named in each finding.
check_rules() {
  node -e '
  const rules = JSON.parse(require("fs").readFileSync(0, "utf8")).rules || {};
  const problems = [];
  const finding = (rule, what, hint) => problems.push(rule + " " + process.argv[1] + " " + what + "; fix: " + hint);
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
' "$1"
}

# check_package DIR: 0 rules wired, 1 findings, 3 no source file to sample.
check_package() {
  local dir="$1" eslint sample config config_dir resolved where
  # A source file under any src/ (monorepos nest it) outside the api folders and tests, so the server-state rules apply to it.
  sample="$(find "$dir" \( -name node_modules -o -name '.?*' \) -prune -o -type f \( -name '*.ts' -o -name '*.tsx' \) -path '*/src/*' ! -path '*/api/*' ! -name '*.test.*' ! -name '*.spec.*' ! -name '*.d.ts' -print | sort | head -n 1)"
  [ -n "$sample" ] || return 3
  eslint="$(nearest "$dir" node_modules/.bin/eslint)" || fail "missing tool: eslint in node_modules/.bin (install dependencies first; the gate never skips a step)" 127
  config="$(nearest "$dir" 'eslint.config.*')" || fail "$dir: no eslint.config.* (flat config): wire in the pack's eslint templates"
  config_dir="$(dirname "$config")"
  [ "$config_dir" = "." ] || sample="./${sample#"$config_dir"/}"
  resolved="$(cd "$config_dir" && "$OLDPWD/${eslint#./}" --print-config "$sample")" || fail "eslint could not resolve its config for $sample"
  # A finding names the config, or the package folder when the React package is not the root one.
  where="${config#./}"
  [ "$dir" = "." ] || where="${dir#./}"
  printf '%s' "$resolved" | check_rules "$where" || return 1
}

# Every package.json that uses React is checked. None at all: the pack does not apply.
checked=0
react=0
failed=0
while IFS= read -r manifest; do
  uses_react "$manifest" || continue
  react=1
  code=0
  check_package "$(dirname "$manifest")" || code=$?
  case "$code" in
    0) checked=1 ;;
    1) checked=1 failed=1 ;;
    3) echo "react-validate: $(dirname "$manifest"): no src/**/*.ts(x) source file, not checked" >&2 ;;
    *) exit "$code" ;;
  esac
done < <(find . \( -name node_modules -o -name vendor -o -name dist -o -name build -o -name '.?*' \) -prune -o -type f -name package.json -print | sort)

[ "$react" = 1 ] || fail "no react dependency (or react-native present), not set up" 2
[ "$checked" = 1 ] || fail "no src/**/*.ts(x) source file, not set up" 2
[ "$failed" = 0 ] || exit 1
echo "react-validate: all checks passed"
