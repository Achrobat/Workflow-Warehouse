"""Resolve only trusted configuration. Event files supply data, never code."""
import json
import os
import re
import subprocess
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BRANCHES = ["master", "main", "release/**"]
ROUTES = set("build images release labels gate upstream daily rebuild reviews linkage".split())
PUBLISH = ["MAVEN_USER", "MAVEN_PASSWORD", "CURSEFORGE_TOKEN", "MODRINTH_TOKEN"]
DEFAULT = {
    "timeout": 90, "workspace": "setupCIWorkspace", "client-only": False,
    "disable-server-auto-stop": False, "disable-spotless-pr": False,
    "disable-test-comment": False, "horizonqa": False, "horizonqa-tests": "",
    "horizonqa-allow-no-tests": False, "external-deps-inclusion": False,
    "java-distribution": "zulu", "cache-rfg": False,
}


def validate(row):
    if row.keys() - {"enable", "disabled", "manual_review", "build", "release", "upstream"}:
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
               "release": {"workspace": DEFAULT["workspace"], "tags": ["*"], "secret_names": PUBLISH},
               "upstream": {"upstream": "", "auto_close": False}}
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
    if "upstream" in enabled and not row.get("upstream", {}).get("upstream","").startswith("https://github.com/"):
        raise ValueError("Missing upstream repository")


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


def resolve(row, event, data, ref, png, scope="all"):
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
        if (run["event"] == "pull_request" and run["path"] == ".github/workflows/build-and-test.yml"
                and run["name"] == "Build and test" and data["action"] == "completed"):
            plan["daily"] = True
            plan["rebuild"] = run["conclusion"] == "failure" and run["run_attempt"] == 1
            plan["linkage"] = run["conclusion"] == "success"
    elif event in ("pull_request","push") and not data.get("deleted"):
        pr = event == "pull_request"
        branch = data["pull_request"]["base"]["ref"] if pr else ref.removeprefix("refs/heads/")
        regular = not pr or data["action"] in ("opened", "synchronize", "reopened")
        plan["build"] = regular and matches(branch, build.get("branches", BRANCHES))
        plan["gate"] = regular and pr and matches(branch, BRANCHES)
        plan["reviews"] = pr
        plan["upstream"] = pr and data["action"] == "opened"
        if scope != "producer" and "images" in active and regular and matches(branch, BRANCHES):
            plan["images"] = png()
    if scope == "producer":
        active &= {"build"}
    elif scope == "extras":
        active -= {"build"}
    return {**{k: v and k in active for k,v in plan.items()}, "options": opts,
            "workspace": release.get("workspace",DEFAULT["workspace"]),
            "secrets":release.get("secret_names",PUBLISH), "comment":row.get("upstream",{})}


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


def main():
    env = os.environ
    repo = env["GITHUB_REPOSITORY"]
    table = tomllib.loads((ROOT / "routes.toml").read_text("utf8"))
    data = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text("utf8"))
    plan = resolve(table[repo], env["GITHUB_EVENT_NAME"], data, env["GITHUB_REF"],
                   lambda: changed_png(repo, data), env.get("SCOPE", "all"))
    if plan["build"]:
        plan["access"] = build_access(env, data, plan["options"])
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
