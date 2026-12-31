#!/usr/bin/env bash
# Validation gate for agent-written Postgres SQL and migrations. Pack: postgres, rule pg-one-gate-command.
#
#   pg-validate.sh [ROOT]
#
# Order: applied migrations unchanged (git) -> static checks (primary keys, superuser roles, end-of-life images)
#        -> squawk (safety) -> sqlfluff (style, on SQL that is not an applied migration).
# Applied migrations are files in a migrations/ or migration/ folder that exist on the base ref: they may not be
# modified, renamed or deleted. Add a new migration instead.
# Every tool is checked before any step runs. A missing tool fails the gate with exit 127. Nothing is skipped.
# Env:
#   PG_BASE_REF       ref the migrations are compared with (default origin/main)
#   PG_ALLOW_NO_BASE  1 = allow a missing base ref (a brand-new repo); the immutability check is then not run
set -euo pipefail

ROOT="${1:-.}"
cd "$ROOT"
BASE="${PG_BASE_REF:-origin/main}"

# glob_regex GLOB: an anchored regex for an allow-file glob (`*` any run, `?` one character, the rest literal). Used instead of
# `case $path in $glob)`, which ShellCheck flags (SC2254) because it cannot tell a glob from a mistake.
glob_regex() {
  printf '^%s$' "$(printf '%s' "$1" | sed -e 's/[.+(){}|^$\\]/\\&/g' -e 's/\*/.*/g' -e 's/?/./g')"
}

fail() {
  echo "pg-validate: $*" >&2
  exit "${2:-1}"
}
need() { command -v "$1" >/dev/null 2>&1 || fail "missing tool: $1 (the gate never skips a step)" 127; }
# A finding line for an agent: <rule-id> <path>[:line] <what>; fix: <hint>.
finding() { printf '%s %s %s; fix: %s\n' "$1" "$2" "$3" "$4" >&2; }
# step TIER RULE HINT CMD...: run CMD unless GATE_TIER (hook, ci or nightly; default ci) is below TIER. When CMD fails, add a
# finding line after the tool's own output and keep its exit code.
step() {
  local tier="$1" rule="$2" hint="$3" code
  shift 3
  case "${GATE_TIER:-ci}:$tier" in hook:ci | hook:nightly | ci:nightly) return 0 ;; esac
  "$@" || {
    code=$?
    finding "$rule" . "$1${2:+ $2} failed (its output is above)" "$hint"
    exit "$code"
  }
}

in_git=0
git rev-parse --is-inside-work-tree >/dev/null 2>&1 && in_git=1

files=()
while IFS= read -r f; do files+=("$f"); done < <(
  find . -mindepth 1 \( -name node_modules -o -name vendor -o -name '.*' \) -prune -o -type f -name '*.sql' -print | sort
)

# .pg-allow: `<glob> <reason>` per line leaves legacy applied migrations (which may not be edited) or non-Postgres SQL out of the
# linters. The immutability check below still covers them.
if [ -f .pg-allow ]; then
  pg_skip=()
  n=0
  while IFS= read -r line || [ -n "$line" ]; do
    n=$((n + 1))
    case "$line" in "" | "#"*) continue ;; esac
    read -r glob reason <<<"$line"
    [ -n "${reason:-}" ] || fail ".pg-allow:$n: needs '<glob> <reason>', the reason is required" 2
    pg_skip+=("$(glob_regex "$glob")")
  done <.pg-allow
  kept=()
  for f in "${files[@]+"${files[@]}"}"; do
    rel="${f#./}"
    skip=0
    for g in "${pg_skip[@]+"${pg_skip[@]}"}"; do
      if [[ $rel =~ $g ]]; then skip=1; fi
    done
    [ "$skip" = 1 ] || kept+=("$f")
  done
  files=("${kept[@]+"${kept[@]}"}")
fi

# SQLite SQL (AUTOINCREMENT, PRAGMA, INSERT OR ..., backtick names, RAISE()) is not Postgres: squawk and sqlfluff would only report
# dialect noise, so those files are left out. Only the code counts: a Postgres comment or string may quote any of these.
sqlite_re='AUTOINCREMENT|^[[:space:]]*PRAGMA[[:space:]]|INSERT[[:space:]]+OR[[:space:]]+(IGNORE|REPLACE|ABORT|FAIL|ROLLBACK)|WITHOUT[[:space:]]+ROWID|RAISE[[:space:]]*\(|`'
# sql_code FILE: FILE without its comments and string literals.
sql_code() {
  awk '{
    out = ""
    while (length($0)) {
      if (end != "") {
        i = index($0, end)
        if (!i) break
        $0 = substr($0, i + length(end)); end = ""; continue
      }
      if (!match($0, /--|\/\*|\047/)) { out = out $0; break }
      token = substr($0, RSTART, RLENGTH); out = out substr($0, 1, RSTART - 1) " "; $0 = substr($0, RSTART + RLENGTH)
      if (token == "--") break
      end = token == "/*" ? "*/" : token
    }
    print out
  }' "$1"
}
pg_files=()
skipped=0
for f in "${files[@]+"${files[@]}"}"; do
  if grep -Eiq "$sqlite_re" <(sql_code "$f"); then skipped=$((skipped + 1)); else pg_files+=("$f"); fi
done
files=("${pg_files[@]+"${pg_files[@]}"}")
[ "$skipped" -eq 0 ] || echo "pg-validate: skipped $skipped SQLite file(s); they are not Postgres SQL"

if [ "${#files[@]}" -eq 0 ] && [ "$in_git" = 0 ]; then
  echo "pg-validate: no .sql files, nothing to check"
  exit 0
fi
if [ "${#files[@]}" -gt 0 ]; then
  need squawk
  need sqlfluff
fi

# 1. applied migrations are immutable (checked even when every migration was deleted)
if [ "$in_git" = 1 ]; then
  if git rev-parse --verify --quiet "$BASE^{commit}" >/dev/null 2>&1; then
    changed="$(git diff --name-status --diff-filter=MDR "$BASE" -- ':(glob)**/migrations/**' ':(glob)**/migration/**' || true)"
    if [ -n "$changed" ]; then
      echo "$changed" >&2
      finding pg-migration-immutable "$(printf '%s\n' "$changed" | head -n 1 | cut -f2)" \
        "applied migrations are immutable, and this one was modified, renamed or deleted (all of them are listed above)" "restore the file and add a new migration instead"
      exit 1
    fi
  elif [ "${#files[@]}" -gt 0 ] && [ "${PG_ALLOW_NO_BASE:-0}" != 1 ]; then
    fail "base ref '$BASE' not found, so migration immutability cannot be checked (set PG_BASE_REF, or PG_ALLOW_NO_BASE=1 for a new repo)" 2
  fi
fi

if [ "${#files[@]}" -eq 0 ]; then
  echo "pg-validate: no .sql files, nothing more to check"
  exit 0
fi

# 2. static checks that need no database
for f in "${files[@]}"; do
  # every CREATE TABLE has a primary key (temporary tables, CTAS, partitions and LIKE copies are exempt)
  missing="$(sed 's/--.*$//' "$f" | awk -v RS=';' '
    { s = tolower($0) }
    s ~ /create[ \t\n]+(unlogged[ \t\n]+)?table/ && s !~ /create[ \t\n]+(global[ \t\n]+|local[ \t\n]+)?(temp|temporary)/ \
      && s !~ /[ \t\n]as[ \t\n]+(select|with|table|values)/ && s !~ /partition[ \t\n]+of/ && s !~ /\(\s*like[ \t\n]/ \
      && s !~ /primary[ \t\n]+key/ { gsub(/^[ \t\n]+/, "", $0); split($0, l, "\n"); print "  " l[1] }')"
  if [ -n "$missing" ]; then
    echo "$missing" >&2
    finding pg-constraints "${f#./}" "a table has no primary key (the tables are listed above)" "add a primary key to every table"
    exit 1
  fi
  # roles must not be superuser or bypass row-level security
  if grep -Eiq '(^|[^a-z_])(superuser|bypassrls)([^a-z_]|$)' < <(sed 's/--.*$//' "$f"); then
    finding pg-roles "${f#./}" "grants SUPERUSER or BYPASSRLS" "use NOSUPERUSER and NOBYPASSRLS for application roles"
    exit 1
  fi
done

# end-of-life PostgreSQL majors in images (14 and older)
eol="$(grep -RIEn --include='*.yml' --include='*.yaml' --include='Dockerfile*' --exclude-dir=node_modules --exclude-dir=vendor --exclude-dir='.?*' \
  '(image:|FROM)[[:space:]]+(docker\.io/library/)?postgres:(9|10|11|12|13|14)([^0-9]|$)' . 2>/dev/null || true)"
if [ -n "$eol" ]; then
  echo "$eol" >&2
  finding pg-version-pinned "$(printf '%s\n' "$eol" | head -n 1 | cut -d: -f1)" "an image pins an end-of-life PostgreSQL major (14 or older)" \
    "pin a supported major"
  exit 1
fi

# 3. linters
step hook pg-safe-migrations "fix each squawk finding above (its rule name says why the migration is unsafe)" squawk "${files[@]}"
# sqlfluff reads only SQL that can still change. A migration that exists on the base ref is applied and immutable (step 1), so a
# style finding in it could never be fixed. With no base ref (a new repo) every file is new.
style_files=()
have_base=0
[ "$in_git" = 1 ] && git rev-parse --verify --quiet "$BASE^{commit}" >/dev/null 2>&1 && have_base=1
for f in "${files[@]}"; do
  rel="${f#./}"
  if [ "$have_base" = 1 ] && grep -Eq '(^|/)(migrations|migration)/' <<<"$rel" && git cat-file -e "$BASE:$rel" 2>/dev/null; then
    continue
  fi
  style_files+=("$f")
done
if [ "${#style_files[@]}" -gt 0 ]; then
  step ci pg-naming "fix each sqlfluff finding above (naming, layout, keywords)" sqlfluff lint --dialect postgres "${style_files[@]}"
fi
echo "pg-validate: all checks passed"
