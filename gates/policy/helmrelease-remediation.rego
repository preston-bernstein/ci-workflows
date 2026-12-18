# Pack kubernetes-k3s, rule k8s-helmrelease-remediation. NOT RUN against conftest when written.
package main

import rego.v1

is_helmrelease if {
	input.kind == "HelmRelease"
	startswith(input.apiVersion, "helm.toolkit.fluxcd.io/")
}

deny contains msg if {
	is_helmrelease
	not input.spec.install.remediation.retries
	msg := sprintf("HelmRelease %s: set spec.install.remediation.retries", [input.metadata.name])
}

deny contains msg if {
	is_helmrelease
	not input.spec.upgrade.remediation.retries
	msg := sprintf("HelmRelease %s: set spec.upgrade.remediation.retries", [input.metadata.name])
}

deny contains msg if {
	is_helmrelease
	not input.spec.upgrade.cleanupOnFail
	msg := sprintf("HelmRelease %s: set spec.upgrade.cleanupOnFail: true", [input.metadata.name])
}
