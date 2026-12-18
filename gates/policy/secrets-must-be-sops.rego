# Pack kubernetes-k3s, rule k8s-secrets-sops. NOT RUN against conftest when written.
package main

import rego.v1

# A Secret in Git must be SOPS-encrypted: sops adds a top-level `sops:` block.
# A chart-generated Secret can opt out with the annotation policy.pack/allow-plaintext-secret: "true".
deny contains msg if {
	input.kind == "Secret"
	not input.sops
	not input.metadata.annotations["policy.pack/allow-plaintext-secret"] == "true"
	msg := sprintf("Secret %s has no sops block: encrypt it with SOPS (age)", [input.metadata.name])
}
