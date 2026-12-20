#!/usr/bin/env bash
# Validation gate for agent-written Spring Boot code. Pack: java-spring, rule java-one-gate-command.
#
#   java-validate.sh [ROOT]
#
# Order: config checks (open-in-view off, no Hibernate schema generation) -> the build's verify phase:
#   Maven:  mvn -B -ntp verify  (./mvnw when present)   Gradle: ./gradlew --no-daemon check
# verify runs compile, unit and integration tests, Checkstyle, SpotBugs and ArchUnit when bound as in pom-quality.xml.
# A missing build tool fails the gate with exit 127. Nothing is skipped.
set -euo pipefail
# A git hook exports GIT_DIR, GIT_INDEX_FILE and the like. A test that runs git in a temp folder would inherit them
# and write into this repo instead, so drop git's repo-local variables before any tool runs.
while IFS= read -r v; do unset "$v"; done < <(git rev-parse --local-env-vars 2>/dev/null || true)

ROOT="${1:-.}"
cd "$ROOT"

fail() {
  echo "java-validate: $*" >&2
  exit "${2:-1}"
}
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

if [ -f pom.xml ]; then
  if [ -x ./mvnw ]; then
    BUILD=(./mvnw -B -ntp verify)
  elif command -v mvn >/dev/null 2>&1; then
    BUILD=(mvn -B -ntp verify)
  else
    fail "missing tool: mvn (or ./mvnw); the gate never skips a step" 127
  fi
  BUILD_FILES=(pom.xml)
elif [ -f build.gradle ] || [ -f build.gradle.kts ]; then
  if [ -x ./gradlew ]; then
    BUILD=(./gradlew --no-daemon check)
  else
    fail "missing tool: ./gradlew (use the Gradle wrapper); the gate never skips a step" 127
  fi
  BUILD_FILES=(build.gradle build.gradle.kts)
else
  echo "java-validate: no pom.xml or build.gradle, nothing to check"
  exit 0
fi

configs=()
while IFS= read -r f; do configs+=("$f"); done < <(
  find . -mindepth 1 \( -name node_modules -o -name target -o -name build -o -name '.*' \) -prune -o \
    -type f \( -name 'application*.yml' -o -name 'application*.yaml' -o -name 'application*.properties' \) -print 2>/dev/null | sort
)

existing_build_files=()
for b in "${BUILD_FILES[@]}"; do [ -f "$b" ] && existing_build_files+=("$b"); done

# JPA projects must turn Open Session in View off.
if grep -q 'data-jpa' "${existing_build_files[@]}" 2>/dev/null; then
  found=0
  for c in ${configs[@]+"${configs[@]}"}; do
    if grep -Eq 'open-in-view[: =]+ *false' "$c"; then found=1; fi
  done
  if [ "$found" != 1 ]; then
    finding java-jpa-osiv application.yml "spring.jpa.open-in-view is not set to false in any application config (Boot leaves it on)" \
      "set spring.jpa.open-in-view: false in application.yml"
    exit 1
  fi
fi

# Flyway owns the schema: Hibernate must not generate or alter it.
for c in ${configs[@]+"${configs[@]}"}; do
  if grep -Eq 'ddl-auto[: =]+ *(update|create|create-drop)' "$c"; then
    finding java-flyway-owns-schema "${c#./}" "hibernate ddl-auto generates the schema" "set ddl-auto to validate or none and write a Flyway migration"
    exit 1
  fi
done

step ci java-one-gate-command "fix what the build reports above (tests, Checkstyle, SpotBugs, Enforcer)" "${BUILD[@]}"
echo "java-validate: all checks passed"
