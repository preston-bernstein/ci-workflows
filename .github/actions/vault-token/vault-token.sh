#!/usr/bin/env bash
# Log in to OpenBao with the GitHub Actions OIDC token and read github/token/<permission set> for this repo.
# The role and the permission set are both the repo name. OpenBao binds the role to this owner and repo, so a job
# cannot ask for another repo's token. The token is read-only, limited to the dependency repos the vault lists,
# and dies within the hour. It is masked in logs and written with mode 600 to the runner's own home.
set -uo pipefail
addr="${VT_ADDR:-https://10.0.0.241:8200}"
audience="${VT_AUDIENCE:-https://bao.houseoflight.dev}"
mount="${VT_JWT_MOUNT:-jwt-github}"
role="${VT_ROLE:-${GITHUB_REPOSITORY#*/}}"
permset="${VT_PERMISSIONSET:-${role}}"
out="${VT_OUT:-${HOME}/.dep-token}"
out="${out/#\~/${HOME}}"
cacert="${VT_CACERT:-${GITHUB_ACTION_PATH:-.}/vault-ca.crt}"
strict="${VT_STRICT:-false}"

fail() {
  echo "vault-token: $1" >&2
  if [[ "${strict}" == "true" ]]; then exit 1; fi
  echo "::warning::vault-token: $1; the job goes on without a vault token"
  exit 0
}

if [[ -e "${out}" && "${VT_OVERWRITE:-false}" != "true" ]]; then
  echo "vault-token: ${out} exists; keeping it"
  exit 0
fi
[[ -n "${ACTIONS_ID_TOKEN_REQUEST_URL:-}" && -n "${ACTIONS_ID_TOKEN_REQUEST_TOKEN:-}" ]] \
  || fail "no OIDC request URL; the job needs 'permissions: id-token: write'"
[[ -n "${role}" ]] || fail "no repo name to use as the role"

curl_args=(-sS -m 15 --fail-with-body)
[[ "${addr}" == https://* ]] && curl_args+=(--cacert "${cacert}")

jwt="$(curl "${curl_args[@]}" -H "Authorization: bearer ${ACTIONS_ID_TOKEN_REQUEST_TOKEN}" \
  "${ACTIONS_ID_TOKEN_REQUEST_URL}&audience=${audience}" 2>/dev/null | jq -er .value)" || fail "could not get the OIDC token from GitHub"
echo "::add-mask::${jwt}"

client="$(jq -n --arg role "${role}" --arg jwt "${jwt}" '{role: $role, jwt: $jwt}' \
  | curl "${curl_args[@]}" -d @- "${addr}/v1/auth/${mount}/login" 2>/dev/null | jq -er .auth.client_token)" \
  || fail "OpenBao login failed (sealed, unreachable, or the role does not match this repo)"
echo "::add-mask::${client}"

token="$(curl "${curl_args[@]}" -H "X-Vault-Token: ${client}" "${addr}/v1/github/token/${permset}" 2>/dev/null | jq -er .data.token)" \
  || fail "could not read github/token/${permset}"
echo "::add-mask::${token}"
if [[ ! "${token}" =~ ^[A-Za-z0-9_.-]+$ ]]; then fail "the token has an unexpected shape"; fi

umask 077
mkdir -p "$(dirname "${out}")"
printf '%s\n' "${token}" >"${out}"
echo "vault-token: wrote a ${permset} token to ${out}"
