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


def test_the_workflow_tag_is_read_the_same_way_as_the_pin_tag(preset):
    manager = next(m for m in preset["customManagers"] if "gates" in m["description"])
    rule = next(r for r in gates_rules(preset, "github-actions") if "extractVersion" in r)
    assert rule["extractVersion"] == manager["extractVersionTemplate"]
    assert rule["versioning"] == manager["versioningTemplate"]
    assert rule["matchCurrentValue"] == "/^gates-v/"


def test_the_gate_bundle_group_rules_come_after_the_generic_action_group(preset):
    names = [r.get("groupName") for r in preset["packageRules"]]
    assert names.index("gate bundle") > names.index("github actions")


def test_every_update_of_a_repo_lands_in_one_pull_request(preset):
    # One PR per repo per day, not one per package. The catch-all is last, so no earlier group can split it off.
    last = preset["packageRules"][-1]
    assert last["matchPackageNames"] == ["*"] and last["groupName"] == "daily dependencies"
    assert preset["separateMajorMinor"] is False


def test_typescript_is_held_below_what_the_tools_support(preset):
    # typescript-eslint needs <6.1.0 and nx needs ^5 or ^6, so TypeScript 7 breaks npm install.
    rules = [r for r in preset["packageRules"] if r.get("matchPackageNames") == ["typescript"]]
    assert [r["allowedVersions"] for r in rules] == ["<6.1.0"]
