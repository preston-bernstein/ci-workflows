# Pack kubernetes-k3s, rule k8s-versions-pinned. NOT RUN against conftest when written.
package main

import rego.v1

pod_spec := input.spec if input.kind == "Pod"

pod_spec := input.spec.template.spec if input.kind in {"Deployment", "StatefulSet", "DaemonSet", "Job", "ReplicaSet"}

pod_spec := input.spec.jobTemplate.spec.template.spec if input.kind == "CronJob"

all_containers contains c if some c in pod_spec.containers

all_containers contains c if some c in pod_spec.initContainers

has_digest(image) if contains(image, "@sha256:")

has_tag(image) if {
	parts := split(image, "/")
	contains(parts[count(parts) - 1], ":")
}

deny contains msg if {
	some c in all_containers
	not has_digest(c.image)
	not has_tag(c.image)
	msg := sprintf("%s %s: image %s has no tag or digest", [input.kind, input.metadata.name, c.image])
}

deny contains msg if {
	some c in all_containers
	endswith(c.image, ":latest")
	msg := sprintf("%s %s: image %s uses :latest", [input.kind, input.metadata.name, c.image])
}
