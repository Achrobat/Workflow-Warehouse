import json
import os
from pathlib import Path
import tempfile
import subprocess
import tomllib
import unittest
from unittest.mock import patch

from render import render
from tools.resolve import ROOT, ROUTES, enrollment, main, property_choices, resolve, settings, select

TABLE = tomllib.loads((ROOT / "routes.toml").read_text())
GT = "GTNewHorizons/"
AE = GT + "Applied-Energistics-2-NH"
GT5 = GT + "GT5-Unofficial"
NEW = GT + "Example-New-Repo"


class Enrollment(unittest.TestCase):
    @patch("tools.resolve.property_choices", side_effect=AssertionError("unexpected lookup"))
    def test_listed_wins(self, lookup):
        self.assertEqual(len(TABLE), 281)
        for name, row in TABLE.items():
            if row.get("manual_review"):
                with self.assertRaises(ValueError):
                    enrollment(name, TABLE)
            else:
                self.assertEqual(enrollment(name, TABLE), row)
        self.assertEqual(enrollment(AE, TABLE, '["None"]'), TABLE[AE])
        self.assertEqual(enrollment(GT5.lower(), TABLE), TABLE[GT5])
        self.assertNotIn("images", enrollment(GT+"oauth", TABLE, '["Optimize Images"]')["enable"])
        self.assertEqual(TABLE[GT+"Mobs-Info"], {"enable":["build","images"], "build":{"timeout":150}})
        lookup.assert_not_called()

    @patch("tools.resolve.subprocess.check_output")
    def test_lookup(self, gh):
        gh.return_value = json.dumps([{"property_name":"Org-Workflows", "value":["None"]}])
        self.assertEqual(enrollment(NEW, TABLE)["enable"], [])
        self.assertIn("repos/"+NEW+"/properties/values", gh.call_args.args[0])
        for response in ([], {}, [{"property_name":"Other"}], [{"property_name":"Org-Workflows"}]*2):
            gh.return_value = json.dumps(response)
            with self.assertRaises(ValueError):
                property_choices(NEW)
        gh.side_effect = subprocess.CalledProcessError(403, "gh")
        with self.assertRaises(ValueError):
            enrollment(NEW, TABLE)

    def test_choices(self):
        self.assertEqual(select(["None"]), {"enable":[]})
        self.assertEqual(select(["Release Tags"])["enable"], ["release"])
        self.assertEqual(select(["Label Tests"])["enable"], ["labels"])
        self.assertEqual(select(["Optimize Images"])["enable"], ["images"])
        self.assertEqual(set(select(["Build and Test","Linkage Check"])["enable"]), {"build","linkage"})
        row = select(["Fullpack Test","Build and Test"])
        self.assertEqual(set(row["enable"]), {"gate","daily","rebuild","build"})
        for invalid in (None, [], {}, "None", [None], [1], ["Build and Test","None"],
                        ["None","None"], ["build"], ["Fullpack Test"], ["Linkage Check"]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                select(invalid)
        with self.assertRaises(ValueError):
            enrollment(NEW, TABLE, '["Build and Test"]')

    def test_external(self):
        name = "other/mod"
        self.assertEqual(enrollment(name, {}, '["Build and Test"]')["enable"], ["build"])
        self.assertEqual(enrollment(name, {})["enable"], [])
        for bad in ("null", "{}", "not JSON", '["Release Tags"]', '["Label Tests"]',
                    '["Build and Test","Fullpack Test"]', '["Build and Test","Linkage Check"]'):
            with self.assertRaises(ValueError):
                enrollment(name, {}, bad)
        text = render(name, choices=["Build and Test","Optimize Images"])["ci.yml"]
        self.assertIn('workflows: \'["Build and Test", "Optimize Images"]\'', text)
        self.assertNotIn("secrets:", text)

    def test_settings(self):
        opts = settings('{"timeout":180,"java-distribution":"temurin","cache-rfg":true}')
        p = resolve(TABLE[AE],"push",{},"refs/heads/master",lambda:False, overrides=json.dumps(opts))
        self.assertEqual(p["options"]["timeout"],180)
        self.assertTrue(p["options"]["cache-rfg"])
        self.assertTrue(p["options"]["horizonqa"])
        self.assertEqual(TABLE[AE]["build"]["timeout"],150)
        for bad in ('null','[]','{"timeout":false}','{"timeout":999999}', '{"timeout":42,"timeout":60}',
                    '{"client-only":true}','{"enable":[]}', '{"java-distribution":"$(id)"}',
                    '{"cache-rfg":"yes"}','{"secret_names":[]}', '{"workspace":"run"}'):
            with self.assertRaises(ValueError):
                settings(bad)

    def test_render(self):
        split = {"checks.yml","build-and-test.yml","post-build.yml"}
        linkage = {"linkage-check.yml"}
        labels = {"label-test.yml","label-test-review-refresh.yml"}
        self.assertEqual(set(render(AE)), split | labels | linkage)
        self.assertEqual(set(render(GT5)), split - {"post-build.yml"} | labels | linkage)
        self.assertEqual(set(render(GT+"AFSU")), {"ci.yml"} | labels)
        self.assertEqual(set(render(NEW, choices=["Build and Test","Fullpack Test"])),split)
        files = render(NEW, choices=["Build and Test","Linkage Check","Label Tests"])
        self.assertIn("linkage-check.yml", files)
        self.assertNotIn("post-build.yml", files)
        self.assertNotIn("secrets:",files["checks.yml"])
        self.assertNotIn("workflows: '",files["build-and-test.yml"])
        self.assertIn("tag:",render(NEW,choices=["Release Tags"])["ci.yml"])
        self.assertNotIn("tag:",render(NEW,choices=["None"])["ci.yml"])
        with self.assertRaises(ValueError):
            render("../escape",choices=["None"])

    def run_entry(self, name, *, event="pull_request", ref="refs/pull/1/merge", **options):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp)/"event"
            output = Path(tmp)/"output"
            source.write_text(json.dumps({"action":"opened", "pull_request":{"base":{"ref":"master"}}}))
            env = dict(GITHUB_REPOSITORY=name, GITHUB_EVENT_NAME=event, GITHUB_REF=ref,
                       GITHUB_EVENT_PATH=str(source), GITHUB_OUTPUT=str(output), **options)
            with patch.dict(os.environ, env, clear=True):
                main()
            return json.loads(output.read_text().removeprefix("plan=")) if output.exists() else None

    @patch("tools.resolve.property_choices")
    def test_entry_point(self, lookup):
        lookup.return_value = ["None"]
        empty = self.run_entry(NEW)
        self.assertFalse(any(empty[k] for k in TABLE[AE]["enable"]))
        self.assertFalse(self.run_entry(NEW, event="push", ref="refs/tags/v1")["release"])
        with self.assertRaises(ValueError):
            self.run_entry(NEW, CHECK_LABELS="true")
        lookup.return_value = ["Label Tests"]
        self.assertIsNone(self.run_entry(NEW, CHECK_LABELS="true"))
        lookup.return_value = ["Release Tags"]
        self.assertTrue(self.run_entry(NEW, event="push", ref="refs/tags/v1")["release"])
        lookup.return_value = ["Fullpack Test","Build and Test"]
        with self.assertRaises(ValueError):
            self.run_entry(NEW)
        producer = self.run_entry(NEW, SCOPE="producer", GITHUB_WORKFLOW_REF=NEW+"/.github/workflows/build-and-test.yml@refs/pull/1/merge")
        self.assertTrue(producer["build"])
        self.assertFalse(producer["gate"])
        extras = self.run_entry(NEW, SCOPE="extras", GITHUB_WORKFLOW_REF=NEW+"/.github/workflows/checks.yml@refs/pull/1/merge")
        self.assertFalse(extras["build"])
        self.assertTrue(extras["gate"])
        lookup.reset_mock()
        with self.assertRaises(ValueError):
            self.run_entry(GT5, SCOPE="extras", GITHUB_WORKFLOW_REF=GT5+"/.github/workflows/ci.yml@refs/pull/1/merge")
        self.run_entry(GT5, CHECK_LABELS="true")
        release = self.run_entry(GT5, event="push", ref="refs/tags/v1", BUILD_SETTINGS="bad")
        self.assertTrue(release["release"])
        with self.assertRaises(ValueError):
            self.run_entry(AE, SCOPE="producer", GITHUB_WORKFLOW_REF=AE+"/.github/workflows/build-and-test.yml@refs/pull/1/merge",
                           BUILD_SETTINGS='{"disable-server-auto-stop":true}')
        lookup.assert_not_called()

    def test_personal_fork(self):
        # A fork inherits the caller with no selections, so pushes there must pass and run nothing.
        for scope, name in [("all","ci.yml"),("producer","build-and-test.yml"),("extras","checks.yml")]:
            plan = self.run_entry("someone/GT5-Unofficial", event="push", ref="refs/heads/master", SCOPE=scope,
                                  GITHUB_WORKFLOW_REF="someone/GT5-Unofficial/.github/workflows/"+name+"@refs/heads/master")
            self.assertFalse(any(plan[k] for k in ROUTES))

    @patch("tools.resolve.build_access", side_effect=AssertionError("external write path"))
    def test_external_read_only(self, access):
        plan = self.run_entry("other/mod", LOCAL_WORKFLOWS='["Build and Test"]',
                              BUILD_SETTINGS='{"timeout":165}')
        self.assertTrue(plan["build"])
        self.assertEqual(plan["access"], "read")
        self.assertEqual(plan["options"]["timeout"], 165)
        self.assertFalse(plan["release"] or plan["labels"] or plan["linkage"])
        access.assert_not_called()
