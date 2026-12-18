# Pack kubernetes-k3s, rule k8s-hpa-owns-replicas. Run by the gate as
# `conftest test --combine --namespace combined` over the rendered output, so the policy sees every document at once.
# Why: when Git sets spec.replicas, each reconcile resets the count the HPA chose (Kubernetes HPA docs; Flux blog
# 2026-08-03 on drift detection).
package combined

import rego.v1

docs contains d if {
	some f in input
	is_array(f.contents)
	some d in f.contents
}

docs contains d if {
	some f in input
	is_object(f.contents)
	d := f.contents
}

deny contains msg if {
	some hpa in docs
	hpa.kind == "HorizontalPodAutoscaler"
	ref := hpa.spec.scaleTargetRef
	some w in docs
	w.kind == ref.kind
	w.metadata.name == ref.name
	object.get(w.metadata, "namespace", "") == object.get(hpa.metadata, "namespace", "")
	w.spec.replicas
	msg := sprintf("%s %s: sets spec.replicas, but HorizontalPodAutoscaler %s scales it; remove spec.replicas",
		[w.kind, w.metadata.name, hpa.metadata.name])
}
