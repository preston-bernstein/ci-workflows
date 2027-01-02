"""The shared Renovate preset (default.json): quiet-hours schedule, digest pinning, safe automerge, and the
annotation regex that finds Ansible and compose tool pins Renovate cannot see natively."""
import json
import re
from pathlib import Path

import pytest

PRESET = Path(__file__).resolve().parent.parent / "default.json"


@pytest.fixture(scope="module")
def preset():
    return json.loads(PRESET.read_text())


def test_runs_in_quiet_hours_eastern(preset):
    assert preset["timezone"] == "America/New_York"
    assert preset["schedule"] == ["after 2am and before 7am"]


def test_pins_action_digests(preset):
    assert "helpers:pinGitHubActionDigests" in preset["extends"]


def test_waits_a_week_before_a_new_release(preset):
    assert preset["minimumReleaseAge"] == "7 days"


def test_automerge_is_limited_to_safe_updates(preset):
    rules = [r for r in preset["packageRules"] if r.get("automerge")]
    assert rules, "some automerge rule must exist"
    for rule in rules:
        assert "major" not in rule.get("matchUpdateTypes", [])
        assert rule.get("matchUpdateTypes") or rule.get("matchDepTypes")
    assert preset["platformAutomerge"] is False


def test_ansible_pin_annotation_is_parsed(preset):
    manager = preset["customManagers"][0]
    sample = (
        "    # renovate: datasource=github-releases depName=docker/compose\n"
        "    compose_version: v5.8.1\n"
    )
    match = re.search(manager["matchStrings"][0].replace("(?<", "(?P<"), sample)
    assert match
    assert match.group("depName") == "docker/compose"
    assert match.group("datasource") == "github-releases"
    assert match.group("currentValue") == "v5.8.1"


def test_annotation_handles_quoted_values(preset):
    manager = preset["customManagers"][0]
    sample = '# renovate: datasource=github-releases depName=openbao/openbao\nbao_version: "2.7.3"\n'
    match = re.search(manager["matchStrings"][0].replace("(?<", "(?P<"), sample)
    assert match.group("currentValue") == "2.7.3"


def test_digest_and_pin_updates_skip_the_release_age_wait(preset):
    # A digest or pin has no release date, so Renovate leaves renovate/stability-days pending forever and
    # automerge never fires (seen on fashion-monitor PR 49).
    rule = next(
        r for r in preset["packageRules"]
        if {"pin", "pinDigest", "digest"} <= set(r.get("matchUpdateTypes", [])) and "minimumReleaseAge" in r
    )
    assert rule["minimumReleaseAge"] is None


def test_gates_pin_is_found_and_bumped_with_its_tag(preset):
    manager = next(m for m in preset["customManagers"] if "gates" in m["description"])
    pin = "GATES_VERSION=1.0.0\nGATES_SHA=" + "a" * 40 + "\n"
    match = re.search(manager["matchStrings"][0].replace("(?<", "(?P<"), pin)
    assert match and match["currentValue"] == "1.0.0" and match["currentDigest"] == "a" * 40
    assert re.search(manager["managerFilePatterns"][0].strip("/"), ".gates-pin")
    assert manager["datasourceTemplate"] == "github-tags" and manager["extractVersionTemplate"] == "^gates-v(?<version>.+)$"


def test_a_gates_bump_automerges_only_below_a_major(preset):
    rule = next(r for r in preset["packageRules"] if r.get("matchDepNames") == ["preston-bernstein/ci-workflows"])
    assert rule["automerge"] is True and "major" not in rule["matchUpdateTypes"]


def gates_rules(preset, manager):
    return [r for r in preset["packageRules"]
            if r.get("matchDepNames") == ["preston-bernstein/ci-workflows"] and r.get("matchManagers") == [manager]]


def test_the_workflow_sha_and_the_gates_pin_share_one_renovate_group(preset):
    """A repo pins the reusable gates workflow by SHA and the bundle in .gates-pin. If Renovate moved one without the
    other, CI would run a different bundle than a local run. Both are the same dependency in one group, one PR."""
    pin_group = next(r for r in gates_rules(preset, "custom.regex") if r.get("groupName"))
    uses_group = next(r for r in gates_rules(preset, "github-actions") if r.get("groupName"))
    assert uses_group["groupName"] == pin_group["groupName"] == "gate bundle"
    # Other ci-workflows reusable workflows (python.yml and so on) are not the bundle: only a gates-v tag is.
    assert uses_group["matchCurrentValue"] == "/^gates-v/"
    assert uses_group["automerge"] is True and "major" not in uses_group["matchUpdateTypes"]


def test_the_workflow_tag_is_listed_from_tags_and_compared_as_a_version(preset):
    """A `# gates-vX.Y.Z` comment does not start like a version, so Renovate only follows the digest of that one
    tag and never bumps it: the .gates-pin moved alone and the repo's pin test failed."""
    rule = next(r for r in gates_rules(preset, "github-actions") if "versioning" in r)
    assert rule["matchCurrentValue"] == "/^gates-v/"
    assert rule["overrideDatasource"] == "github-tags"
    assert "extractVersion" not in rule, "extractVersion rewrites the releases but not the current value"
    pattern = rule["versioning"].removeprefix("regex:").replace("(?<", "(?P<")
    assert re.search(pattern, "gates-v1.4.10")["patch"] == "10"
    assert not re.search(pattern, "v1.4")


def test_the_gate_bundle_group_rules_come_after_the_generic_action_group(preset):
    names = [r.get("groupName") for r in preset["packageRules"]]
    assert names.index("gate bundle") > names.index("github actions")


def test_every_update_of_a_repo_lands_in_one_pull_request(preset):
    # One PR per repo per day, not one per package. The catch-all is last, so no earlier group can split it off.
    # Only the groups that must move on their own come after the catch-all.
    rules = preset["packageRules"]
    catch_all = next(i for i, r in enumerate(rules) if r.get("groupName") == "daily dependencies")
    assert rules[catch_all]["matchPackageNames"] == ["*"]
    assert {r["groupName"] for r in rules[catch_all + 1:] if "groupName" in r} == {"node runtime", "python runtime", "gate bundle", "runtime image digests"}
    assert preset["separateMajorMinor"] is False


def test_typescript_is_held_below_what_the_tools_support(preset):
    # typescript-eslint needs <6.1.0 and nx needs ^5 or ^6, so TypeScript 7 breaks npm install.
    rules = [r for r in preset["packageRules"] if r.get("matchPackageNames") == ["typescript"]]
    assert [r["allowedVersions"] for r in rules] == ["<6.1.0"]


def rules_for(preset, name):
    return [r for r in preset["packageRules"] if name in r.get("matchDepNames", r.get("matchPackageNames", []))]


@pytest.mark.parametrize("name,limit", [("node", "<25"), ("@types/node", "<25"), ("ubuntu", "<26"),
                                        ("inngest", "<4"), ("storybook", "<11"), ("@storybook/**", "<11")])  # fmt: skip
def test_majors_known_to_break_are_held_for_every_repo(preset, name, limit):
    assert [r["allowedVersions"] for r in rules_for(preset, name) if "allowedVersions" in r] == [limit]


def snapshot_pattern(preset):
    rule = next(r for r in preset["packageRules"] if r.get("allowedVersions", "").startswith("!/"))
    assert rule["matchDatasources"] == ["npm"]
    return rule["allowedVersions"][2:-1]


@pytest.mark.parametrize("version", ["1.0.0-rc.5-ab785fc", "5.0.0-canary.2", "0.0.0-experimental-1", "7.0.0-dev.20261201"])
def test_snapshot_builds_are_never_proposed(preset, version):
    assert re.search(snapshot_pattern(preset), version)


@pytest.mark.parametrize("version", ["1.0.0", "1.0.0-rc.6", "8.1.0-beta.2", "22.12.0"])
def test_ordinary_versions_are_still_proposed(preset, version):
    assert not re.search(snapshot_pattern(preset), version)


def group_of(preset, dep, manager, update="minor"):
    """The group the last matching rule gives a dependency, as Renovate merges rules in order."""
    group = None
    for rule in preset["packageRules"]:
        checks = {"matchDepNames": dep, "matchManagers": manager, "matchUpdateTypes": update}
        if all(value in rule[key] for key, value in checks.items() if key in rule) and "groupName" in rule:
            names = rule.get("matchPackageNames", ["*"])
            current_ok = "matchCurrentValue" not in rule
            if (names == ["*"] or dep in names) and current_ok and "matchDatasources" not in rule:
                group = rule["groupName"]
    return group


@pytest.mark.parametrize("dep,manager,group", [("node", "nvm", "node runtime"), ("node", "dockerfile", "node runtime"),
                                               ("@types/node", "npm", "node runtime"), ("node", "custom.regex", "node runtime"),
                                               ("python", "dockerfile", "python runtime"),
                                               ("preston-bernstein/ci-workflows", "custom.regex", "gate bundle"),
                                               ("vitest", "npm", "daily dependencies")])  # fmt: skip
def test_things_that_must_move_together_get_their_own_pull_request(preset, dep, manager, group):
    assert group_of(preset, dep, manager) == group


def test_our_own_gate_bundle_reaches_repos_at_once(preset):
    # A week of release age plus the two-PR limit left every repo a version behind and bumps were made by hand.
    rules = [r for r in gates_rules(preset, "custom.regex") + gates_rules(preset, "github-actions") if "groupName" in r]
    for rule in rules:
        assert rule["minimumReleaseAge"] is None
        assert (rule["prConcurrentLimit"], rule["prHourlyLimit"], rule["prPriority"]) == (0, 0, 10)


@pytest.mark.parametrize("line,dep,value", [("      node-versions: '[\"22\"]'", "node", "22"),
                                            ("      python-versions: '[\"3.12\"]'", "python", "3.12")])  # fmt: skip
def test_ci_matrix_inputs_move_with_the_runtime(preset, line, dep, value):
    found = []
    for manager in preset["customManagers"]:
        match = re.search(manager["matchStrings"][0].replace("(?<", "(?P<"), line)
        if match:
            found.append((manager["depNameTemplate"], match["currentValue"]))
    assert found == [(dep, value)]


def test_the_published_bundle_is_not_edited_by_renovate():
    config = json.loads((PRESET.parent / "renovate.json").read_text())
    assert "gates/**" in config["ignorePaths"]


def test_a_runtime_image_digest_does_not_collide_with_its_major(preset):
    # In one branch Renovate keeps only one of the two, and the digest of the old major won: the image stayed behind.
    rule = preset["packageRules"][-1]
    assert rule["matchDatasources"] == ["docker"] and rule["matchUpdateTypes"] == ["digest"]
    assert rule["matchDepNames"] == ["node", "python"] and rule["groupName"] == "runtime image digests"


def test_a_runtime_image_does_not_wait_out_a_tag_that_is_pushed_again_and_again(preset):
    # node:24-bookworm-slim is rebuilt more often than weekly, so the age wait left the Dockerfile on 22
    # while .nvmrc and CI moved.
    rule = next(r for r in preset["packageRules"] if r.get("matchDatasources") == ["docker"] and r.get("matchUpdateTypes") == ["major", "minor"])
    assert rule["matchDepNames"] == ["node", "python"] and rule["minimumReleaseAge"] is None


def test_every_open_branch_follows_its_base(preset):
    # "auto" rebases a manual-merge PR only on a conflict, so it fell dozens of commits behind.
    assert preset.get("rebaseWhen") == "behind-base-branch"
