"""Read-only planning from dbt Core manifest v12 artifacts."""
import argparse
import collections
import heapq
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import sys
from pathlib import Path

import yaml

SCHEMA = "https://schemas.getdbt.com/dbt/manifest/v12.json"
KINDS = {"model", "seed", "snapshot", "source"}
NOTE = ("A manifest describes definitions, not warehouse rows. Verify history, "
        "available source data, and the affected time window before planning execution.")


def read_manifest(path):
    return validate(json.loads(Path(path).read_text(encoding="utf-8")))


def validate(data):
    if not isinstance(data, dict) or not isinstance(data.get("metadata"), dict):
        raise ValueError("expected a dbt manifest object with metadata")
    meta = data["metadata"]
    if meta.get("dbt_schema_version") != SCHEMA:
        raise ValueError("expected dbt manifest schema v12")
    if not all(isinstance(meta.get(k), str) and meta[k]
               for k in ("project_name", "adapter_type")):
        raise ValueError("manifest must identify its project and adapter")
    for key in ("nodes", "sources", "macros"):
        if not isinstance(data.get(key), dict):
            raise ValueError(f"missing or invalid {key} map")
        for uid, node in data[key].items():
            if not isinstance(node, dict) or node.get("unique_id") != uid:
                raise ValueError(f"invalid resource in {key}: {uid}")
            if not isinstance(node.get("resource_type"), str):
                raise ValueError(f"missing resource type: {uid}")
            if node["resource_type"] != "source":
                deps = node.get("depends_on")
                if not isinstance(deps, dict) or any(
                    not isinstance(deps.get(k, []), list)
                    or any(not isinstance(v, str) for v in deps.get(k, []))
                    for k in ("nodes", "macros")
                ):
                    raise ValueError(f"invalid dependencies: {uid}")
            if node["resource_type"] in KINDS:
                config, columns = node.get("config"), node.get("columns")
                if not isinstance(config, dict) or not isinstance(columns, dict) or any(
                    not isinstance(c, dict) for c in columns.values()
                ):
                    raise ValueError(f"invalid config or columns: {uid}")
    return data


def deps(node, key):
    return node.get("depends_on", {}).get(key, [])


def resources(data):
    return {uid: n for section in ("nodes", "sources")
            for uid, n in data[section].items() if n["resource_type"] in KINDS}


def signature(node):
    fields = {
        "definition": (node.get("raw_code"), node.get("checksum")),
        "materialization": node["config"].get("materialized"),
        "incremental_config": tuple(node["config"].get(key) for key in (
            "unique_key", "incremental_strategy", "on_schema_change",
            "incremental_predicates", "predicates", "full_refresh", "contract",
            "partition_by", "cluster_by", "event_time", "begin", "batch_size", "lookback")),
        "relation": tuple(node.get(key) for key in (
            "database", "schema", "alias", "identifier", "relation_name")),
        "upstream": sorted(set(deps(node, "nodes"))),
        "macro_dependencies": sorted(set(deps(node, "macros"))),
        "declared_columns": {name: col.get("data_type") for name, col in node["columns"].items()},
    }
    if node["resource_type"] == "seed":
        fields["seed_config"] = {
            key: node["config"].get(key) for key in ("column_types", "delimiter", "quote_columns")
        }
    return fields


def macro_impact(before, after):
    old, new = before["macros"], after["macros"]
    queue = collections.deque(
        uid for uid in old.keys() | new.keys()
        if uid not in old or uid not in new
        or old[uid].get("macro_sql") != new[uid].get("macro_sql")
        or set(deps(old[uid], "macros")) != set(deps(new[uid], "macros"))
    )
    affected = set(queue)
    callers = collections.defaultdict(set)
    for macros in (old, new):
        for uid, macro in macros.items():
            for dep in deps(macro, "macros"):
                callers[dep].add(uid)
    while queue:
        for caller in callers[queue.popleft()] - affected:
            affected.add(caller)
            queue.append(caller)
    return affected


def topological(current):
    children = collections.defaultdict(set)
    incoming = {}
    for uid, node in current.items():
        upstream = set(deps(node, "nodes")) & current.keys()
        incoming[uid] = len(upstream)
        for parent in upstream:
            children[parent].add(uid)
    ready = [uid for uid in incoming if incoming[uid] == 0]
    heapq.heapify(ready)
    ordered = []
    while ready:
        uid = heapq.heappop(ready)
        ordered.append(uid)
        for child in children[uid]:
            incoming[child] -= 1
            if incoming[child] == 0:
                heapq.heappush(ready, child)
    if len(ordered) != len(current):
        raise ValueError("current manifest contains a dependency cycle")
    return ordered, children


def plan(before, after):
    for field in ("project_name", "adapter_type"):
        if before["metadata"][field] != after["metadata"][field]:
            raise ValueError(f"cannot compare manifests with different {field}")
    old, new = resources(before), resources(after)
    ordered, children = topological(new)
    changed_macros = macro_impact(before, after)
    changes = {}
    impacted = collections.defaultdict(set)
    for uid in sorted(old.keys() | new.keys()):
        left, right = old.get(uid), new.get(uid)
        delta = {}
        if left is None:
            reasons = ["added"]
        elif right is None:
            reasons = ["removed"]
        else:
            a, b = signature(left), signature(right)
            reasons = [field for field in a if a[field] != b[field]]
            x, y = a["declared_columns"], b["declared_columns"]
            if x != y:
                delta = {
                    "added": sorted(y.keys() - x.keys()),
                    "removed": sorted(x.keys() - y.keys()),
                    "type_changed": sorted(k for k in x.keys() & y.keys() if x[k] != y[k]),
                }
            # Attach shared macro changes even when the model SQL itself did not change.
            affected = sorted((set(deps(left, "macros")) | set(deps(right, "macros"))) & changed_macros)
            if affected:
                reasons.append("referenced_macro")
                delta["affected_macros"] = affected
        if reasons:
            changes[uid] = {"reasons": reasons, **delta}
            impacted[uid].add(uid)

    # Preserve a removed node's historical consumers as impact seeds. Use the
    # new DAG for the rest so stale edges never determine the recommendation order.
    removed = old.keys() - new.keys()
    for uid, node in old.items():
        if uid in new:
            impacted_parents = set(deps(node, "nodes")) & removed
            if impacted_parents:
                impacted[uid].update(impacted_parents)
    rows = []
    for uid in ordered:
        origins = impacted.get(uid)
        if not origins:
            continue
        for child in children[uid]:
            impacted[child].update(origins)
        node = new[uid]
        kind = node["resource_type"]
        materialization = node["config"].get("materialized")
        record = {
            "id": uid, "kind": kind, "materialized": materialization,
            "changed_upstream": sorted(origins - {uid}),
        }
        if uid in changes:
            record["change"] = changes[uid]
        if kind == "model" and materialization == "incremental":
            record.update(
                action=("validate_initial_build" if uid not in old else "review_historical_backfill"),
                on_schema_change=node["config"].get("on_schema_change"),
                history_status="unknown",
            )
        elif kind == "model":
            record["action"] = ("review_dependents" if materialization in {"ephemeral", "view"}
                                else "review_rebuild")
        elif kind == "snapshot":
            record["action"] = "review_snapshot_history"
        else:
            record["action"] = "review_input"
        rows.append(record)
    return {"format_version": 1, "project": after["metadata"]["project_name"],
            "adapter": after["metadata"]["adapter_type"], "removed": sorted(removed),
            "steps": rows, "note": NOTE}


def render(result):
    lines = [f"Backfill review: {result['project']} ({result['adapter']})"]
    for uid in result["removed"]:
        lines.append(f"- {uid}: removed; check dependents and relation retirement")
    for step in result["steps"]:
        details = step.get("change", {})
        reasons = details.get("reasons", [])
        msg = f"- {step['id']}: {step['action']}"
        if reasons:
            msg += f" [{', '.join(reasons)}]"
        if details.get("added"):
            msg += f"; added declared columns: {', '.join(details['added'])}"
        if step.get("history_status"):
            msg += "; historical state unknown"
        if step["changed_upstream"]:
            msg += f"; upstream: {', '.join(step['changed_upstream'])}"
        lines.append(msg)
    if result.get("project_vars_changed"):
        lines.append(
            "Project vars changed; review models that resolve them and their downstream "
            "dependencies. The manifest comparison cannot attribute this impact."
        )
    if not result["steps"] and not result["removed"] and not result.get("project_vars_changed"):
        lines.append("No supported definition changes detected; historical data was not checked.")
    lines.append(result["note"])
    return "\n".join(lines)


PROFILE = """cip:
  target: review
  outputs:
    review:
      type: duckdb
      path: ':memory:'
      schema: gold
      threads: 1
"""


class ReviewUnavailable(ValueError):
    """A missing or unusable baseline must never look like an empty plan."""


def load_pair(before, after):
    if before.samefile(after):
        raise ReviewUnavailable("baseline and candidate refer to the same manifest file")
    data = (before.read_bytes(), after.read_bytes())
    base, head = (validate(json.loads(value)) for value in data)
    return plan(base, head), [hashlib.sha256(value).hexdigest() for value in data]


def git(repo, *args, stage):
    completed = subprocess.run(["git", "-C", str(repo), *args], check=False,
                               capture_output=True, text=True, timeout=60)
    if completed.returncode:
        raise ReviewUnavailable(f"{stage} failed; verify full Git history and PR refs")
    return completed.stdout.strip()


def project_vars_signature(path):
    """Compare declarations without including variable names or values in reports."""
    try:
        project = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(project, dict) or not isinstance(project.get("vars", {}), dict):
            raise ValueError("expected a project vars mapping")
        # Sort keys for order-insensitive comparison; preserve scalar types.
        return yaml.safe_dump(project.get("vars", {}), sort_keys=True)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise ReviewUnavailable("could not compare dbt project vars") from exc


def parse_pair(repo, base, head):
    if not all(re.fullmatch(r"[0-9a-f]{40}", ref) for ref in (base, head)):
        raise ReviewUnavailable("expected complete PR base and head commit SHAs")
    dbt = shutil.which("dbt")
    if not dbt:
        raise ReviewUnavailable("dbt executable not found")
    baseline = git(repo, "merge-base", base, head, stage="resolve PR merge base")
    labels = ("baseline", "candidate")
    with tempfile.TemporaryDirectory(prefix="cip-dbt-review-") as scratch:
        root = Path(scratch)
        profiles = root / "profiles"
        profiles.mkdir()
        (profiles / "profiles.yml").write_text(PROFILE, encoding="utf-8")
        env = dict(os.environ, DBT_SEND_ANONYMOUS_USAGE_STATS="false",
                   DBT_PARTIAL_PARSE="false")
        worktrees, artifacts, var_signatures = [], [], []
        try:
            for label, sha in zip(labels, (baseline, head)):
                checkout = root / label
                git(repo, "worktree", "add", "--detach", str(checkout), sha,
                    stage=f"check out {label}")
                worktrees.append(checkout)
                output = root / f"target-{label}"
                command = [dbt, "--no-use-colors", "--log-path", str(root / f"log-{label}"),
                           "parse", "--project-dir", str(checkout / "dbt"),
                           "--profiles-dir", str(profiles), "--target", "review",
                           "--target-path", str(output)]
                parsed = subprocess.run(command, check=False, cwd=checkout, env=env,
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120)
                if parsed.returncode:
                    # Do not echo dbt stdout into a public workflow or summary.
                    raise ReviewUnavailable(f"dbt parse failed for {label}; reproduce locally")
                artifacts.append(output / "manifest.json")
                var_signatures.append(project_vars_signature(checkout / "dbt" / "dbt_project.yml"))
            result, digests = load_pair(*artifacts)
        finally:
            for checkout in reversed(worktrees):
                subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force",
                                str(checkout)], check=False, capture_output=True, timeout=30)
    result["project_vars_changed"] = var_signatures[0] != var_signatures[1]
    result["comparison"] = {
        "mode": "pr_merge_base",
        "base_ref_sha": base,
        "baseline_sha": baseline,
        "candidate_sha": head,
        "baseline_manifest_sha256": digests[0],
        "candidate_manifest_sha256": digests[1],
    }
    return result


def write_summary(result, target):
    # Indented code blocks keep model names from becoming GitHub markup.
    safe = ''.join(c if c in ('\n', '\t') or ' ' <= c <= '~' else '?' for c in render(result))
    info = result["comparison"]
    lines = [
        "## dbt historical-impact review",
        "",
        "PR merge-base comparison; not a comparison with the last deployment.",
        "",
        f"- Baseline merge base: `{info['baseline_sha']}`",
        f"- Candidate PR head: `{info['candidate_sha']}`",
        f"- Baseline manifest SHA-256: `{info['baseline_manifest_sha256']}`",
        f"- Candidate manifest SHA-256: `{info['candidate_manifest_sha256']}`",
        "",
        *[f"    {line}" for line in safe.splitlines()[:150]],
        "",
    ]
    if len(safe.splitlines()) > 150:
        lines.extend(["Output truncated; consult the JSON report.", ""])
    append_summary(target, "\n".join(lines))


def append_summary(target, text):
    if target:
        with Path(target).open("a", encoding="utf-8") as stream:
            stream.write(text + "\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Read-only dbt PR historical-impact review")
    parser.add_argument("--repo", default=".")
    parser.add_argument("--base", required=True, help="GitHub PR base SHA, before merge-base resolution")
    parser.add_argument("--head", required=True, help="GitHub PR head SHA")
    parser.add_argument("--summary", default=os.environ.get("GITHUB_STEP_SUMMARY"))
    args = parser.parse_args(argv)
    try:
        result = parse_pair(Path(args.repo).resolve(), args.base, args.head)
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        if isinstance(exc, ReviewUnavailable):
            reason = str(exc)
        elif isinstance(exc, subprocess.TimeoutExpired):
            reason = "Git or dbt did not finish before timeout"
        else:
            reason = "a manifest is missing, incomplete, or incompatible"
        append_summary(args.summary, f"## dbt historical-impact review\n\n**Unavailable**: {reason}.")
        print(json.dumps({"status": "unavailable", "reason": reason}))
        return 2
    write_summary(result, args.summary)
    print(json.dumps({"status": "reviewed", **result}, indent=2, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
