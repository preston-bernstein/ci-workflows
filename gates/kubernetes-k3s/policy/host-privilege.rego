# Pack kubernetes-k3s, rule k8s-host-privilege. Run by the gate as
# `conftest test --combine --namespace combined` over the rendered output, the same input kube-linter sees.
# Why: root, SYS_ADMIN, NET_RAW and privilege escalation are host privileges in a normal pod. A pod with
# hostUsers: false runs in its own user namespace, so its root maps to an unprivileged host user and its
# capabilities reach only that namespace (Kubernetes docs, "Use a User Namespace With a Pod"). Such a pod may run
# as root and add SYS_ADMIN, but only with the runtime's default capabilities, no escalation, no host path and
# no API token. kube-linter cannot tell the two apart, so this policy owns these checks.
package combined

import rego.v1

# The container runtime's default capabilities, plus SYS_ADMIN. A build daemon needs them to start its own
# containers; anything else (SYS_PTRACE, SYS_MODULE, ...) stays denied even in a user namespace.
userns_caps := {
	"AUDIT_WRITE", "CHOWN", "DAC_OVERRIDE", "FOWNER", "FSETID", "KILL", "MKNOD", "NET_BIND_SERVICE",
	"NET_RAW", "SETFCAP", "SETGID", "SETPCAP", "SETUID", "SYS_ADMIN", "SYS_CHROOT",
}

host_docs contains d if {
	some f in input
	is_array(f.contents)
	some d in f.contents
}

host_docs contains d if {
	some f in input
	is_object(f.contents)
	d := f.contents
}

pod_spec(d) := d.spec if d.kind == "Pod"

pod_spec(d) := d.spec.template.spec if d.kind in {"Deployment", "StatefulSet", "DaemonSet", "Job", "ReplicaSet"}

pod_spec(d) := d.spec.jobTemplate.spec.template.spec if d.kind == "CronJob"

workloads contains [d, spec] if {
	some d in host_docs
	spec := pod_spec(d)
}

containers(spec) := array.concat(object.get(spec, "containers", []), object.get(spec, "initContainers", []))

in_user_namespace(spec) if spec.hostUsers == false

cap_name(c) := trim_prefix(upper(c), "CAP_")

added_caps(c) := {cap_name(x) | some x in object.get(c, ["securityContext", "capabilities", "add"], [])}

dropped_caps(c) := {cap_name(x) | some x in object.get(c, ["securityContext", "capabilities", "drop"], [])}

# The container's own setting wins over the pod's, as in Kubernetes. null when neither sets it.
effective(spec, c, key) := object.get(c, ["securityContext", key], object.get(spec, ["securityContext", key], null))

runs_as_root(spec, c) if effective(spec, c, "runAsUser") == 0

runs_as_root(spec, c) if {
	effective(spec, c, "runAsUser") == null
	effective(spec, c, "runAsNonRoot") != true
}

where(d, c) := sprintf("%s %s container %s", [d.kind, d.metadata.name, c.name])

# ---------------------------------------------------------------- normal pods

host_containers contains [d, spec, c] if {
	some [d, spec] in workloads
	not in_user_namespace(spec)
	some c in containers(spec)
}

host_findings contains [d, c, "runs as root; set runAsNonRoot: true and a non-zero runAsUser"] if {
	some [d, spec, c] in host_containers
	runs_as_root(spec, c)
}

host_findings contains [d, c, "allows privilege escalation; set allowPrivilegeEscalation: false"] if {
	some [d, _, c] in host_containers
	c.securityContext.allowPrivilegeEscalation == true
}

host_findings contains [d, c, "adds SYS_ADMIN"] if {
	some [d, _, c] in host_containers
	"SYS_ADMIN" in added_caps(c)
}

host_findings contains [d, c, "keeps NET_RAW; drop ALL and do not add NET_RAW"] if {
	some [d, _, c] in host_containers
	not "ALL" in dropped_caps(c)
	not "NET_RAW" in dropped_caps(c)
}

host_findings contains [d, c, "keeps NET_RAW; drop ALL and do not add NET_RAW"] if {
	some [d, _, c] in host_containers
	"NET_RAW" in added_caps(c)
}

deny contains msg if {
	some [d, c, finding] in host_findings
	msg := sprintf("%s %s", [where(d, c), finding])
}

# ---------------------------------------------------------------- pods in their own user namespace

userns_workloads contains [d, spec] if {
	some [d, spec] in workloads
	in_user_namespace(spec)
}

userns_containers contains [d, c] if {
	some [d, spec] in userns_workloads
	some c in containers(spec)
}

userns_findings contains [d, c, "must set allowPrivilegeEscalation: false"] if {
	some [d, c] in userns_containers
	not c.securityContext.allowPrivilegeEscalation == false
}

userns_findings contains [d, c, "must not be privileged"] if {
	some [d, c] in userns_containers
	c.securityContext.privileged == true
}

userns_findings contains [d, c, "must drop ALL capabilities"] if {
	some [d, c] in userns_containers
	not "ALL" in dropped_caps(c)
}

userns_findings contains [d, c, msg] if {
	some [d, c] in userns_containers
	extra := added_caps(c) - userns_caps
	count(extra) > 0
	msg := sprintf("adds %v, beyond the runtime defaults and SYS_ADMIN", [sort(extra)])
}

deny contains msg if {
	some [d, c, finding] in userns_findings
	msg := sprintf("%s (hostUsers: false) %s", [where(d, c), finding])
}

deny contains msg if {
	some [d, spec] in userns_workloads
	some v in object.get(spec, "volumes", [])
	v.hostPath
	msg := sprintf("%s %s (hostUsers: false) mounts hostPath %s; use another volume type", [d.kind, d.metadata.name, v.name])
}

deny contains msg if {
	some [d, spec] in userns_workloads
	not spec.automountServiceAccountToken == false
	msg := sprintf("%s %s (hostUsers: false) must set automountServiceAccountToken: false", [d.kind, d.metadata.name])
}
