# Pack kubernetes-k3s, rule k8s-flux-current-apis. NOT RUN against conftest when written.
package main

import rego.v1

# Flux 2.7 removed the v1beta1 and v2beta1 APIs.
deny contains msg if {
	parts := split(input.apiVersion, "/")
	count(parts) == 2
	endswith(parts[0], "fluxcd.io")
	parts[1] in {"v1beta1", "v2beta1"}
	msg := sprintf("%s %s uses removed Flux API %s: run flux migrate", [input.kind, input.metadata.name, input.apiVersion])
}
