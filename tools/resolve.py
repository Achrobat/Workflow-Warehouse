"""Resolve only trusted configuration. Event files supply data, never code."""
import json
import os
import re
import subprocess
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BRANCHES = ["master", "main", "release/**"]
ROUTES = set("build images release labels gate daily rebuild linkage".split())
PUBLISH = ["MAVEN_USER", "MAVEN_PASSWORD", "CURSEFORGE_TOKEN", "MODRINTH_TOKEN"]
DEFAULT = {
    "timeout": 90, "workspace": "setupCIWorkspace", "client-only": False,
    "disable-server-auto-stop": False, "disable-spotless-pr": False,
    "disable-test-comment": False, "horizonqa": False, "horizonqa-tests": "",
    "horizonqa-allow-no-tests": False, "external-deps-inclusion": False,
    "java-distribution": "zulu", "cache-rfg": False,
}


CHOICES = {
    "Build and Test": ["build"],
    "Linkage Check": ["linkage"],
    "Label Tests": ["labels"],
    "Optimize Images": ["images"],
    "Fullpack Test": ["gate", "daily", "rebuild"],
    "Release Tags": ["release"],
    "None": [],
}


def select(values, *, external=False):
    if (not isinstance(values, list) or not values
            or any(not isinstance(v, str) or v not in CHOICES for v in values)
            or len(set(values)) != len(values)):
        raise ValueError("Expected distinct Org-Workflows choices")
    if "None" in values and len(values) != 1:
        raise ValueError("Select None by itself")
    routes = [route for choice in values for route in CHOICES[choice]]
    if external and set(routes) - {"build", "images"}:
        raise ValueError("External callers support Build and Test and Optimize Images only")
    if {"daily", "linkage"}.intersection(routes) and "build" not in routes:
        raise ValueError("Fullpack Test and Linkage Check require Build and Test")
    return {"enable": routes}


def property_choices(repo):
    try:
        raw = subprocess.check_output(
            ["gh", "api", f"repos/{repo}/properties/values"], timeout=20)
        props = json.loads(raw)
    except (subprocess.SubprocessError, OSError, ValueError) as error:
        raise ValueError("Could not read Org-Workflows. Check repository metadata access.") from error
    if not isinstance(props, list) or any(not isinstance(p, dict) for p in props):
        raise ValueError("Invalid repository properties")
    matches = [p for p in props if p.get("property_name") == "Org-Workflows"]
    if len(matches) != 1 or "value" not in matches[0]:
        raise ValueError("Missing or ambiguous Org-Workflows property")
    return matches[0]["value"]


def enrollment(repo, table, workflows="", *, preview=None):
    if not re.fullmatch(r"[a-zA-Z0-9_-]+/[a-zA-Z0-9_.-]+", repo) or repo.split("/")[1] in (".", ".."):
        raise ValueError("Expected owner/repository")
    key = next((name for name in table if name.lower() == repo.lower()), None)
    if key is not None:
        row = table[key]
        validate(row)
        if row.get("manual_review"):
            raise ValueError("Reconcile custom jobs and archival status before enabling")
        return row
    if repo.lower().startswith("gtnewhorizons/"):
        if workflows:
            raise ValueError("Use Org-Workflows for unlisted GTNH repositories")
        return select(property_choices(repo) if preview is None else preview)
    if not workflows:
        # Personal forks inherit the caller. Do nothing instead of failing every push.
        return {"enable": []}
    return select(json.loads(workflows), external=True)


def settings(raw):
    def unique(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError("Duplicate build setting")
        return dict(pairs)

    opts = json.loads(raw or "{}", object_pairs_hook=unique)
    if not isinstance(opts, dict) or opts.keys() - {"timeout", "java-distribution", "cache-rfg"}:
        raise ValueError("Unknown build setting")
    timeout = opts.get("timeout", DEFAULT["timeout"])
    if type(timeout) is not int or not 30 <= timeout <= 600:
        raise ValueError("Server timeout must be an integer from 30 to 600 seconds")
    if opts.get("java-distribution", DEFAULT["java-distribution"]) not in ("temurin", "zulu"):
        raise ValueError("Choose temurin or zulu")
    if type(opts.get("cache-rfg", False)) is not bool:
        raise ValueError("cache-rfg must be a boolean")
    return opts


def validate(row):
    if row.keys() - {"enable", "disabled", "manual_review", "build", "release"}:
        raise ValueError("Unknown setting")
    enabled = row["enable"]
    disabled = row.get("disabled", [])
    if not isinstance(enabled, list) or not isinstance(disabled, list):
        raise ValueError("Routes must be lists")
    if set(enabled + disabled) - ROUTES or len(set(enabled + disabled)) != len(enabled + disabled):
        raise ValueError("Unknown or duplicate route")
    if set(enabled) & {"daily", "rebuild", "linkage"} and "build" not in enabled:
        raise ValueError("Post-build checks need a build")
    options = {"build": {**DEFAULT, "branches": BRANCHES, "merge_group": False, "secret_names": []},
               "release": {"workspace": DEFAULT["workspace"], "tags": ["*"], "secret_names": PUBLISH}}
    for kind, fields in options.items():
        for key, value in row.get(kind, {}).items():
            if key not in fields or type(value) is not type(fields[key]):
                raise ValueError(f"Invalid {kind}.{key}")
            if key == "workspace" and value not in ("setupCIWorkspace", "setupDecompWorkspace"):
                raise ValueError("Unknown workspace task")
            if key == "secret_names" and set(value) - set(PUBLISH):
                raise ValueError("Unknown release secret")
            if key in ("branches", "tags"):
                for pattern in value:
                    if not re.fullmatch(r"!?[a-zA-Z0-9_./*-]+", pattern):
                        raise ValueError("Unsupported ref filter")


def matches(name, patterns):
    result = False
    for pattern in patterns:
        glob = re.escape(pattern.removeprefix("!")).replace(r"\*\*", ".*").replace(r"\*", "[^/]*")
        if re.fullmatch(glob, name):
            result = not pattern.startswith("!")
    return result


def changed_png(repo, event):
    def get(path):
        raw = subprocess.check_output(["gh", "api", f"repos/{repo}/{path}"])
        return json.loads(raw)

    if "pull_request" in event:
        pr = event["pull_request"]
        path = f"pulls/{pr['number']}"
        before = get(path)
        if before["changed_files"] > 3000:
            return True
        files = []
        for page in range(1, 31):
            batch = get(f"{path}/files?per_page=100&page={page}")
            files.extend(batch)
            if len(batch) < 100:
                break
        current = get(path)
        if len(files) != current["changed_files"] or any(
            pr[k]["sha"] != current[k]["sha"] or before[k]["sha"] != current[k]["sha"]
            for k in ("base","head")
        ):
            raise ValueError("PR changed during routing")
    else:
        old, new = event["before"], event["after"]
        if old == "0" * 40 or event.get("forced"):
            return True
        files = get(f"compare/{old}...{new}")["files"]
        if len(files) >= 300:
            return True
    return any(f["filename"].endswith(".png") for f in files)


def resolve(row, event, data, ref, png, scope="all", *, overrides=""):
    if scope not in ("all", "extras", "producer"):
        raise ValueError("Unknown scope")
    validate(row)
    if row.get("manual_review") is True:
        raise ValueError("Review local jobs, access or archival status before enabling")
    active = set(row["enable"])
    build, release = row.get("build", {}), row.get("release", {})
    opts = {**DEFAULT, **{k:v for k,v in build.items() if k in DEFAULT}}
    plan = {name: False for name in ROUTES}
    if event == "push" and ref.startswith("refs/tags/"):
        plan["release"] = not data.get("deleted") and matches(ref[10:], release.get("tags", ["*"]))
    elif event == "merge_group":
        plan["build"] = build.get("merge_group", False) and data["action"] == "checks_requested"
    elif event == "workflow_run":
        run = data["workflow_run"]
        caller = run["path"].removeprefix(".github/workflows/")
        if (run["event"] == "pull_request" and caller in ("build-and-test.yml", "ci.yml")
                and run["name"] == "Build and test" and data["action"] == "completed"):
            split = caller == "build-and-test.yml"
            plan["daily"] = split
            plan["rebuild"] = split and run["conclusion"] == "failure" and run["run_attempt"] == 1
            plan["linkage"] = run["conclusion"] == "success"
    elif event in ("pull_request","push") and not data.get("deleted"):
        pr = event == "pull_request"
        branch = data["pull_request"]["base"]["ref"] if pr else ref.removeprefix("refs/heads/")
        regular = not pr or data["action"] in ("opened", "synchronize", "reopened")
        plan["build"] = regular and matches(branch, build.get("branches", BRANCHES))
        plan["gate"] = regular and pr and matches(branch, BRANCHES)
        if scope != "producer" and "images" in active and regular and matches(branch, BRANCHES):
            plan["images"] = png()
    if scope == "producer":
        active &= {"build"}
    elif scope == "extras":
        active -= {"build"}
    if plan["build"] and "build" in active:
        opts.update(settings(overrides))
    return {**{k: v and k in active for k,v in plan.items()}, "options": opts,
            "workspace": release.get("workspace",DEFAULT["workspace"]),
            "secrets":release.get("secret_names",PUBLISH)}


def build_access(env, data, options):
    """Only grant writes to verified repository writers on ordinary builds."""
    event, repo = env["GITHUB_EVENT_NAME"], env["GITHUB_REPOSITORY"]
    sender = data.get("sender") or {}
    actor = env.get("GITHUB_ACTOR")
    if sender.get("type") != "User" or sender.get("login") != actor:
        return "read"
    users = {actor, env.get("GITHUB_TRIGGERING_ACTOR")}
    if event == "pull_request":
        pr = data["pull_request"]
        author = pr.get("user") or {}
        if (pr["head"].get("repo") or {}).get("full_name") != repo or author.get("type") != "User":
            return "read"
        if pr["head"].get("ref", "").lower().startswith("dependabot/"):
            return "read"
        users.add(author.get("login"))
    elif event != "push" or not env["GITHUB_REF"].startswith("refs/heads/"):
        return "read"

    for login in users:
        if not login or not re.fullmatch(r"[a-zA-Z0-9_-]+", login) or login.lower() == "dependabot":
            return "read"
        try:
            role = subprocess.check_output(
                ["gh", "api", f"repos/{repo}/collaborators/{login}/permission", "--jq", ".permission"],
                text=True, timeout=15).strip()
        except (subprocess.SubprocessError, OSError):
            print("::warning::Cannot confirm write access. Using a read-only build.")
            return "read"
        if role not in {"admin", "maintain", "write"}:
            return "read"
    if event == "push":
        return "status"
    if not options["disable-spotless-pr"]:
        return "spotless"
    return "status" if options["disable-test-comment"] else "report"


def check_scope(env, row):
    scope = env.get("SCOPE", "all")
    event = env["GITHUB_EVENT_NAME"]
    if event not in {"pull_request", "merge_group", "push"} or env["GITHUB_REF"].startswith("refs/tags/"):
        return
    if not row["enable"]:
        return
    if scope == "all":
        if {"daily", "rebuild"}.intersection(row["enable"]):
            raise ValueError("Install build-and-test.yml, checks.yml and post-build.yml")
        return
    expected = {"producer": "build-and-test.yml", "extras": "checks.yml"}.get(scope)
    path = env.get("GITHUB_WORKFLOW_REF", "").partition("@")[0]
    if not expected or path != f"{env['GITHUB_REPOSITORY']}/.github/workflows/{expected}":
        raise ValueError("Invalid split workflow caller")


def needs_images(repo, event):
    try:
        return changed_png(repo, event)
    except (subprocess.SubprocessError, OSError, ValueError, KeyError):
        # The build waits for this plan, so an image lookup must not fail it. The image job finds its own files.
        print("::warning::Could not list the changed files. Checking images anyway.")
        return True


def main():
    env = os.environ
    repo = env["GITHUB_REPOSITORY"]
    table = tomllib.loads((ROOT / "routes.toml").read_text("utf8"))
    row = enrollment(repo, table, env.get("LOCAL_WORKFLOWS", ""))
    if env.get("CHECK_LABELS") == "true":
        if "labels" not in row["enable"]:
            raise ValueError("Label Tests are not enabled for this repository")
        return
    check_scope(env, row)
    data = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text("utf8"))
    plan = resolve(row, env["GITHUB_EVENT_NAME"], data, env["GITHUB_REF"],
                   lambda: needs_images(repo, data), env.get("SCOPE", "all"),
                   overrides=env.get("BUILD_SETTINGS", ""))
    if plan["build"]:
        plan["access"] = (build_access(env, data, plan["options"])
                          if repo.lower().startswith("gtnewhorizons/") else "read")
    if env["GITHUB_EVENT_NAME"] == "workflow_run" and any(plan[k] for k in ("linkage","rebuild","daily")):
        run = data["workflow_run"]
        current = json.loads(subprocess.check_output(["gh","api", f"repos/{repo}/actions/runs/{int(run['id'])}"]))
        if any(current[k] != run[k] for k in ("workflow_id","path","event","head_sha","run_attempt","conclusion")):
            raise ValueError("Stale build attempt")
    print("Selected:", sorted(k for k in ROUTES if plan[k]))
    with open(env["GITHUB_OUTPUT"],"a") as output:
        print("plan="+json.dumps(plan,separators=(",",":")),file=output)


if __name__ == "__main__":
    main()
