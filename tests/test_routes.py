import json
import tomllib
import unittest
from unittest.mock import patch

from render import render
from tools.resolve import ROOT, ROUTES, changed_png, matches, needs_images, resolve, validate

ROWS = tomllib.loads((ROOT / "routes.toml").read_text("utf8"))
PR = {"action":"opened", "pull_request":{"base":{"ref":"master"}}}


def plan(name, event="pull_request", payload=PR, ref="refs/pull/1/merge", png=False, scope="all"):
    return resolve(ROWS["GTNewHorizons/"+name],event,payload,ref,lambda:png,scope)


class Routing(unittest.TestCase):
    def test_every_destination(self):
        for name, row in ROWS.items():
            validate(row)
            if row.get("manual_review"):
                with self.assertRaises(ValueError):
                    render(name)
                continue
            files = render(name, "test/portable@v1")
            self.assertEqual("label-test.yml" in files, "labels" in row["enable"])
            self.assertEqual("label-test-review-refresh.yml" in files, "labels" in row["enable"])
            self.assertEqual("linkage-check.yml" in files, "linkage" in row["enable"])
            if "post-build.yml" in files:
                self.assertIn("    branches: ", files["build-and-test.yml"])
                self.assertNotIn("scope: producer", files["checks.yml"])
            for text in files.values():
                self.assertNotIn("GTNewHorizons/Workflow-Warehouse", text)
                self.assertNotIn("secrets: inherit", text)
            self.assertEqual(sum(text.startswith("name: Build and test\n") for text in files.values()), int("build" in row["enable"]))

    def test_linkage_everywhere(self):
        # GTNH runs the Linkage Check with every build.
        for name, row in ROWS.items():
            self.assertEqual("linkage" in row["enable"], "build" in row["enable"], name)

    def test_invalid_config(self):
        with self.assertRaises(ValueError):
            render("unknown/project")
        for row in [{"enable":["missing"]},{"enable":["daily"]},{"enable":["build"],"disabled":["build"]},
                    {"enable":["release"],"release":{"workspace":"unapproved"}},
                    {"enable":["build"],"build":{"client-only":"yes"}}]:
            with self.assertRaises(ValueError):
                validate(row)

    def test_images_and_build(self):
        self.assertTrue(plan("GT5-Unofficial",png=True)["images"])
        self.assertFalse(plan("GT5-Unofficial")["images"])
        self.assertTrue(plan("GT5-Unofficial")["build"])
        self.assertFalse(plan("oauth",png=True)["images"])
        self.assertFalse(plan("GT5-Unofficial",payload={**PR,"action":"labeled"})["build"])
        self.assertTrue(plan("GT5-Unofficial","merge_group",{"action":"checks_requested"})["build"])
        self.assertFalse(plan("Hodgepodge","merge_group",{"action":"checks_requested"})["build"])

    def test_ref_filters(self):
        for ref, expected in [("refs/heads/release/foo/bar",True),("refs/heads/other",False)]:
            self.assertEqual(plan("GT5-Unofficial","push",{},ref)["build"],expected)
        for ref, expected in [("refs/tags/v1",True),("refs/tags/v1/test",False)]:
            p = plan("GT5-Unofficial","push",{},ref)
            self.assertEqual(p["release"], expected)
            self.assertFalse(p["build"])
        self.assertFalse(matches("tracy-v1", ROWS["GTNewHorizons/Angelica"]["release"]["tags"]))
        self.assertFalse(plan("GT5-Unofficial","push",{"deleted":True},"refs/tags/v1")["release"])

    def test_post_build_isolation(self):
        repo = "Applied-Energistics-2-NH"
        self.assertTrue(plan(repo,scope="producer")["build"])
        self.assertFalse(plan(repo,png=True,scope="producer")["images"])
        self.assertFalse(plan(repo,scope="extras")["build"])
        self.assertTrue(plan(repo,png=True,scope="extras")["images"])
        run = dict(event="pull_request",name="Build and test",path=".github/workflows/build-and-test.yml",
                   run_attempt=1,conclusion="failure")
        def post(**kw):
            return plan(repo,"workflow_run",{"action":"completed","workflow_run":dict(run,**kw)})
        self.assertTrue(post()["rebuild"])
        self.assertTrue(post(conclusion="success")["daily"])
        self.assertTrue(post(conclusion="success")["linkage"])
        self.assertFalse(post()["linkage"])
        self.assertFalse(post(run_attempt=2)["rebuild"])
        single = dict(path=".github/workflows/ci.yml")
        self.assertTrue(post(conclusion="success",**single)["linkage"])
        self.assertFalse(post(conclusion="success",**single)["daily"] or post(**single)["rebuild"])
        for kw in (dict(event="workflow_run"),dict(path=".github/workflows/checks.yml"),dict(event="push")):
            self.assertFalse(any(post(**kw)[k] for k in ROUTES))

    @patch("tools.resolve.subprocess.check_output")
    def test_file_list(self, get):
        pr=dict(number=10,changed_files=1,head={"sha":"a"},base={"sha":"b"})
        for path, expected in [("icon.png",True),("icon.PNG",False),("README",False)]:
            get.side_effect=map(json.dumps,[pr,[{"filename":path}],pr])
            self.assertEqual(changed_png("owner/repo",{"pull_request":pr}),expected)
        get.side_effect=map(json.dumps,[pr,[{"filename":"README"}],dict(pr,head={"sha":"c"})])
        with self.assertRaises(ValueError):
            changed_png("owner/repo",{"pull_request":pr})
        get.side_effect=OSError
        self.assertTrue(needs_images("owner/repo",{"pull_request":pr}))

    def test_required_check_names(self):
        # GTNH rulesets match "<caller job> / <reusable job>" exactly. Renaming either one blocks every merge.
        flows = ROOT/".github/workflows"
        def job(text, name):
            return ("\n"+text).split("\n  "+name+":\n")[1]
        for name in ("GT5-Unofficial","Hodgepodge","Applied-Energistics-2-NH","AFSU"):
            files = render("GTNewHorizons/"+name)
            build = job(files.get("build-and-test.yml") or files["ci.yml"], "build-and-test")
            self.assertIn("/router.yml@main", build.split("\n  tag:")[0])
            self.assertNotIn("    name:", build.split("\n  tag:")[0])
            self.assertIn("/label-test.yml@main", job(files["label-test.yml"], "label-test"))
            self.assertEqual("  check-required-prs:\n" in "".join(files.values()), name in ("Hodgepodge","Applied-Energistics-2-NH"))
        self.assertIn("|| 'build-and-test' }}", job((flows/"router.yml").read_text(), "result"))
        gate = (flows/"gate-by-required.yml").read_text().split("    check-required-prs:\n")[1]
        self.assertIn("|| 'check-required-prs' }}", gate)
        self.assertIn("if: always()", gate)
        self.assertIn("\n  label-test:\n", (flows/"label-test.yml").read_text())
        # A caller skipped in the merge queue would report "label-test" and leave the rule waiting.
        self.assertNotIn("merge_group'", (ROOT/"templates/label-test.yml").read_text())
        self.assertIn("STATUS_CONTEXT: \"Test in latest daily\"", (flows/"latest-daily-integration-test.yml").read_text())

    def test_caller_branches(self):
        def branches(text):
            return [set(line.split(": ")[1].strip("[]").replace('"', "").split(", "))
                    for line in text.splitlines() if line.startswith("    branches: ")]
        default = {"master", "main", "release/**"}
        for name, row in ROWS.items():
            if row.get("manual_review"):
                continue
            files = render(name)
            build = set(row.get("build", {}).get("branches", default))
            if "ci.yml" in files:
                expected = build | default if "images" in row["enable"] else build
                self.assertEqual(branches(files["ci.yml"]), [expected] * 2, name)
            else:
                self.assertEqual(branches(files["build-and-test.yml"]), [build] * 2, name)
                self.assertEqual(branches(files["checks.yml"]), [default] * 2, name)

    def test_scoped_privileges(self):
        ci = (ROOT/"templates/ci.yml").read_text()
        self.assertNotIn("secrets:", ci.split("\n  tag:")[0])
        self.assertIn("github.ref_type == 'tag'", ci)
        leaf = (ROOT/".github/workflows/release-tags.yml").read_text()
        self.assertIn("github.repository_owner == 'GTNewHorizons'",leaf)
        dispatch = leaf.split("\n  dispatch-index:\n")[1]
        for guard in ("needs: build", "vars.BYTESEARCH_INDEX_ENABLED == 'true'",
                      "needs.build.outputs.stable-release == 'true'", "permissions: {}"):
            self.assertIn(guard, dispatch)
        router = (ROOT/".github/workflows/release-router.yml").read_text()
        # routes.toml or Org-Workflows decides who releases.
        self.assertIn("fromJSON(needs.plan.outputs.plan).release", router)
        mapping = "BYTESEARCH_APP_KEY: ${{ secrets.BYTESEARCH_APP_KEY }}"
        self.assertIn(mapping, router)
        for name, row in ROWS.items():
            if "release" in row["enable"] and not row.get("manual_review"):
                self.assertEqual(sum(text.count(mapping) for text in render(name).values()), 1, name)
        self.assertIn("LABEL_TEST_WORKFLOW_PATH: label-test.yml",(ROOT/".github/workflows/label-test.yml").read_text())
        linkage = (ROOT/".github/workflows/linkage-check.yml").read_text()
        self.assertIn("github.event.workflow_run.id", linkage)
        self.assertIn("vars.BYTESEARCH_LINKAGE_ENABLED != 'false'", linkage)
        for text in (linkage, render("GTNewHorizons/Example", choices=["Build and Test","Linkage Check"])["linkage-check.yml"]):
            self.assertNotIn("actions/checkout", text)
            self.assertNotIn("secrets", text)
        self.assertIn("unset GH_TOKEN\n          java -jar bytesearch.jar", linkage)
