# Trivy checks that the kubernetes-k3s pack owns. docker-validate.sh passes this file to `trivy config` as
# --ignore-policy only when the repo has a kustomization or a Helm chart, which the kubernetes-k3s gate renders and
# checks. Trivy cannot see hostUsers: false, so it flags SYS_ADMIN (KSV-0005) and NET_RAW (KSV-0119) even in a pod
# whose capabilities stay inside its own user namespace. Rule k8s-host-privilege checks both and knows user
# namespaces. An ignore policy, not an ignore file: Trivy reads one ignore file, and that stays the repo's own.
package trivy

import rego.v1

default ignore := false

ignore if input.ID in {"KSV-0005", "KSV-0119"}
