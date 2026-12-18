#!/usr/bin/env node
// Audit a Node project's package.json, lockfile and install config. Pack: javascript-node, rules
// js-package-hygiene, js-supply-chain, js-eslint-flat. No dependencies. Usage: node package-check.mjs [ROOT]
// Exit 0 when clean, 1 with one line per problem.
import { existsSync, readdirSync, readFileSync } from "node:fs"
import { join } from "node:path"

const root = process.argv[2] ?? "."
const problems = []
// One finding line for an agent: `<rule-id> <path> <what>; fix: <hint>`.
const finding = (rule, where, what, hint) => problems.push(`${rule} ${where} ${what}; fix: ${hint}`)
const read = (name) => (existsSync(join(root, name)) ? readFileSync(join(root, name), "utf8") : null)

const raw = read("package.json")
if (raw === null) {
  console.log("package-check: no package.json, nothing to check")
  process.exit(0)
}
let pkg
try {
  pkg = JSON.parse(raw)
} catch (err) {
  console.log(`js-package-hygiene package.json is not valid JSON (${err.message.replaceAll(";", ",")}); fix: repair the JSON syntax`)
  process.exit(1)
}

if (pkg.type !== "module" && pkg.type !== "commonjs") finding("js-package-hygiene", "package.json", 'needs an explicit "type"', 'set "type": "module" for new code')
if (!pkg.engines?.node) finding("js-node-version", "package.json", "needs engines.node", "pin the Node line the project runs on")

const sections = ["dependencies", "devDependencies", "optionalDependencies"]
for (const section of sections) {
  for (const [name, spec] of Object.entries(pkg[section] ?? {})) {
    const s = String(spec).trim()
    if (s === "*" || s === "" || s === "latest" || s === "x") finding("js-package-hygiene", "package.json", `${section}.${name} is unpinned ("${s}")`, "use a version range")
    else if (/^(git[+:]|github:|gitlab:|bitbucket:|https?:|file:|link:)/.test(s) || /^[\w.-]+\/[\w.-]+(#.*)?$/.test(s)) {
      finding("js-package-hygiene", "package.json", `${section}.${name} is a git, URL or path dependency ("${s}")`, "publish it to the registry; npm 12 blocks these by default")
    }
  }
}

for (const hook of ["preinstall", "install", "postinstall"]) {
  if (pkg.scripts?.[hook]) finding("js-supply-chain", "package.json", `scripts.${hook} runs on every install of this package`, "remove it or move it to an explicit script")
}

const lockfiles = ["package-lock.json", "pnpm-lock.yaml", "yarn.lock", "bun.lock", "bun.lockb"].filter((f) => existsSync(join(root, f)))
if (lockfiles.length === 0) finding("js-lockfile", "package.json", "no lockfile committed", "commit package-lock.json, pnpm-lock.yaml or yarn.lock")
if (lockfiles.length > 1) finding("js-lockfile", "package.json", `more than one lockfile (${lockfiles.join(", ")})`, "keep one lockfile for one package manager")

const legacy = readdirSync(root).filter((f) => f.startsWith(".eslintrc"))
if (legacy.length) finding("js-eslint-flat", legacy[0], `legacy ESLint config ${legacy.join(", ")} (ESLint 10 ignores eslintrc)`, "move the rules to eslint.config.mjs and delete the file")

const npmrc = read(".npmrc") ?? ""
const workspace = read("pnpm-workspace.yaml") ?? ""
const hasReleaseAge = /^\s*min-release-age\s*=\s*[1-9]/m.test(npmrc) || /^\s*minimumReleaseAge\s*:\s*[1-9]/m.test(workspace)
if (!hasReleaseAge) finding("js-supply-chain", ".npmrc", "no release age set", "add min-release-age to .npmrc (npm) or minimumReleaseAge to pnpm-workspace.yaml (pnpm)")

if (problems.length) {
  for (const p of problems) console.log(p)
  process.exit(1)
}
console.log("package-check: clean")
