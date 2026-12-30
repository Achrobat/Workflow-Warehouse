"""Write a deployment preview locally. Never edit the consumer repository."""
import argparse
import json
from pathlib import Path
import re
import tomllib
from tools.resolve import ROOT, BRANCHES, enrollment


def render(repo, hub="GTNewHorizons/Workflow-Warehouse@main", *, choices=None):
    if ".." in hub or not re.fullmatch(r"[\w-]+/[\w.-]+@[\w-][\w./-]*", hub):
        raise ValueError("Use owner/repository@ref")
    target, ref = hub.split("@")
    table = tomllib.loads((ROOT / "routes.toml").read_text("utf8"))
    external = not repo.lower().startswith("gtnewhorizons/")
    local = json.dumps(choices) if external and choices is not None else ""
    if choices is None and repo.lower() not in {name.lower() for name in table}:
        raise ValueError("Pass --workflows with the intended selections for an unlisted repository")
    row = enrollment(repo, table, local, preview=choices)
    active = set(row["enable"])

    def template(name):
        source = (ROOT / "templates" / name).read_text("utf8")
        return source.replace("GTNewHorizons/Workflow-Warehouse/", target + "/").replace("@main", "@" + ref)

    files = {}
    ci = template("ci.yml")
    ci = "".join(line for line in ci.splitlines(True) if not line.startswith("    #"))
    if external:
        ci = ci.replace("/router.yml@" + ref, "/router.yml@" + ref + f"\n    with:\n      workflows: '{local}'")
    if not active & {"daily","rebuild","linkage"} and "build" not in active:
        ci = ci.replace("name: Build and test", "name: Other checks")
    if "release" not in active:
        ci = ci.split("\n  tag:")[0] + "\n"
    else:
        allowed = row.get("release", {}).get("secret_names")
        if allowed is not None:
            ci = "".join(line for line in ci.splitlines(True)
                         if "secrets." not in line or line.strip().split(":")[0] in [*allowed, "BYTESEARCH_APP_KEY"])
    if active & {"daily", "rebuild", "linkage"}:
        # A failed side check must not change the build conclusion used by listeners.
        producer = ci.split("\n  tag:")[0] + "\n    with:\n      scope: producer\n"
        patterns = json.dumps(row.get("build", {}).get("branches", BRANCHES))
        for event in ("push", "pull_request"):
            producer = producer.replace(f"  {event}:\n", f"  {event}:\n    branches: {patterns}\n")
        if not row.get("build", {}).get("merge_group"):
            producer = producer.replace("  merge_group:\n    types: [checks_requested]\n", "")
        files["build-and-test.yml"] = producer
        files["checks.yml"] = ci.replace("name: Build and test","name: Other checks").replace(
            "/router.yml@" + ref, "/router.yml@" + ref + "\n    with:\n      scope: extras")
        if active & {"daily","rebuild"}:
            files["post-build.yml"] = template("post-build.yml")
        if "linkage" in active:
            files["linkage-check.yml"] = template("linkage-check.yml")
    else:
        files["ci.yml"] = ci
    if "labels" in active:
        for name in ("label-test.yml","label-test-review-refresh.yml"):
            files[name] = template(name)
    return files


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository")
    parser.add_argument("--hub", default="GTNewHorizons/Workflow-Warehouse@main")
    parser.add_argument("--workflows", nargs="+", help="Preview choices for an unlisted repo, one quoted name per choice")
    args = parser.parse_args()
    files = render(args.repository, args.hub, choices=args.workflows)
    folder = ROOT / "out" / args.repository
    folder.mkdir(parents=True, exist_ok=False)
    for filename, text in files.items():
        (folder / filename).write_text(text, encoding="utf8", newline="\n")
        print(folder / filename)
