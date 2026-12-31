import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from render import render
from scripts import test_results
from tools.resolve import build_access, DEFAULT, ROOT


class BuildPermissions(unittest.TestCase):
    def setUp(self):
        self.env = dict(GITHUB_ACTOR="dev", GITHUB_TRIGGERING_ACTOR="dev",
                        GITHUB_EVENT_NAME="pull_request", GITHUB_REPOSITORY="org/mod",
                        GITHUB_REF="refs/pull/12/merge")
        self.user = dict(type="User", login="dev")
        self.head = dict(repo={"full_name": "org/mod"}, ref="feature")
        self.pr = dict(user=self.user, head=self.head)
        self.data = dict(sender=self.user, pull_request=self.pr)

    @patch("tools.resolve.subprocess.check_output", return_value="write\n")
    def test_writer(self, api):
        def choose(**opts):
            return build_access(self.env, self.data, {**DEFAULT, **opts})
        self.assertEqual(choose(), "spotless")
        self.assertEqual(choose(**{"disable-spotless-pr": True}), "report")
        self.assertEqual(choose(**{"disable-spotless-pr": True, "disable-test-comment": True}), "status")
        self.env.update(GITHUB_EVENT_NAME="push", GITHUB_REF="refs/heads/master")
        self.assertEqual(choose(), "status")
        self.env.update(GITHUB_REF="refs/tags/v1")
        self.assertEqual(choose(), "read")

    @patch("tools.resolve.subprocess.check_output", return_value="admin")
    def test_untrusted(self, api):
        for event in ("merge_group", "pull_request_target", "workflow_run"):
            self.assertEqual(build_access(dict(self.env, GITHUB_EVENT_NAME=event), self.data, DEFAULT), "read")
        for head in (dict(repo=None), dict(repo={"full_name":"fork/mod"}), dict(self.head, ref="dependabot/npm/x")):
            self.pr["head"] = head
            self.assertEqual(build_access(self.env, self.data, DEFAULT), "read")
        self.pr["head"] = self.head
        self.pr["user"] = dict(type="Bot", login="dependabot[bot]")
        self.assertEqual(build_access(self.env, self.data, DEFAULT), "read")
        self.assertEqual(build_access(self.env, dict(self.data, sender=self.pr["user"]), DEFAULT), "read")
        api.assert_not_called()
        self.pr["user"] = dict(type="User", login="other")
        api.side_effect = lambda cmd, **kw: "read" if "/other/" in cmd[2] else "write"
        self.assertEqual(build_access(self.env, self.data, DEFAULT), "read")
        api.side_effect = OSError()
        self.assertEqual(build_access(self.env, self.data, DEFAULT), "read")

    def test_token_chain(self):
        for repo, path in [("GT5-Unofficial","ci.yml"), ("AFSU","ci.yml"), ("Hodgepodge","build-and-test.yml"),
                           ("Applied-Energistics-2-NH","build-and-test.yml")]:
            caller = render("GTNewHorizons/" + repo)[path].split("\n  tag:")[0]
            for scope in ("contents: write", "pull-requests: write", "statuses: write"):
                self.assertIn(scope, caller)
            self.assertNotIn("secrets:", caller)
        workflows = ROOT / ".github/workflows"
        router = (workflows/"router.yml").read_text()
        self.assertIn("permissions: {contents: write, actions: read, pull-requests: write, statuses: write}", router)
        self.assertIn("github.run_attempt != '1'", router)
        self.assertIn("'No build scheduled' || 'build-and-test'", router)
        self.assertIn("    if: always()\n", router)
        self.assertNotIn("always() && inputs.scope", router)
        self.assertIn('and $built == "success"', router)
        leaf = (workflows/"build-and-test.yml").read_text()
        self.assertEqual(leaf.count("    steps: *build-steps"), 3)
        fallback = leaf.split("\n  build-and-test:\n")[1].split("\n  status:\n")[0]
        self.assertIn("    needs: [status, report, spotless]\n    if: ${{ !cancelled() && ", fallback)
        self.assertEqual(leaf.count("built: ${{ steps.build_mod.outcome }}"), 4)
        for job, expected in [("build-and-test", []), ("status", ["statuses"]),
                              ("report", ["pull-requests", "statuses"]),
                              ("spotless", ["contents", "pull-requests", "statuses"])]:
            permissions = leaf.split("\n  " + job + ":\n")[1].split("    permissions: {")[1].split("}")[0]
            self.assertEqual([x.split(":")[0] for x in permissions.split(", ") if x.endswith(": write")], expected)
        labels = (workflows/"label-test.yml").read_text()
        caller = render("GTNewHorizons/GT5-Unofficial")["label-test.yml"]
        for text in (labels, caller):
            self.assertIn("secrets.LABEL_SYNC_APP_PRIVATE_KEY", text)
            self.assertNotIn("LABEL_APP_", text)
        self.assertEqual([l.strip() for l in labels.splitlines() if l.strip().startswith("permission-")],
                         ["permission-members: read", "permission-issues: read", "permission-pull-requests: write"])

    @patch("scripts.test_results.gh")
    def test_publish(self, gh):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, RUNNER_TEMP=tmp,
                GITHUB_REPOSITORY="org/mod", HEAD_SHA="abc", GITHUB_SERVER_URL="https://github.com",
                GITHUB_RUN_ID="1", GITHUB_STEP_SUMMARY=str(Path(tmp)/"summary"), CAN_PUBLISH="false",
                PR_NUMBER="12", DISABLE_COMMENT="false"):
            folder = test_results.report_dir()
            folder.mkdir()
            (folder/"result.json").write_text('{"title":"failed","broken":true}')
            for name in ("summary.md","comment.md"):
                (folder/name).write_text("test")
            test_results.publish()
            gh.assert_not_called()
            os.environ["CAN_PUBLISH"] = "true"
            gh.side_effect = ["", '{"head":{"sha":"abc"}}', "", ""]
            test_results.publish()
            self.assertEqual(gh.call_args_list[0].args, ("-X", "POST", "repos/org/mod/statuses/abc"))
            self.assertEqual(gh.call_args_list[0].kwargs["body"]["context"], "Tests")
            self.assertEqual(gh.call_args.args, ("-X", "POST", "repos/org/mod/issues/12/comments"))
