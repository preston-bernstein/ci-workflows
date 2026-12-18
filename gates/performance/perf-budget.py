"""Fail a pull request when a configured hot path regresses in CPU time."""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import select
import statistics
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn

DEFAULT_CONFIG = ".performance-config"
DEFAULT_PAIRS = 12
DEFAULT_TIMEOUT_SECONDS = 300.0
BOOTSTRAP_RESAMPLES = 2000
BOOTSTRAP_SEED = 42
NOISY_INTERVAL_POINTS = 40.0
ALLOWED_BUDGET_KEYS = frozenset({"name", "command", "max_slowdown_pct", "max_seconds"})


class ConfigError(ValueError):
    """Raised when CLI arguments or budget configuration are invalid."""


@dataclass(frozen=True)
class BudgetSpec:
    """Validated performance budget entry."""

    name: str
    command: list[str]
    max_slowdown_pct: float | None = None
    max_seconds: float | None = None


@dataclass(frozen=True)
class CliOptions:
    """Validated command-line flags."""

    base_dir: Path
    head_dir: Path
    config_rel: str
    pairs: int
    json_out: Path | None


@dataclass(frozen=True)
class RunSample:
    """Outcome and child CPU usage from one command invocation."""

    ok: bool
    cpu_seconds: float
    timed_out: bool
    error: str


@dataclass(frozen=True)
class RunContext:
    """Directories and limits for running paired benchmarks."""

    base_dir: Path
    head_dir: Path
    pairs: int
    timeout: float = DEFAULT_TIMEOUT_SECONDS


@dataclass(frozen=True)
class MeasureRuns:
    """Collected CPU samples across warm-up and paired runs."""

    status: str
    pairs: list[tuple[float, float]]
    head_samples: list[float]
    error: str


@dataclass(frozen=True)
class PairStats:
    """Summary medians and bootstrap confidence interval for paired runs."""

    base_median: float
    head_median: float
    slowdown_pct: float
    ci_low_pct: float
    ci_high_pct: float


@dataclass(frozen=True)
class BudgetResult:
    """Evaluated outcome and findings for one budget."""

    name: str
    base_median: float | None
    head_median: float | None
    slowdown_pct: float | None
    ci_low_pct: float | None
    ci_high_pct: float | None
    verdict: str
    findings: list[str]


Runner = Callable[[list[str], Path], RunSample]


class _CliArgumentParser(argparse.ArgumentParser):
    """ArgumentParser that raises ConfigError instead of exiting directly."""

    def error(self, message: str) -> NoReturn:
        raise ConfigError(message)


def _parse_positive_number(raw: object, field: str, budget_name: str) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ConfigError(f"budget '{budget_name}' {field} must be a positive number")
    value = float(raw)
    if not math.isfinite(value) or value <= 0.0:
        raise ConfigError(f"budget '{budget_name}' {field} must be a positive number")
    return value


def _optional_limit(entry: Mapping[object, object], key: str, budget_name: str) -> float | None:
    if key not in entry:
        return None
    return _parse_positive_number(entry[key], key, budget_name)


def _parse_command(raw: object, budget_name: str) -> list[str]:
    err = f"budget '{budget_name}' command must be a non-empty list of strings"
    if not isinstance(raw, list) or not raw:
        raise ConfigError(err)
    parts: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item:
            raise ConfigError(err)
        parts.append(item)
    return parts


def _parse_single_budget(entry: object, seen_names: set[str]) -> BudgetSpec:
    if not isinstance(entry, dict):
        raise ConfigError("each budget entry must be a JSON object")
    unknown = set(entry.keys()) - ALLOWED_BUDGET_KEYS
    if unknown:
        bad = ", ".join(sorted(str(key) for key in unknown))
        raise ConfigError(f"unknown budget key(s): {bad}")
    raw_name = entry.get("name")
    if not isinstance(raw_name, str) or not raw_name.strip():
        raise ConfigError("budget is missing a non-empty string 'name'")
    if raw_name in seen_names:
        raise ConfigError(f"duplicate budget name: '{raw_name}'")
    seen_names.add(raw_name)
    command = _parse_command(entry.get("command"), raw_name)
    slowdown = _optional_limit(entry, "max_slowdown_pct", raw_name)
    max_sec = _optional_limit(entry, "max_seconds", raw_name)
    return BudgetSpec(raw_name, command, slowdown, max_sec)


def parse_config_data(raw: object) -> list[BudgetSpec]:
    """Validate decoded JSON config data and return budget specifications."""
    if not isinstance(raw, dict):
        raise ConfigError("config root must be a JSON object")
    if "budgets" not in raw:
        raise ConfigError("config missing required 'budgets' list")
    extra_keys = set(raw.keys()) - {"budgets"}
    if extra_keys:
        bad = ", ".join(sorted(str(key) for key in extra_keys))
        raise ConfigError(f"unknown top-level config key(s): {bad}")
    raw_budgets = raw["budgets"]
    if not isinstance(raw_budgets, list):
        raise ConfigError("'budgets' must be a list")
    seen: set[str] = set()
    return [_parse_single_budget(item, seen) for item in raw_budgets]


def load_config(config_path: Path) -> list[BudgetSpec] | None:
    """Load budgets from config_path, returning None when the file is absent."""
    if not config_path.exists():
        return None
    if not config_path.is_file():
        raise ConfigError(f"config path is not a regular file: {config_path}")
    try:
        content = config_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"failed to read config {config_path}: {exc}") from exc
    try:
        decoded: object = json.loads(content)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"invalid JSON in {config_path}: {exc.msg}") from exc
    return parse_config_data(decoded)


def median_value(values: list[float]) -> float:
    """Return the median of a non-empty list of floats."""
    if not values:
        raise ValueError("values must not be empty")
    return float(statistics.median(values))


def pair_slowdown_pcts(pairs: list[tuple[float, float]]) -> list[float]:
    """Return per-pair percentage slowdown values (head / base - 1) * 100."""
    if not pairs:
        raise ValueError("pairs must not be empty")
    return [(head / max(base, 1e-9) - 1.0) * 100.0 for base, head in pairs]


def percentile_sorted(sorted_values: list[float], quantile: float) -> float:
    """Compute linear-interpolated quantile in [0, 1] from sorted values."""
    if not sorted_values:
        raise ValueError("sorted_values must not be empty")
    if quantile < 0.0 or quantile > 1.0:
        raise ValueError("quantile must be between 0.0 and 1.0")
    if len(sorted_values) == 1:
        return sorted_values[0]
    pos = quantile * (len(sorted_values) - 1)
    low = math.floor(pos)
    high = math.ceil(pos)
    return sorted_values[low] + (pos - low) * (sorted_values[high] - sorted_values[low])


def bootstrap_median_ci(
    values: list[float],
    resamples: int = BOOTSTRAP_RESAMPLES,
    seed: int = BOOTSTRAP_SEED,
) -> tuple[float, float]:
    """Compute a seeded 95% bootstrap confidence interval of the median."""
    if not values:
        raise ValueError("values must not be empty")
    if resamples < 1:
        raise ValueError("resamples must be at least 1")
    rng = random.Random(seed)
    size = len(values)
    medians = [float(statistics.median(rng.choices(values, k=size))) for _ in range(resamples)]
    medians.sort()
    return (percentile_sorted(medians, 0.025), percentile_sorted(medians, 0.975))


def summarize_pairs(
    pairs: list[tuple[float, float]],
    resamples: int = BOOTSTRAP_RESAMPLES,
    seed: int = BOOTSTRAP_SEED,
) -> PairStats:
    """Summarize paired (base, head) CPU measurements with medians and 95% CI."""
    if not pairs:
        raise ValueError("pairs must not be empty")
    base_vals = [base for base, _ in pairs]
    head_vals = [head for _, head in pairs]
    pcts = pair_slowdown_pcts(pairs)
    ci_low, ci_high = bootstrap_median_ci(pcts, resamples=resamples, seed=seed)
    return PairStats(
        base_median=median_value(base_vals),
        head_median=median_value(head_vals),
        slowdown_pct=median_value(pcts),
        ci_low_pct=ci_low,
        ci_high_pct=ci_high,
    )


def _kill_quietly(proc: subprocess.Popen[bytes]) -> None:
    try:
        proc.kill()
    except ProcessLookupError:
        return


def run_command_once(
    command: list[str], cwd: Path, timeout: float = DEFAULT_TIMEOUT_SECONDS
) -> RunSample:
    """Execute command without a shell in cwd and measure child CPU via wait4."""
    r_fd, w_fd = os.pipe()
    try:
        proc: subprocess.Popen[bytes] = subprocess.Popen(
            command,
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            pass_fds=(w_fd,),
        )
    except OSError as exc:
        os.close(r_fd)
        os.close(w_fd)
        return RunSample(ok=False, cpu_seconds=0.0, timed_out=False, error=str(exc))
    os.close(w_fd)
    try:
        ready, _, _ = select.select([r_fd], [], [], timeout)
        timed_out = not ready
        if timed_out:
            _kill_quietly(proc)
        _, status, rusage = os.wait4(proc.pid, 0)
        exit_code = os.waitstatus_to_exitcode(status)
        proc.returncode = exit_code
    finally:
        os.close(r_fd)
    cpu = float(rusage.ru_utime + rusage.ru_stime)
    if timed_out:
        return RunSample(False, cpu, True, f"timed out after {timeout:g}s")
    if exit_code != 0:
        return RunSample(False, cpu, False, f"exit code {exit_code}")
    return RunSample(True, cpu, False, "")


def _make_default_runner(timeout: float) -> Runner:
    def _invoke(command: list[str], cwd: Path) -> RunSample:
        return run_command_once(command, cwd, timeout=timeout)

    return _invoke


def _run_single_pair(
    command: list[str], ctx: RunContext, pair_index: int, runner: Runner
) -> tuple[RunSample, RunSample]:
    if pair_index % 2 == 0:
        base_run = runner(command, ctx.base_dir)
        head_run = runner(command, ctx.head_dir)
        return (base_run, head_run)
    head_run = runner(command, ctx.head_dir)
    base_run = runner(command, ctx.base_dir)
    return (base_run, head_run)


def _check_pair_failure(base_run: RunSample, head_run: RunSample) -> MeasureRuns | None:
    if not head_run.ok:
        kind = "timed_out" if head_run.timed_out else "head_failed"
        return MeasureRuns(kind, [], [], f"head {head_run.error}")
    if base_run.timed_out:
        return MeasureRuns("timed_out", [], [], f"base {base_run.error}")
    return None


def _collect_head_only(
    command: list[str], ctx: RunContext, collected: list[float], runner: Runner
) -> MeasureRuns:
    samples = list(collected)
    while len(samples) < ctx.pairs:
        head_run = runner(command, ctx.head_dir)
        if not head_run.ok:
            kind = "timed_out" if head_run.timed_out else "head_failed"
            return MeasureRuns(kind, [], [], f"head {head_run.error}")
        samples.append(head_run.cpu_seconds)
    return MeasureRuns("new_in_head", [], samples, "")


def _collect_pairs(command: list[str], ctx: RunContext, runner: Runner) -> MeasureRuns:
    paired: list[tuple[float, float]] = []
    heads: list[float] = []
    for idx in range(ctx.pairs):
        base_run, head_run = _run_single_pair(command, ctx, idx, runner)
        failure = _check_pair_failure(base_run, head_run)
        if failure is not None:
            return failure
        if not base_run.ok:
            return _collect_head_only(command, ctx, [*heads, head_run.cpu_seconds], runner)
        paired.append((base_run.cpu_seconds, head_run.cpu_seconds))
        heads.append(head_run.cpu_seconds)
    return MeasureRuns("paired", paired, heads, "")


def measure_budget(
    command: list[str], ctx: RunContext, runner: Runner | None = None
) -> MeasureRuns:
    """Run one warm-up each and N order-swapped pairs for a command."""
    active_runner = runner if runner is not None else _make_default_runner(ctx.timeout)
    base_warm = active_runner(command, ctx.base_dir)
    if base_warm.timed_out:
        return MeasureRuns("timed_out", [], [], f"base {base_warm.error}")
    head_warm = active_runner(command, ctx.head_dir)
    warm_failure = _check_pair_failure(base_warm, head_warm)
    if warm_failure is not None:
        return warm_failure
    if not base_warm.ok:
        return _collect_head_only(command, ctx, [], active_runner)
    return _collect_pairs(command, ctx, active_runner)


def _paired_result(name: str, stats: PairStats, verdict: str, findings: list[str]) -> BudgetResult:
    return BudgetResult(
        name,
        stats.base_median,
        stats.head_median,
        stats.slowdown_pct,
        stats.ci_low_pct,
        stats.ci_high_pct,
        verdict,
        findings,
    )


def _evaluate_new_command(
    budget: BudgetSpec, head_samples: list[float], config_label: str
) -> BudgetResult:
    head_med = median_value(head_samples)
    findings: list[str] = []
    verdict = "new, no base to compare"
    if budget.max_seconds is not None and head_med > budget.max_seconds:
        findings.append(
            f"perf-budget {config_label} {budget.name} took {head_med:.3f}s "
            f"(limit {budget.max_seconds:g}s); fix: make it faster, or raise "
            f"the budget in the same PR with the reason"
        )
        verdict = "FAIL (new, no base to compare)"
    return BudgetResult(budget.name, None, head_med, None, None, None, verdict, findings)


def _evaluate_paired(
    budget: BudgetSpec,
    pairs: list[tuple[float, float]],
    config_label: str,
    seed: int = BOOTSTRAP_SEED,
) -> BudgetResult:
    stats = summarize_pairs(pairs, seed=seed)
    too_slow = budget.max_slowdown_pct is not None and stats.ci_low_pct > budget.max_slowdown_pct
    findings: list[str] = []
    if too_slow:
        findings.append(
            f"perf-budget {config_label} {budget.name} is {stats.slowdown_pct:.1f}% "
            f"slower (limit {budget.max_slowdown_pct:g}%); fix: make it faster, or "
            f"raise the budget in the same PR with the reason"
        )
    if budget.max_seconds is not None and stats.head_median > budget.max_seconds:
        findings.append(
            f"perf-budget {config_label} {budget.name} took {stats.head_median:.3f}s "
            f"(limit {budget.max_seconds:g}s); fix: make it faster, or raise "
            f"the budget in the same PR with the reason"
        )
    # Noise only excuses a missing answer: an interval wholly past the limit, or a missed time limit, is clear.
    noisy = stats.ci_high_pct - stats.ci_low_pct > NOISY_INTERVAL_POINTS
    verdict = "FAIL" if findings else "too noisy to judge" if noisy else "ok"
    return _paired_result(budget.name, stats, verdict, findings)


def evaluate_budget(
    budget: BudgetSpec,
    runs: MeasureRuns,
    config_label: str,
    seed: int = BOOTSTRAP_SEED,
) -> BudgetResult:
    """Evaluate collected benchmark runs against a budget specification."""
    if runs.status == "timed_out":
        msg = (
            f"perf-budget {config_label} {budget.name} timed out ({runs.error}); "
            f"fix: make the command finish within 300s"
        )
        return BudgetResult(budget.name, None, None, None, None, None, "FAIL (timeout)", [msg])
    if runs.status == "head_failed":
        msg = (
            f"perf-budget {config_label} {budget.name} failed in head ({runs.error}); "
            f"fix: make the benchmark command exit 0"
        )
        return BudgetResult(budget.name, None, None, None, None, None, "FAIL (head failed)", [msg])
    if runs.status == "new_in_head":
        return _evaluate_new_command(budget, runs.head_samples, config_label)
    return _evaluate_paired(budget, runs.pairs, config_label, seed=seed)


def _format_sec(val: float | None) -> str:
    return "n/a" if val is None else f"{val:.4f}s"


def _format_pct(val: float | None) -> str:
    return "n/a" if val is None else f"{val:+.1f}%"


def _format_interval(low: float | None, high: float | None) -> str:
    if low is None or high is None:
        return "n/a"
    return f"[{low:+.1f}%, {high:+.1f}%]"


def format_table_header() -> str:
    """Return the column header row for budget summary output."""
    return f"{'name':<16} {'base s':>10} {'head s':>10} {'change %':>10} {'interval':>20}  verdict"


def format_table_row(res: BudgetResult) -> str:
    """Format one budget result as a single table line."""
    base_s = _format_sec(res.base_median)
    head_s = _format_sec(res.head_median)
    chg_s = _format_pct(res.slowdown_pct)
    ci_s = _format_interval(res.ci_low_pct, res.ci_high_pct)
    return f"{res.name:<16} {base_s:>10} {head_s:>10} {chg_s:>10} {ci_s:>20}  {res.verdict}"


def write_json_report(out_path: Path, options: CliOptions, results: list[BudgetResult]) -> None:
    """Write machine-readable benchmark results to out_path."""
    findings = [item for res in results for item in res.findings]
    payload = {
        "config": options.config_rel,
        "pairs": options.pairs,
        "passed": not findings,
        "budgets": [
            {
                "name": res.name,
                "base_s": res.base_median,
                "head_s": res.head_median,
                "change_pct": res.slowdown_pct,
                "interval_pct": (
                    [res.ci_low_pct, res.ci_high_pct]
                    if res.ci_low_pct is not None and res.ci_high_pct is not None
                    else None
                ),
                "verdict": res.verdict,
                "findings": res.findings,
            }
            for res in results
        ],
        "findings": findings,
    }
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"failed to write JSON report {out_path}: {exc}") from exc


def parse_cli_args(argv: list[str] | None = None) -> CliOptions:
    """Parse and validate CLI arguments."""
    parser = _CliArgumentParser(prog="perf-budget.py")
    parser.add_argument("--base", required=True, help="Base branch checkout dir")
    parser.add_argument("--head", required=True, help="Head PR checkout dir")
    parser.add_argument("--config", default=DEFAULT_CONFIG, help="Config path")
    parser.add_argument("--pairs", type=int, default=DEFAULT_PAIRS, help="Pair count")
    parser.add_argument("--json", dest="json_out", default=None, help="JSON output")
    ns = parser.parse_args(argv)
    base_dir = Path(ns.base)
    head_dir = Path(ns.head)
    if not base_dir.is_dir():
        raise ConfigError(f"--base directory does not exist: {base_dir}")
    if not head_dir.is_dir():
        raise ConfigError(f"--head directory does not exist: {head_dir}")
    if ns.pairs < 1:
        raise ConfigError("--pairs must be a positive integer")
    if not ns.config:
        raise ConfigError("--config must not be empty")
    json_out = Path(ns.json_out) if ns.json_out is not None else None
    return CliOptions(base_dir, head_dir, str(ns.config), int(ns.pairs), json_out)


def _emit_results(results: list[BudgetResult]) -> int:
    if results:
        sys.stdout.write(format_table_header() + "\n")
    findings: list[str] = []
    for res in results:
        sys.stdout.write(format_table_row(res) + "\n")
        findings.extend(res.findings)
    for finding in findings:
        sys.stdout.write(finding + "\n")
    return 1 if findings else 0


def main(argv: list[str] | None = None) -> int:
    """Run performance budget checks and return process exit status."""
    try:
        options = parse_cli_args(argv)
        budgets = load_config(options.head_dir / options.config_rel)
        if budgets is None:
            if options.json_out is not None:
                write_json_report(options.json_out, options, [])
            sys.stdout.write(f"no {options.config_rel}, nothing to check\n")
            return 0
        ctx = RunContext(options.base_dir, options.head_dir, options.pairs)
        results = [
            evaluate_budget(budget, measure_budget(budget.command, ctx), options.config_rel)
            for budget in budgets
        ]
        if options.json_out is not None:
            write_json_report(options.json_out, options, results)
    except ConfigError as exc:
        sys.stderr.write(f"perf-budget: {exc}\n")
        return 2
    return _emit_results(results)


if __name__ == "__main__":
    sys.exit(main())
