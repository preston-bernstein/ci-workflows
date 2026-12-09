#!/usr/bin/env bash
# Point git at HTTPS for github.com. With a dependency token at $HOME/.dep-token, use it; without one, go anonymous.
# The token is read-only, limited to the repos the broker's deps.json lists, and dies within the hour.
# It goes into the job's own git config (the runner home is wiped after the job) and is masked in logs.
set -euo pipefail
token_file="${HOME}/.dep-token"
base="https://github.com/"
if [[ -e "${token_file}" ]]; then
  mode="$(stat -c '%a' "${token_file}" 2>/dev/null || stat -f '%Lp' "${token_file}")"
  if [[ "${mode}" != "600" && "${mode}" != "400" ]]; then
    echo "dep-auth: the token file has mode ${mode}; it must be 600" >&2
    exit 1
  fi
  token="$(tr -d '\n' <"${token_file}")"
  if [[ ! "${token}" =~ ^[A-Za-z0-9_.-]+$ ]]; then
    echo "dep-auth: the token file holds an unexpected value" >&2
    exit 1
  fi
  echo "::add-mask::${token}"
  base="https://x-access-token:${token}@github.com/"
else
  echo "dep-auth: no dependency token on this runner; only public repos will clone"
fi
git config --global --add "url.${base}.insteadOf" "ssh://git@github.com/"
git config --global --add "url.${base}.insteadOf" "git@github.com:"
if [[ "${base}" != "https://github.com/" ]]; then
  git config --global --add "url.${base}.insteadOf" "https://github.com/"
fi
echo "GIT_TERMINAL_PROMPT=0" >>"${GITHUB_ENV}"
