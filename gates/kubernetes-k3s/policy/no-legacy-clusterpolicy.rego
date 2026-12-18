# Pack kubernetes-k3s, rule k8s-kyverno-cel. NOT RUN against conftest when written.
package main

import rego.v1

# Kyverno 1.17 made the CEL policy types GA and deprecated ClusterPolicy and CleanupPolicy.
deny contains msg if {
	startswith(input.apiVersion, "kyverno.io/")
	input.kind in {"ClusterPolicy", "CleanupPolicy", "ClusterCleanupPolicy"}
	msg := sprintf("%s %s is legacy: write a CEL policy (ValidatingPolicy, MutatingPolicy) instead", [input.kind, input.metadata.name])
}
