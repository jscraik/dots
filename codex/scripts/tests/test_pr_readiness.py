from __future__ import annotations

import builtins
import hashlib
import importlib.util
import io
import json
import os
import shlex
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from datetime import timedelta
from functools import wraps
from itertools import product
from pathlib import Path
from unittest.mock import patch

MODULE_PATH = Path(__file__).resolve().parents[1] / "pr-readiness.py"
SPEC = importlib.util.spec_from_file_location("pr_readiness", MODULE_PATH)
if SPEC is None or SPEC.loader is None:  # pragma: no cover
    raise RuntimeError(f"Unable to load validator module from {MODULE_PATH}")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


# The matrix varies reply content, not the pinned runtime. Keep launch, failure,
# timeout and hostile import tests on the unmodified one-shot path.
REPLY_MATRIX_CHILD = """
import importlib.util, json, sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]).resolve().parent))
spec = importlib.util.spec_from_file_location("readiness", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
for line in sys.stdin:
    body, disclosure = json.loads(line)
    result = module._coderabbit_reply_statement(body, allow_runtime=False, disclosure_only=disclosure)
    print(json.dumps(result), flush=True)
"""


def launch_matrix_parser(channel, directory):
    launcher = MODULE_PATH.with_name("codex-validation-python-uv.sh")
    excluded = {"PYTHONPATH", "PYTHONHOME", "BASH_ENV", "ENV"}
    env = {key: value for key, value in os.environ.items() if key not in excluded}
    env.update(UV_OFFLINE="1", UV_NO_CONFIG="1", UV_NO_PROJECT="1")
    return subprocess.Popen(
        ["bash", str(launcher), "-I", "-c", REPLY_MATRIX_CHILD, str(MODULE_PATH)],
        stdin=channel, stdout=channel, cwd=directory, env=env, start_new_session=True,
    )


@contextmanager
def matrix_parser(directory):
    client, child = socket.socketpair()
    with client, child, launch_matrix_parser(child, directory) as process:
        child.close()
        try:
            yield client
            client.shutdown(socket.SHUT_WR)
            if process.wait(timeout=MODULE.REPLY_TIMEOUT):
                raise AssertionError("Isolated reply parser failed")
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)


def matrix_remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Reply parser deadline exceeded")
    return remaining


def matrix_exchange(client, body, disclosure_only):
    deadline = time.monotonic() + MODULE.REPLY_TIMEOUT
    client.settimeout(matrix_remaining(deadline))
    client.sendall((json.dumps([body, disclosure_only]) + "\n").encode())
    reply = bytearray()
    while not reply.endswith(b"\n"):
        client.settimeout(matrix_remaining(deadline))
        chunk = client.recv(65536)
        if not chunk:
            raise EOFError("Incomplete reply from isolated parser")
        reply.extend(chunk)
    if time.monotonic() >= deadline:
        raise TimeoutError("Reply parser deadline exceeded")
    return json.loads(reply)


def matrix_request(test, client):
    original = MODULE._reply_statement_in_pinned_runtime
    checked = set()

    def parse(body, disclosure_only=False):
        result = matrix_exchange(client, body, disclosure_only)
        test.assertIsInstance(result, str)
        kind = disclosure_only, bool(result)
        if kind not in checked:
            test.assertEqual(result, original(body, disclosure_only))
            checked.add(kind)
        return result

    return parse


def reply_matrix(method):
    @wraps(method)
    def run(test):
        with tempfile.TemporaryDirectory() as directory, matrix_parser(directory) as client:
            parse = matrix_request(test, client)
            with patch.object(MODULE, "_reply_statement_in_pinned_runtime", parse):
                return method(test)

    return run


def required_check_pr(
    checks: list[dict],
    head: str,
    required: list[dict] | None = None,
) -> dict:
    base = "b" * 40
    evidence = [{"required_for_pr": 7, "isRequired": True, **check, "head_sha": head} for check in checks]
    if required is None:
        required = []
        seen = set()
        for check in evidence:
            context = check.get("context") or check.get("name")
            if context not in seen:
                required.append({"context": context, "app_id": None})
                seen.add(context)
    policy = {
        "schema_version": MODULE.REQUIRED_CHECK_POLICY_SCHEMA,
        "repository": "o/r",
        "default_branch": "main",
        "base_branch": "main",
        "base_sha": base,
        "sources": [{"kind": "test-policy"}],
        "required_checks": required,
    }
    policy["digest"] = hashlib.sha256(
        json.dumps(policy, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return {
        "number": 7,
        "baseRefName": "main",
        "baseRefOid": base,
        "headRefOid": head,
        "requiredCheckPolicy": policy,
        "requiredCheckEvidence": evidence,
        "statusCheckRollup": evidence,
    }


class AdvisoryNoticeTests(unittest.TestCase):
    head = "a" * 40
    url = "https://github.com/o/r/runs/15"

    def setUp(self):
        self.job = dict(name="Greptile Review", id=10, node_id="job", head_sha=self.head,
                        details_url="https://github.com/o/r/actions/runs/50/job/10",
                        status="completed", conclusion="success", started_at="2026-12-10T12:00:00Z",
                        completed_at="2026-12-10T12:00:04Z", app={"id": 15368, "slug": "github-actions"})
        self.output = dict(title="Greptile Review Pending", text=None, annotations_count=0,
                           summary="Greptile has not yet reviewed this PR. The check will update automatically "
                           "when Greptile posts a review. Merge is allowed but Greptile review is still expected.")
        self.notice = dict(self.job, id=15, node_id="note", details_url=self.url, external_id="",
                           conclusion="neutral", output=self.output, completed_at="2026-12-10T12:00:05Z")


    def evaluate(self, pr):
        return MODULE.checks_lane(pr, self.head)["status"]

    def cubic(self, host="github.com", **changes):
        output = dict(title="Automatic AI review not started after branch rewrite", text=None, annotations_count=0,
                      summary="This push rewrote the branch history, so cubic did not start an automatic review. "
                      "Trigger a manual review to review the rewritten content.")
        link = dict(number=7, url="https://api.github.com/repos/o/r/pulls/7",
                    head=dict(sha=self.head), base=dict(sha="b" * 40))
        raw = dict(self.notice, name="cubic · AI code reviewer", output=output, pull_requests=[link],
                   app=dict(id=1082092, slug="cubic-dev-ai"), details_url="https://www.cubic.dev/pr/o/r/pull/7")
        raw.update(changes)
        row, ci = MODULE._collect_check_runs([{"check_runs": [raw, dict(self.job, name="validate")]}],
                                             "o/r", self.head, host, 7)
        row.update(isRequired=False, required_for_pr=None)
        pr = required_check_pr([row, ci], self.head, [{"context": "validate", "app_id": 15368}])
        pr.update(url="https://github.com/o/r/pull/7", statusCheckRollup=[dict(row, detailsUrl=raw["details_url"]), ci])
        return pr, output

    def unavailable_review(self, rabbit, **changes):
        title = "Review paused" if rabbit else "AI review line limit reached"
        summary = ("Result: Skipped - Review paused\nRun ID: `123`" if rabbit else
                   "You've reached your plan's monthly review limit. cubic has reviewed 42,000 lines.")
        output = dict(title=title, summary=summary, text=None, annotations_count=0)
        extra = dict(name="CodeRabbit", app=MODULE.CODERABBIT_CHECK_APP, conclusion="skipped",
                     check_suite={"id": 52}, external_id="coderabbit-review-progress-v1:" + "a" * 64,
                     details_url="https://app.coderabbit.ai/change-stack/o/r/pull/7") if rabbit else {}
        pr, _ = self.cubic(output={**output, **changes}, **extra)
        if rabbit:
            pr["requiredCheckEvidence"][0]["coderabbitSuite"] = 52
        return pr

    def reconcile(self, pr):
        return MODULE.phase_checks_lane(pr, self.head, "review_reconciliation")

    def test_unavailable_reviews_allow_only_reconciliation(self):
        rabbit, cubic = self.unavailable_review(True), self.unavailable_review(False)
        both = {**rabbit, **{key: [cubic[key][0], *rabbit[key]] for key in ("requiredCheckEvidence", "statusCheckRollup")}}
        for pr in (rabbit, cubic, both):
            original = json.dumps(pr)
            result = self.reconcile(pr)
            self.assertEqual(result["status"], "pass", result)
            self.assertEqual(len(result["details"]["optional_notices"]), len(pr["requiredCheckEvidence"]) - 1)
            self.assertFalse(result["details"]["acceptance_claims_proven"])
            self.assertFalse(result["details"]["coderabbit_rate_limited"])
            self.assertEqual(MODULE.phase_checks_lane(pr, self.head, "update")["status"], "blocked")
            self.assertEqual(json.dumps(pr), original)

    def test_unavailable_reviews_require_exact_evidence(self):
        for rabbit in (True, False):
            for change in (dict(title="other"), dict(summary="finding"), dict(text="note"), dict(annotations_count=1)):
                self.assertEqual(self.reconcile(self.unavailable_review(rabbit, **change))["status"], "blocked")
            for key in ("requiredCheckEvidence", "statusCheckRollup"):
                for change in (dict(isRequired=True), dict(app={"id": 1}), dict(completedAt=None),
                               dict(head_sha="f" * 40), dict(conclusion="unknown")):
                    pr = self.unavailable_review(rabbit)
                    pr[key][0].update(change)
                    self.assertEqual(self.reconcile(pr)["status"], "blocked", (key, change))
                pr = self.unavailable_review(rabbit)
                pr[key].append(dict(pr[key][0]))
                self.assertEqual(self.reconcile(pr)["status"], "blocked")

    def test_unavailable_reviews_require_current_provider_binding(self):
        for rabbit in (True, False):
            binding = "coderabbitPausedBase" if rabbit else "cubicQuotaBase"
            for change in ({binding: "c" * 40}, dict(workflowRunId=123)):
                pr = self.unavailable_review(rabbit)
                pr["requiredCheckEvidence"][0].update(change)
                self.assertEqual(self.reconcile(pr)["status"], "blocked")
            pr = self.unavailable_review(rabbit)
            pr["statusCheckRollup"][0]["detailsUrl"] += "0"
            self.assertEqual(self.reconcile(pr)["status"], "blocked")
        pr = self.unavailable_review(True)
        del pr["requiredCheckEvidence"][0]["coderabbitSuite"]
        self.assertEqual(self.reconcile(pr)["status"], "blocked")

    def test_unavailable_reviews_preserve_other_blockers(self):
        for rabbit in (True, False):
            pr = self.unavailable_review(rabbit)
            policy = pr["requiredCheckPolicy"]
            policy["required_checks"] = [{"context": pr["requiredCheckEvidence"][0]["name"], "app_id": None}]
            policy["digest"] = MODULE._required_policy_digest(policy)
            self.assertEqual(self.reconcile(pr)["status"], "blocked")
            pr = self.unavailable_review(rabbit)
            pr["requiredCheckEvidence"].pop()
            self.assertEqual(self.reconcile(pr)["status"], "blocked")
            pr = self.unavailable_review(rabbit)
            pr["statusCheckRollup"].append(dict(__typename="StatusContext", context="other", state="UNKNOWN"))
            self.assertEqual(self.reconcile(pr)["status"], "blocked")


    def test_optional_cubic_skip(self):
        pr, output = self.cubic()
        result = MODULE.checks_lane(pr, self.head)
        self.assertEqual(result["status"], "pass", result)
        self.assertIn("No review credit", result["details"]["optional_notices"][0])
        pr["statusCheckRollup"][0]["workflowName"] = None
        self.assertEqual(self.evaluate(pr), "pass")
        pr["statusCheckRollup"][0]["workflowName"] = "required workflow"
        self.assertNotEqual(self.evaluate(pr), "pass")
        for key, value in [("title", "other"), ("summary", "finding"), ("text", "note"), ("annotations_count", 1)]:
            self.assertNotEqual(self.evaluate(self.cubic(output={**output, key: value})[0]), "pass")
        for change in [dict(host="elsewhere"), dict(app=dict(id=2, slug="cubic-dev-ai")),
                       dict(app=dict(id=1082092, slug="other")), dict(pull_requests=[]),
                       dict(details_url="other"), dict(conclusion="failure")]:
            self.assertNotEqual(self.evaluate(self.cubic(**change)[0]), "pass")

    def test_cubic_identity_and_required_checks(self):
        for key, value in [("isRequired", True), ("required_for_pr", 7), ("cubicRewriteBase", "d" * 40),
                           ("head_sha", "c" * 40), ("completedAt", None)]:
            pr, _ = self.cubic()
            pr["requiredCheckEvidence"][0][key] = value
            self.assertNotEqual(self.evaluate(pr), "pass")
        for key in ("statusCheckRollup", "requiredCheckEvidence"):
            pr, _ = self.cubic()
            pr[key].append(pr[key][0])
            self.assertNotEqual(self.evaluate(pr), "pass")
        pr, _ = self.cubic()
        pr["requiredCheckEvidence"][1]["conclusion"] = "failure"
        self.assertNotEqual(self.evaluate(pr), "pass")

    def test_cubic_conflicting_rollup(self):
        for mismatch in [dict(status="NEUTRAL", conclusion="FAILURE"), dict(app={}), dict(head_sha="e" * 40),
                         dict(id=42), dict(workflowName="build"), dict(isRequired=True)]:
            pr, _ = self.cubic()
            pr["statusCheckRollup"][0].update(mismatch)
            self.assertNotEqual(self.evaluate(pr), "pass")
        pr, _ = self.cubic()
        required = required_check_pr(pr["requiredCheckEvidence"], self.head)
        pr["requiredCheckPolicy"] = required["requiredCheckPolicy"]
        self.assertNotEqual(self.evaluate(pr), "pass")

    def test_partial_coverage_diagnostic(self):
        body = ('<!-- This is an auto-generated comment: summarize by coderabbit.ai -->'
                '<!-- final_review_risk_coverage:{"pathFiltersExcludedFiles":true} -->')
        hints = MODULE._review_blocker_shape_hints("coderabbitai", "comment", body, self.head)
        self.assertIn("coderabbit_filtered_coverage", hints)
        guidance = MODULE.review_clearance_guidance(self.head, ["CodeRabbit", "Codex"], diagnostics={
            "CodeRabbit": list(hints), "Codex": ["codex_security_review_in_progress"]})
        self.assertIn("excluded changed files", guidance)
        self.assertIn("CodeRabbit, Codex", guidance)
        self.assertIn("wait for that run", guidance)
        self.assertIn("cannot clear", MODULE.review_clearance_guidance(self.head, diagnostics={"CodeRabbit": list(hints)}))
        self.assertFalse(MODULE._review_blocker_shape_hints("coderabbitai", "comment", body.replace("true", "false"), self.head))


class PrReadinessTests(unittest.TestCase):
    def test_hosted_ready_scope_requires_exact_local_branch_head_and_paths(self):
        root = Path('/fixture')
        target = {'base_sha': 'a' * 40, 'head': 'b' * 40}
        slug = 'owner/website'
        hosted = {'head': {'ref': 'topic', 'repo': {'full_name': slug}}}
        fork = {'head': {'ref': 'topic', 'repo': {'full_name': 'fork/website'}}}
        with self.assertRaisesRegex(ValueError, 'source repository'):
            MODULE.require_hosted_lifecycle_scope(root, fork, target, {}, slug)
        local = {'branch': 'topic', 'head': target['head'], 'declared_paths': ['docs/example.md']}
        with patch.object(MODULE, 'changed_paths', return_value=['docs/example.md']) as changed:
            MODULE.require_hosted_lifecycle_scope(root, hosted, target, local, slug)
            changed.assert_called_once_with(root, target['base_sha'], target['head'])
            for updates in ({'head': 'c' * 40}, {'branch': 'elsewhere'},
                            {'declared_paths': ['docs/example.md', 'docs/outside.md']}):
                with self.subTest(updates=updates), self.assertRaises(ValueError):
                    MODULE.require_hosted_lifecycle_scope(root, hosted, target, local | updates, slug)

    def test_hosted_update_pins_github_repo_and_rejects_other_pull_requests(self):
        root = Path('/fixture')
        with patch.object(MODULE._scope, 'hosted_readiness_repository', return_value='owner/website'), \
                patch.object(MODULE._scope, 'readiness_repository', return_value=None), \
                patch.object(MODULE, 'git', return_value='topic'), \
                patch.object(MODULE, 'run_command') as run:
            for value in ({'isCrossRepository': True}, {'headRefName': 'other'}, {'number': 8}):
                pull = {'isCrossRepository': False, 'headRefName': 'topic', 'number': 7} | value
                run.return_value = subprocess.CompletedProcess([], 0, json.dumps(pull), '')
                self.assertEqual(MODULE.gh_pr(root, number=7), (
                    None, "hosted readiness requires the exact same-repository pull request"))
                self.assertIn('github.com/owner/website', run.call_args.args[0])

    def test_draft_create_requires_exact_binding_and_verifies_readback(self):
        root = Path('/fixture')
        slug, base, branch = 'owner/website', 'main', 'candidate'
        head_sha, base_sha = 'a' * 40, 'b' * 40
        args = MODULE.argparse.Namespace(expected_repo='Owner/website', expected_base=base,
            expected_head=branch, draft_head_sha=head_sha, draft_title='Visual baseline',
            draft_body_file=root / '.tmp/body.md')
        receipt = {'repo': {'base_branch': base, 'branch': branch, 'head_sha': head_sha,
                            'remote_base_sha': base_sha}}
        draft = {'number': 7, 'html_url': 'https://github.com/Owner/Website/pull/7',
                 'state': 'open', 'draft': True, 'node_id': 'test-pr',
                 'title': args.draft_title, 'body': 'Evidence',
                 'head': {'sha': head_sha, 'ref': branch, 'repo': {'full_name': 'owner/Website'}},
                 'base': {'sha': base_sha, 'ref': base, 'repo': {'full_name': 'OWNER/website'}}}
        first, readback = (subprocess.CompletedProcess([], 0, json.dumps(draft), ''),
                           subprocess.CompletedProcess([], 0, json.dumps(draft | {'html_url': f'https://github.com/{slug}/pull/7'}), ''))
        with patch.object(MODULE._scope, 'policy_repository_read', return_value=b'Evidence'), \
                patch.object(MODULE._scope, 'require_policy_repository_identity'), \
                patch.object(MODULE._scope, 'create_readiness_repository', return_value=slug.upper()), \
                patch.object(MODULE, 'origin_repository_slug', return_value='Owner/Website'), \
                patch.object(MODULE, 'current_worktree', return_value=(branch, head_sha, base, '', '')), \
                patch.object(MODULE, 'dirty_lane', return_value={'status': 'pass'}), \
                patch.object(MODULE, 'hosted_remote_sha', side_effect=[base_sha, head_sha]), \
                patch.object(MODULE, 'run_command', side_effect=[first, readback]) as run:
            with self.assertRaises(ValueError):
                MODULE.apply_draft_create(root, args, receipt, None, 'owner/sibling')
            run.assert_not_called()
            result = MODULE.apply_draft_create(root, args, receipt, None, slug)
        self.assertEqual(result['mutation_outcome'], 'verified')
        self.assertEqual(result['target']['head'], head_sha)
        command = run.call_args_list[0].args[0]
        self.assertIn('draft=true', command)
        self.assertIn(f'head={branch}', command)
        self.assertIn(f'repos/{slug}/pulls', command)
        self.assertEqual(run.call_count, 2)

        with patch.object(MODULE._scope, 'policy_repository_read', return_value=b'Evidence'), \
                patch.object(MODULE._scope, 'require_policy_repository_identity'), \
                patch.object(MODULE._scope, 'create_readiness_repository', return_value=slug), \
                patch.object(MODULE, 'origin_repository_slug', return_value=slug), \
                patch.object(MODULE, 'current_worktree', return_value=(branch, head_sha, base, '', '')), \
                patch.object(MODULE, 'dirty_lane', return_value={'status': 'pass'}), \
                patch.object(MODULE, 'hosted_remote_sha', side_effect=[base_sha, 'c' * 40]), \
                patch.object(MODULE, 'run_command') as run:
            with self.assertRaises(ValueError):
                MODULE.apply_draft_create(root, args, receipt, None, slug)
            run.assert_not_called()

        with patch.object(MODULE._scope, 'policy_repository_read', return_value=b'Evidence'), \
                patch.object(MODULE._scope, 'require_policy_repository_identity'), \
                patch.object(MODULE._scope, 'create_readiness_repository', return_value='owner/sibling'), \
                patch.object(MODULE, 'origin_repository_slug', return_value=slug), \
                patch.object(MODULE, 'current_worktree', return_value=(branch, head_sha, base, '', '')), \
                patch.object(MODULE, 'dirty_lane', return_value={'status': 'pass'}), \
                patch.object(MODULE, 'hosted_remote_sha', side_effect=[base_sha, head_sha]), \
                patch.object(MODULE, 'run_command') as run:
            with self.assertRaisesRegex(ValueError, 'grant changed'):
                MODULE.apply_draft_create(root, args, receipt, None, slug)
            run.assert_not_called()

    def test_draft_create_closes_only_the_identified_open_draft_on_a_wrong_head(self):
        root = Path('/fixture')
        slug, head, base = 'owner/website', 'a' * 40, 'b' * 40
        args = MODULE.argparse.Namespace(expected_repo=slug, expected_base='main', expected_head='candidate',
            draft_head_sha=head, draft_title='Draft', draft_body_file=root / '.tmp/body.md')
        receipt = {'repo': {'base_branch': 'main', 'branch': 'candidate', 'head_sha': head, 'remote_base_sha': base}}
        draft = {'number': 7, 'html_url': 'https://github.com/Owner/Website/pull/7',
                 'node_id': 'test-pr', 'state': 'open', 'draft': True, 'title': 'Draft', 'body': 'Evidence',
                 'base': {'sha': base, 'ref': 'main', 'repo': {'full_name': slug}},
                 'head': {'sha': 'c' * 40, 'ref': 'candidate', 'repo': {'full_name': slug}}}
        closed = draft | {'state': 'closed'}
        approved = draft | {'head': draft['head'] | {'sha': head}}
        wrong_head_repo = draft | {'head': draft['head'] | {'repo': {'full_name': 'owner/sibling'}}}
        wrong_base_repo = draft | {'base': draft['base'] | {'repo': {'full_name': 'owner/sibling'}}}
        for label, created, observed, final, outcome in (
            ('race at creation', draft, draft, closed, 'rolled_back'),
            ('race at readback', approved, draft, closed, 'rolled_back'),
            ('close not verified', draft, draft, draft, 'unverified'),
            ('merged before close verification', draft, draft,
             closed | {'merged_at': '2026-11-25T18:00:00Z'}, 'unverified'),
            ('changed node', draft, draft | {'node_id': 'other-pr'}, None, 'unverified'),
            ('ready for review', draft, draft | {'draft': False}, None, 'unverified'),
            ('different response head repo', wrong_head_repo, None, None, 'unverified'),
            ('different response base repo', wrong_base_repo, None, None, 'unverified'),
            ('different readback head repo', draft, wrong_head_repo, None, 'unverified'),
            ('different readback base repo', draft, wrong_base_repo, None, 'unverified'),
            ('different URL', draft | {'html_url': 'https://github.com/owner/sibling/pull/7'},
             None, None, 'unverified'),
            ('different ref case', draft, draft | {'head': draft['head'] | {'ref': 'Candidate'}},
             None, 'unverified'),
        ):
            payloads = [created]
            if observed is not None:
                payloads.append(observed)
            if final is not None:
                payloads.extend([closed, final])
            responses = [subprocess.CompletedProcess([], 0, json.dumps(item), '') for item in payloads]
            with (self.subTest(label),
                  patch.object(MODULE._scope, 'policy_repository_read', return_value=b'Evidence'),
                  patch.object(MODULE._scope, 'require_policy_repository_identity'),
                  patch.object(MODULE._scope, 'create_readiness_repository', return_value=slug),
                  patch.object(MODULE, 'origin_repository_slug', return_value=slug),
                  patch.object(MODULE, 'current_worktree', return_value=('candidate', head, 'main', '', '')),
                  patch.object(MODULE, 'dirty_lane', return_value={'status': 'pass'}),
                  patch.object(MODULE, 'hosted_remote_sha', side_effect=[base, head]),
                  patch.object(MODULE, 'run_command', side_effect=responses) as run):
                result = MODULE.apply_draft_create(root, args, receipt, None, slug)
                self.assertEqual(result['status'], 'blocked')
                self.assertEqual(result['mutation_outcome'], outcome)
                self.assertEqual(run.call_count, len(responses))
                if final is not None:
                    self.assertEqual(run.call_args_list[2].args[0],
                                     ['gh', 'api', '--hostname', 'github.com', '--method', 'PATCH',
                                      'repos/owner/website/pulls/7', '-f', 'state=closed'])
                    self.assertEqual(result['observed_pr'], 7)

    def test_required_check_run_needs_exact_pr_eligibility(self):
        head = 'a' * 40
        check = {'__typename': 'CheckRun', 'name': 'build', 'app': {'id': 42},
                 'status': 'COMPLETED', 'conclusion': 'SUCCESS'}
        for eligibility, expected in ((7, 'pass'), (8, 'blocked'), (None, 'blocked'),
                                      (True, 'blocked'), ('7', 'blocked')):
            with self.subTest(eligibility=eligibility):
                pr = required_check_pr([{**check, 'required_for_pr': eligibility}], head)
                self.assertEqual(MODULE.checks_lane(pr, head)['status'], expected)

    def test_ineligible_success_cannot_clear_eligible_required_failure(self):
        head = 'a' * 40
        old = {'__typename': 'CheckRun', 'name': 'build', 'app': {'id': 42},
               'workflowName': 'workflow-one', 'workflowRunId': 'run-one', 'status': 'COMPLETED', 'conclusion': 'FAILURE',
               'startedAt': '2026-11-23T12:00:00Z', 'completedAt': '2026-11-23T12:01:00Z'}
        newer = {**old, 'required_for_pr': None, 'conclusion': 'SUCCESS',
                 'startedAt': '2026-11-23T12:02:00Z', 'completedAt': '2026-11-23T12:03:00Z'}
        pr = required_check_pr([old, newer], head, required=[{'context': 'build', 'app_id': 42}])
        self.assertEqual(MODULE.checks_lane(pr, head)['status'], 'fail')

    def test_readiness_fixtures_preserve_external_git_overrides(self):
        with tempfile.TemporaryDirectory() as directory:
            external = Path(directory)
            environment = {'PATH': os.defpath, 'HOME': directory,
                           'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull}
            subprocess.run(['git', 'init', '-q', str(external)], env=environment,
                           check=True, capture_output=True, timeout=15)
            config = external / '.git/config'
            before = config.read_bytes()
            with patch.dict(os.environ, {'GIT_DIR': str(external / '.git'),
                    'GIT_COMMON_DIR': str(external / '.git'), 'GIT_WORK_TREE': directory,
                    'GIT_INDEX_FILE': str(external / 'caller-index')}, clear=False):
                self.test_dirty_probe_does_not_execute_repository_fsmonitor()
                self.test_documentary_review_risk_uses_hosted_tree_and_preserves_the_other_repo_rule()
            self.assertEqual(config.read_bytes(), before)
            self.assertFalse((external / 'caller-index').exists())
    def test_supersession_head_race_reports_closed_unreviewed_head_without_rollback(self):
        args, snapshot = self.lifecycle_data('close')
        args.repo_root, args.phase = Path('/fixture'), None
        receipt = {'schema_version': 'pr-lifecycle/v1', 'status': 'pass', 'operation': 'close',
            'checked_at': MODULE.datetime.now(MODULE.UTC).isoformat(), 'acceptance_claims_proven': False,
            'snapshot': snapshot, 'after': {'state': 'closed', 'draft': True}}
        args.write_receipt, args.apply_lifecycle = False, True
        after = {**snapshot['target'], 'state': 'closed', 'head': 'f' * 40}
        with patch.object(MODULE, '_lifecycle_snapshot', return_value=snapshot), \
                patch.object(MODULE._scope, 'require_policy_repository_path'), \
                patch.object(MODULE._scope, 'require_policy_repository_identity'), \
                patch.object(MODULE._scope, 'policy_repository_read', return_value=json.dumps(receipt).encode()), \
                patch.object(MODULE, '_lifecycle_request', return_value=(after, {})), \
                patch.object(MODULE, 'run_command', return_value=subprocess.CompletedProcess([], 0, '{}', '')) as mutate, \
                patch.object(MODULE, 'parse_args', return_value=args), \
                patch.object(MODULE, 'resolve_root', return_value=Path('/fixture')), \
                patch.object(MODULE._scope, 'policy_repository_identity', return_value='identity'), \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(MODULE.main(), 2)
            result = json.loads(output.getvalue())
            self.assertEqual(result['status'], 'blocked')
            self.assertEqual(result['mutation_outcome'], 'unverified')
            self.assertEqual(result['observed_target'],
                             {'number': 7, 'state': 'closed', 'draft': True, 'head': 'f' * 40})
            mutate.assert_called_once()

    def test_dirty_probe_does_not_execute_repository_fsmonitor(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            # Never let inherited Git selectors redirect fixture setup into the
            # caller's repository or load its global configuration.
            environment = {'PATH': os.defpath, 'HOME': directory,
                           'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull}
            def git(*arguments):
                return subprocess.run(['git', '-C', str(root), *arguments],
                    check=True, capture_output=True, text=True, env=environment)
            git('init', '-q')
            git('read-tree', '--empty')
            marker = root / 'should-not-run'
            provider = root / '.git/hostile-monitor'
            provider.write_text('#!/bin/sh\ntouch ' + shlex.quote(str(marker)) + '\n')
            provider.chmod(0o700)
            git('config', 'core.fsmonitor', str(provider))
            with patch.dict(os.environ, environment, clear=True):
                self.assertEqual(MODULE.dirty_lane(root)['status'], 'pass')
            self.assertFalse(marker.exists())
            git('-c', 'core.fsmonitorHookVersion=2', 'status', '--porcelain=v1')
            self.assertTrue(marker.exists(), 'The owned monitor must detect an actual invocation')

    def test_context_only_branch_summary_fetches_authoritative_app_identities(self):
        base = 'b' * 40
        branch = {'name': 'main', 'commit': {'sha': base}, 'protected': True,
                  'protection': {'required_status_checks': {'contexts': ['build']}}}
        full = {'required_status_checks': {'contexts': ['build'],
                                           'checks': [{'context': 'build', 'app_id': 42}]}}
        with patch.object(MODULE, 'run_command', side_effect=[
                subprocess.CompletedProcess([], 0, json.dumps(value), '')
                for value in (branch, [[]], full, {"full_name": "o/r", "default_branch": "main"})]) as calls:
            policy, error = MODULE._required_check_policy(Path('/fixture'), 'o/r', 'main', base, 'github.com')
        self.assertIsNone(error)
        self.assertEqual(policy['required_checks'], [{'context': 'build', 'app_id': 42}])
        self.assertIn('/protection', calls.call_args_list[-2].args[0][2])

    def test_later_optional_inventory_cannot_clear_an_earlier_rollup(self):
        head = 'a' * 40
        for required in ([], [{'context': 'validate', 'app_id': None}]):
            for state, expected in [('FAILURE', 'fail'), ('PENDING', 'blocked'), ('UNKNOWN', 'blocked')]:
                rollup = [{'__typename': 'StatusContext', 'context': 'validate', 'state': 'SUCCESS'},
                          {'__typename': 'StatusContext', 'context': 'lint', 'state': 'SUCCESS'}]
                pr = required_check_pr(rollup, head, required)
                pr['requiredCheckEvidence'][1]['state'] = state
                pr['statusCheckRollup'] = rollup
                with self.subTest(required=required, state=state):
                    result = MODULE.checks_lane(pr, head)
                    self.assertEqual(result['status'], expected)
                    if state == 'UNKNOWN':
                        self.assertTrue(result['details']['unknown_required'])

    def test_superseded_unknown_attempt_does_not_block_pending_reconciliation(self):
        head = 'a' * 40
        old = {'__typename': 'CheckRun', 'name': 'lint', 'app': {'id': 42},
               'workflowName': 'lint-workflow', 'workflowRunId': 'lint-run', 'status': 'COMPLETED', 'conclusion': 'NEUTRAL',
               'startedAt': '2026-11-22T17:00:00Z', 'completedAt': '2026-11-22T17:01:00Z'}
        new = {**old, 'conclusion': 'SUCCESS', 'startedAt': '2026-11-22T17:02:00Z',
               'completedAt': '2026-11-22T17:03:00Z'}
        build = {'__typename': 'StatusContext', 'context': 'build', 'state': 'PENDING'}
        for current, expected in (('SUCCESS', 'pass'), ('NEUTRAL', 'blocked'), ('MYSTERY', 'blocked')):
            pr = required_check_pr([old, {**new, 'conclusion': current}, build], head,
                                  required=[{'context': 'build', 'app_id': None}])
            pr['statusCheckRollup'] = [{**new, 'conclusion': current}, build]
            with self.subTest(current=current):
                result = MODULE.phase_checks_lane(pr, head, 'review_reconciliation')
                self.assertEqual(result['status'], expected)

    def test_authenticated_rate_limit_admits_thread_resolution_only(self):
        head = "a" * 40
        quota = {"__typename": "CheckRun", "name": "CodeRabbit", "status": "COMPLETED",
                 "conclusion": "NEUTRAL", "startedAt": "2026-12-07T10:44:47Z",
                 "completedAt": "2026-12-07T10:44:47Z"}
        execution = {**quota, "app": MODULE.CODERABBIT_CHECK_APP, "coderabbitSuite": 1234,
                     "coderabbitPullRequest": 7, "coderabbitBase": "b" * 40,
                     "coderabbitTitle": "Review rate limited"}
        build = {"__typename": "StatusContext", "context": "build", "state": "PENDING"}

        def snapshot(record=execution, extra=()):
            result = required_check_pr([record, build, *extra], head, [{"context": "build", "app_id": None}])
            result["headRefOid"] = head
            result["statusCheckRollup"] = [quota, build, *extra]
            return result

        pr = snapshot()
        original = json.dumps(pr, sort_keys=True)
        result = MODULE.phase_checks_lane(pr, head, "review_reconciliation")
        self.assertEqual(result["status"], "pass")
        self.assertTrue(result["details"]["coderabbit_rate_limited"])
        self.assertFalse(result["details"]["acceptance_claims_proven"])
        self.assertEqual(MODULE.phase_checks_lane(pr, head, "update")["status"], "blocked")
        self.assertEqual(json.dumps(pr, sort_keys=True), original)
        for changes in ({"app": {"id": 1}}, {"coderabbitTitle": "Review paused"},
                        {"coderabbitSuite": None}, {"coderabbitPullRequest": 8},
                        {"coderabbitBase": "c" * 40}, {"completedAt": None}):
            with self.subTest(changes=changes):
                result = MODULE.phase_checks_lane(snapshot({**execution, **changes}), head, "review_reconciliation")
                self.assertEqual(result["status"], "blocked")
        for state, expected in (("UNKNOWN", "blocked"), ("FAILURE", "pass")):
            pr = snapshot(extra=({"__typename": "StatusContext", "context": "lint", "state": state},))
            self.assertEqual(MODULE.phase_checks_lane(pr, head, "review_reconciliation")["status"], expected)
            if state == "FAILURE":
                self.assertEqual(MODULE.phase_checks_lane(pr, head, "update")["status"], "fail")
        missing = snapshot()
        missing["requiredCheckEvidence"].pop()
        result = MODULE.phase_checks_lane(missing, head, "review_reconciliation")
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["details"]["missing"], ["build"])
        ambiguous = snapshot(extra=(quota,))
        self.assertEqual(MODULE.phase_checks_lane(ambiguous, head, "review_reconciliation")["status"], "blocked")

        for completed, expected in (("2026-12-07T10:44:46Z", "pass"),
                                    ("2026-12-07T10:44:46.500Z", "blocked"),
                                    ("2026-12-07T10:44:45Z", "blocked"), ("invalid", "blocked")):
            with self.subTest(completed=completed):
                pr = snapshot({**execution, "completedAt": completed})
                for key in ("requiredCheckEvidence", "statusCheckRollup"):
                    pr[key][1] = {**pr[key][1], "state": "SUCCESS"}
                # Even a one-second difference between sources must block.
                self.assertEqual(MODULE.phase_checks_lane(pr, head, "review_reconciliation")["status"], "blocked")
                pr["statusCheckRollup"][0] = {**quota, "completedAt": completed}
                original = json.dumps(pr, sort_keys=True)
                result = MODULE.phase_checks_lane(pr, head, "review_reconciliation")
                self.assertEqual(result["status"], expected)
                if expected == "pass":
                    self.assertFalse(result["details"]["acceptance_claims_proven"])
                    self.assertTrue(result["details"]["coderabbit_rate_limited"])
                self.assertEqual(MODULE.phase_checks_lane(pr, head, "update")["status"], "blocked")
                self.assertEqual(json.dumps(pr, sort_keys=True), original)

    def test_coderabbit_unavailable_attempts_need_a_verified_later_success(self):
        head = "a" * 40
        app = {"id": 347564, "slug": "coderabbitai"}
        conclusions = ("skipped", "neutral", "success")
        titles = ("Review paused", "Review rate limited", "Finished")
        rest_runs, nodes = [], []
        for number, (conclusion, title) in enumerate(zip(conclusions, titles, strict=True), 1):
            start = f"2026-12-03T1{number}:00:00Z"
            end = f"2026-12-03T1{number}:01:00Z"
            node_id = f"check-{number}"
            rest_runs.append({"id": number, "node_id": node_id, "name": "CodeRabbit",
                              "head_sha": head, "app": app, "check_suite": {"id": 1234},
                              "pull_requests": [{"number": 7, "url": "https://api.github.com/repos/o/r/pulls/7",
                                                 "head": {"sha": head}, "base": {"sha": "b" * 40}}],
                              "external_id": f"coderabbit-review-progress-v1:{number:064x}",
                              "output": {"title": title}, "status": "completed",
                              "conclusion": conclusion, "started_at": start, "completed_at": end})
            nodes.append({"__typename": "CheckRun", "id": node_id, "databaseId": number,
                          "name": "CodeRabbit", "status": "COMPLETED", "conclusion": conclusion.upper(),
                          "startedAt": start, "completedAt": end, "isRequired": True,
                          "checkSuite": {"databaseId": 1234, "app": {"databaseId": 347564, "slug": "coderabbitai"},
                                         "commit": {"oid": head}, "repository": {"nameWithOwner": "o/r"},
                                         "matchingPullRequests": {"totalCount": 1, "nodes": [
                                             {"number": 7, "headRefOid": head, "baseRefOid": "b" * 40,
                                              "baseRepository": {"nameWithOwner": "o/r"}}]},
                                         "workflowRun": None}})

        def collect(check_nodes):
            values = [{"check_runs": rest_runs}], [[]], {"data": {"nodes": check_nodes}}
            with patch.object(MODULE, "run_command", side_effect=[
                subprocess.CompletedProcess([], 0, json.dumps(value), "") for value in values
            ]) as command:
                evidence, error = MODULE._current_check_inventory(Path.cwd(), "o/r", head, "github.com", pr_number=7)
            self.assertIn("checkSuite{databaseId app{databaseId slug}", command.call_args.args[0][6])
            return evidence, error

        evidence, error = collect(nodes)
        self.assertIsNone(error)
        self.assertEqual([row["coderabbitSuite"] for row in evidence], [1234] * 3)

        def checks(rows, *, rollup=None):
            pr = required_check_pr(rows, head, required=[{"context": "CodeRabbit", "app_id": 347564}])
            pr["statusCheckRollup"] = [{"name": "CodeRabbit", "state": "success"}] if rollup is None else rollup
            return MODULE.checks_lane(pr, head)

        paused, limited, success = evidence
        result = checks(evidence)
        self.assertEqual(result["status"], "pass")
        self.assertEqual(MODULE._current_check_attempts(evidence, head, 7, "b" * 40), [success])
        self.assertEqual(checks(evidence, rollup=[{"name": "CodeRabbit", "state": "failure"}])["status"], "fail")

        # PR #55 reported both attempts as optional in the current branch policy.
        skipped, finished = ({**item, "isRequired": False, "required_for_pr": None}
                             for item in (paused, success))
        skipped["coderabbitTitle"] = "Review skipped: reviews are disabled for this base branch"
        empty = {**skipped, "coderabbitTitle": "No files to review"}
        current = MODULE._current_check_attempts
        self.assertEqual(current([empty], head, 7, "b" * 40), [empty])
        self.assertEqual(current([finished, empty], head, 7, "b" * 40), [finished])
        for change in ({"conclusion": "failure"}, {"conclusion": "neutral"},
                       {"coderabbitSuite": 42}, {"coderabbitPullRequest": 8},
                       {"coderabbitBase": "c" * 40}, {"head_sha": "c" * 40},
                       {"coderabbitAttempt": finished["coderabbitAttempt"]},
                       {"completedAt": finished["startedAt"]},
                       {"coderabbitTitle": "No files to review. Findings remain."}):
            rows = [{**empty, **change}, finished]
            self.assertEqual(current(rows, head, 7, "b" * 40), rows)
        required = [{**paused, "coderabbitTitle": "No files to review"}, success]
        self.assertEqual(current(required, head, 7, "b" * 40), required)
        mixed = [empty, success]
        self.assertEqual(current(mixed, head, 7, "b" * 40), mixed)
        self.assertEqual(MODULE._current_check_attempts([skipped, finished], head, 7, "b" * 40), [finished])
        for changes in (
            {"coderabbitTitle": "Review skipped"},
            {"conclusion": "neutral"},
            {"conclusion": "failure"},
        ):
            with self.subTest(disabled_base_attempt=changes):
                earlier = {**skipped, **changes}
                self.assertEqual(MODULE._current_check_attempts([earlier, finished], head, 7, "b" * 40),
                                 [earlier, finished])
        self.assertEqual(MODULE._current_check_attempts([skipped], head, 7, "b" * 40), [skipped])

        for changes in (
            {"coderabbitSuite": 1235}, {"app": {"id": 987, "slug": "coderabbitai"}},
            {"coderabbitAttempt": "unbound"}, {"coderabbitAttempt": limited["coderabbitAttempt"]},
            {"coderabbitTitle": "Different check"}, {"status": "in_progress", "conclusion": None},
            {"startedAt": limited["completedAt"]}, {"startedAt": None},
            {"isRequired": False, "required_for_pr": None}, {"coderabbitPullRequest": 8},
            {"coderabbitBase": "d" * 40}, {"coderabbitPullRequest": None},
        ):
            with self.subTest(changes=changes):
                self.assertEqual(checks([paused, limited, {**success, **changes}])["status"], "blocked")
        for changes, expected in (
            ({"conclusion": "failure"}, "fail"),
            ({"coderabbitTitle": "Unrecognized neutral result"}, "blocked"),
            ({"startedAt": "2026-12-03T14:00:00Z", "completedAt": "2026-12-03T14:01:00Z"}, "blocked"),
        ):
            with self.subTest(earlier_attempt=changes):
                self.assertEqual(checks([paused, {**limited, **changes}, success])["status"], expected)
        self.assertEqual(checks(evidence + [{**success, "id": 4, "status": "queued",
                                             "conclusion": None, "coderabbitAttempt": ""}])["status"], "blocked")
        self.assertEqual(MODULE.checks_lane(required_check_pr(evidence, "b" * 40)
                         | {"requiredCheckEvidence": evidence}, "b" * 40)["status"], "blocked")
        self.assertEqual(MODULE.reviews_lane(Path.cwd(), {}, head)["status"], "blocked")

        association = rest_runs[-1]["pull_requests"][0]
        for rows in ([], [association, {**association, "number": 8}],
                     [{**association, "head": {"sha": "d" * 40}}],
                     [{**association, "url": "https://api.github.com/repos/other/r/pulls/7"}]):
            with self.subTest(associations=rows), patch.dict(rest_runs[-1], {"pull_requests": rows}):
                joined, error = collect(nodes)
                self.assertIsNone(error)
                self.assertNotIn("coderabbitSuite", joined[-1])
                self.assertEqual(checks(joined)["status"], "blocked")

        match = nodes[-1]["checkSuite"]["matchingPullRequests"]["nodes"][0]
        for matches in ({"totalCount": 0, "nodes": []}, {"totalCount": 2, "nodes": [match, {**match, "number": 8}]},
                        {"totalCount": 1, "nodes": [{**match, "baseRefOid": "d" * 40}]}):
            with self.subTest(graphql_associations=matches):
                wrong_suite = {**nodes[-1]["checkSuite"], "matchingPullRequests": matches}
                joined, error = collect([*nodes[:-1], {**nodes[-1], "checkSuite": wrong_suite}])
                self.assertIsNone(error)
                self.assertEqual(checks(joined)["status"], "blocked")

        for mismatch in ({"databaseId": 1235}, {"app": {"databaseId": 987, "slug": "coderabbitai"}}):
            with self.subTest(suite_mismatch=mismatch):
                wrong_suite = {**nodes[-1]["checkSuite"], **mismatch}
                joined, error = collect([*nodes[:-1], {**nodes[-1], "checkSuite": wrong_suite}])
                self.assertEqual(joined, [])
                self.assertIn("malformed or unstable", error)

    def test_required_execution_collection_failure_has_a_bounded_category(self):
        pr = {'requiredCheckPolicy': {},
              'requiredCheckPolicyError': 'current-head check-run inventory unavailable'}
        result = MODULE.checks_lane(pr, 'a' * 40)
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(result['details']['collection_stage'], 'execution')
        self.assertIn('check-run inventory unavailable', result['evidence'])

    def test_failed_status_probe_never_reports_clean(self):
        for status in (1, 128):
            with self.subTest(status=status), patch.object(MODULE, 'run_command',
                    return_value=subprocess.CompletedProcess([], status, '', 'private detail')):
                result = MODULE.dirty_lane(Path('/fixture'))
                self.assertEqual(result['status'], 'blocked')
                self.assertNotIn('private detail', result['evidence'])

    def test_lifecycle_checkout_requires_the_public_github_host(self):
        for url, accepted in [('https://github.com/o/r', True),
                              ('https://enterprise.example/o/r', False),
                              ('https://github.com/other/repo', False)]:
            with self.subTest(url=url), patch.object(MODULE, 'run_command', return_value=
                    subprocess.CompletedProcess([], 0, json.dumps({'nameWithOwner': 'o/r', 'url': url}), '')):
                repo, error = MODULE.repository_slug(Path('/fixture'), required_host="github.com")
                self.assertEqual(error is None, accepted)
                self.assertEqual(repo, 'o/r' if accepted else None)

    def test_lifecycle_expiry_after_final_snapshot_blocks_mutation(self):
        args, snapshot = self.lifecycle_data()
        checked = MODULE.datetime.fromisoformat('2026-11-22T22:00:00+00:00')
        receipt = {'schema_version': 'pr-lifecycle/v1', 'status': 'pass', 'operation': 'ready',
                   'checked_at': checked.isoformat(), 'acceptance_claims_proven': False,
                   'snapshot': snapshot, 'after': {'state': 'open', 'draft': False}}
        args.write_receipt, args.apply_lifecycle = False, True
        class Clock(MODULE.datetime):
            values = iter([checked.timestamp() + 299, checked.timestamp() + 302])
            @classmethod
            def now(cls, tz=None):
                return cls.fromtimestamp(next(cls.values), tz)
        with patch.object(MODULE, 'datetime', Clock), \
                patch.object(MODULE, '_lifecycle_snapshot', return_value=snapshot), \
                patch.object(MODULE._scope, 'require_policy_repository_path'), \
                patch.object(MODULE._scope, 'require_policy_repository_identity'), \
                patch.object(MODULE._scope, 'policy_repository_read', return_value=json.dumps(receipt).encode()), \
                patch.object(MODULE, 'run_command') as mutate:
            with self.assertRaisesRegex(ValueError, 'stale'):
                MODULE._lifecycle_execute(Path('/fixture'), args, 'identity')
            mutate.assert_not_called()

    def test_unavailable_scope_cannot_replace_an_existing_receipt(self):
        args = MODULE.argparse.Namespace(repo_root=Path.cwd(), scope_file=None,
            review_waiver_file=None, receipt=Path('receipt.json'), lifecycle=None,
            lifecycle_head=None, replacement_pr=None, apply_lifecycle=False,
            export_review_clearance=False, check_receipt=False, write_receipt=True,
            phase='update')
        for status in ('blocked', 'fail'):
            result = {'schema_version': MODULE.SCHEMA_VERSION, 'phase': 'update',
                'status': status, 'checked_at': '2026-11-22T21:00:00Z',
                'repo': {'root': str(Path.cwd()), 'branch': 'codex/candidate',
                    'head_sha': 'a' * 40, 'base_branch': 'main', 'base_sha': 'b' * 40,
                    'remote': 'origin', 'remote_base_sha': 'b' * 40, 'remote_head_sha': 'a' * 40},
                'lanes': {name: {'status': 'pass', 'evidence': name} for name in MODULE.RECEIPT_LANES},
                'blockers': [], 'evidence_refs': [],
                'receipt': {'path': 'receipt.json', 'scope_digest': 'e' * 64}}
            result['lanes']['scope'] = {'status': status, 'evidence': 'scope unavailable',
                                       'details': {'declared_paths': []}}
            self.assertIsNone(MODULE.validate_receipt_schema(result))
            result['receipt']['scope_digest'] = ''
            self.assertEqual(MODULE.validate_receipt_schema(result), 'receipt publication details are malformed')
            with self.subTest(status=status), \
                    patch.object(MODULE, 'parse_args', return_value=args), \
                    patch.object(MODULE, 'resolve_root', return_value=Path.cwd()), \
                    patch.object(MODULE._scope, 'require_policy_repository_path'), \
                    patch.object(MODULE._scope, 'policy_repository_identity', return_value='identity'), \
                    patch.object(MODULE._scope, 'require_policy_repository_identity'), \
                    patch.object(MODULE, 'build_result', return_value=result), \
                    patch.object(MODULE._scope, 'write_policy_repository_receipt') as write, \
                    patch('sys.stdout', new_callable=io.StringIO) as output:
                self.assertEqual(MODULE.main(), 2)
                write.assert_not_called()
                self.assertIn('cannot be persisted', json.loads(output.getvalue())['error'])

    def test_hosted_repository_case_matches_origin(self):
        args = MODULE.argparse.Namespace(remote='origin', expected_repo='Owner/Kit')
        with patch.dict(MODULE.os.environ, {}, clear=True), patch.object(MODULE, 'origin_repository_slug', return_value='owner/kit'):
            MODULE.require_hosted_repository(Path('/fixture'), args, 'owner/kit')
            for args.expected_repo in ('owner/other', 'owner/Kit'):
                with self.assertRaises(ValueError):
                    MODULE.require_hosted_repository(Path('/fixture'), args, 'owner/kit')

    def test_lifecycle_repository_case_matches_origin(self):
        args = MODULE.argparse.Namespace(expected_pr=7, lifecycle_head='a' * 40, expected_repo='Owner/Kit',
                                         lifecycle='ready', base='main', replacement_pr=None)
        context = MODULE._lifecycle_gate.LifecycleSnapshotContext(Path('/fixture'), args)
        target = {'head': args.lifecycle_head, 'base': 'main'}
        with patch.dict(MODULE.os.environ, {}, clear=True), \
                patch.object(MODULE, 'origin_repository_slug', return_value='Owner/Kit'), \
                patch.object(MODULE, 'repository_slug', return_value=('owner/kit', None)), \
                patch.object(MODULE, '_lifecycle_request', return_value=(target, {})):
            context.read_target()
            self.assertEqual(context.repo, 'owner/kit')

    def lifecycle_data(self, operation='ready'):
        args = MODULE.argparse.Namespace(lifecycle=operation, lifecycle_head='a' * 40,
            expected_repo='o/r', expected_pr=7, expected_head=None, expected_thread_id=None,
            expected_base=None, base=None, replacement_pr=9 if operation == 'close' else None,
            receipt=Path('receipt.json'), scope_file=Path('scope.txt'), review_waiver_file=None,
            export_review_clearance=False, write_receipt=True, check_receipt=False, apply_lifecycle=False)
        target = {'number': 7, 'url': 'https://github.com/o/r/pull/7', 'node_id': 'PR_original',
                  'head': 'a' * 40, 'base': 'main', 'base_sha': 'b' * 40,
                  'state': 'closed' if operation == 'reopen' else 'open', 'draft': True,
                  'merged_at': None}
        snapshot = {'repository': 'o/r', 'host': 'github.com', 'target': target,
                    'replacement': {'number': 9, 'merge_commit': 'c' * 40} if operation == 'close' else None,
                    'local': {'root': '/fixture', 'branch': 'codex/lifecycle', 'head': 'd' * 40,
                              'scope_digest': 'e' * 64, 'declared_paths': ['source.py']},
                    'observed': {'ci': 'failure', 'reviews': 'CHANGES_REQUESTED'}}
        return args, snapshot

    def lifecycle_response(self, target):
        payload = {key: target[key] for key in ('number', 'node_id', 'state', 'draft', 'merged_at')}
        payload.update(html_url=target['url'], head={'sha': target['head']},
                       base={'ref': target['base'], 'sha': target['base_sha'], 'repo': {'full_name': 'o/r'}})
        return subprocess.CompletedProcess([], 0, json.dumps(payload), '')

    def ready_response(self, target, *, fields=None, **extra):
        pull_request = {'id': target['node_id'], 'headRefOid': target['head'],
                        'state': target['state'].upper(), 'isDraft': target['draft']}
        payload = {'data': {'markPullRequestReadyForReview': {'pullRequest': pull_request | (fields or {})}},
                   **extra}
        return subprocess.CompletedProcess([], 0, json.dumps(payload), '')

    def test_ready_response_cannot_hide_changed_head_behind_readback(self):
        args, snapshot = self.lifecycle_data()
        after = {**snapshot['target'], 'draft': False}
        receipt = {'schema_version': 'pr-lifecycle/v1', 'status': 'pass', 'operation': 'ready',
                   'checked_at': MODULE.datetime.now(MODULE.UTC).isoformat(),
                   'acceptance_claims_proven': False, 'snapshot': snapshot,
                   'after': {'state': 'open', 'draft': False}}
        args.write_receipt, args.apply_lifecycle = False, True
        for response_target in (after, {**after, 'head': 'f' * 40},
                                {**after, 'node_id': 'PR_other'}, {**after, 'draft': True}):
            with self.subTest(response_target=response_target), \
                    patch.object(MODULE, '_lifecycle_snapshot', return_value=snapshot), \
                    patch.object(MODULE._scope, 'require_policy_repository_path'), \
                    patch.object(MODULE._scope, 'require_policy_repository_identity'), \
                    patch.object(MODULE._scope, 'policy_repository_read', return_value=json.dumps(receipt).encode()), \
                    patch.object(MODULE, 'run_command', return_value=self.ready_response(response_target)) as mutate, \
                    patch.object(MODULE, '_lifecycle_request', return_value=(after, {})):
                if response_target == after:
                    self.assertTrue(MODULE._lifecycle_execute(Path('/fixture'), args, 'identity')['transition_verified'])
                else:
                    with self.assertRaises(MODULE.LifecycleOutcomeUnverified):
                        MODULE._lifecycle_execute(Path('/fixture'), args, 'identity')
                mutate.assert_called_once()

    def test_lifecycle_receipt_performs_only_its_exact_transition_without_clearance(self):
        for operation, repo in product(('close', 'ready', 'reopen'), ('o/r', 'O/R')):
            args, snapshot = self.lifecycle_data(operation)
            args.expected_repo = repo
            with self.subTest(operation=operation, repo=repo), patch.object(MODULE, '_lifecycle_snapshot', return_value=snapshot), \
                    patch.object(MODULE._scope, 'require_policy_repository_path'), \
                    patch.object(MODULE._scope, 'require_policy_repository_identity'), \
                    patch.object(MODULE._scope, 'write_policy_repository_receipt') as write, \
                    patch.object(MODULE, 'run_command', return_value=subprocess.CompletedProcess([], 0, '{}', '')) as mutate:
                receipt = MODULE._lifecycle_execute(Path('/fixture'), args, 'identity')
                self.assertFalse(receipt['acceptance_claims_proven'])
                self.assertEqual(receipt['snapshot']['observed']['ci'], 'failure')
                mutate.assert_not_called()
                self.assertEqual(json.loads(write.call_args.args[2]), receipt)
                args.write_receipt, args.apply_lifecycle = False, True
                after = {**snapshot['target'], **receipt['after']}
                mutate.return_value = (self.ready_response(after) if operation == 'ready'
                                       else self.lifecycle_response(after))
                with patch.object(MODULE._scope, 'policy_repository_read', return_value=json.dumps(receipt).encode()), \
                        patch.object(MODULE, '_lifecycle_request', return_value=(after, {})) as readback:
                    result = MODULE._lifecycle_execute(Path('/fixture'), args, 'identity')
                readback.assert_called_once_with(Path('/fixture'), snapshot['repository'], args.expected_pr)
                self.assertTrue(result['transition_verified'])
                self.assertFalse(result['acceptance_claims_proven'])
                command = mutate.call_args.args[0]
                self.assertNotIn('--delete-branch', command)
                if operation == 'ready':
                    self.assertIn('id=PR_original', command)
                else:
                    self.assertIn('state=' + receipt['after']['state'], command)
                    self.assertIn('repos/o/r/pulls/7', command)

    def test_lifecycle_consumer_rejects_wrong_operation_identity_state_and_scope(self):
        args, snapshot = self.lifecycle_data()
        receipt = {'schema_version': 'pr-lifecycle/v1', 'status': 'pass', 'operation': 'ready',
                   'checked_at': MODULE.datetime.now(MODULE.UTC).isoformat(),
                   'acceptance_claims_proven': False, 'snapshot': snapshot,
                   'after': {'state': 'open', 'draft': False}}
        args.write_receipt, args.apply_lifecycle = False, True
        mutations = (
            {'operation': 'close'}, {'checked_at': '2000-01-01T00:00:00+00:00'},
            {'after': {'state': 'closed', 'draft': True}}, {'acceptance_claims_proven': True},
            {'snapshot': {**snapshot, 'repository': 'other/repo'}},
            {'snapshot': {**snapshot, 'target': {**snapshot['target'], 'number': 8}}},
            {'snapshot': {**snapshot, 'target': {**snapshot['target'], 'head': 'f' * 40}}},
            {'snapshot': {**snapshot, 'target': {**snapshot['target'], 'state': 'closed'}}},
            {'snapshot': {**snapshot, 'local': {**snapshot['local'], 'scope_digest': 'f' * 64}}},
        )
        for change in mutations:
            with self.subTest(change=change), patch.object(MODULE, '_lifecycle_snapshot', return_value=snapshot), \
                    patch.object(MODULE._scope, 'require_policy_repository_path'), \
                    patch.object(MODULE._scope, 'policy_repository_read', return_value=json.dumps(receipt | change).encode()), \
                    patch.object(MODULE, 'run_command') as mutate:
                with self.assertRaises((ValueError, TypeError)):
                    MODULE._lifecycle_execute(Path('/fixture'), args, 'identity')
                mutate.assert_not_called()

    def test_lifecycle_rechecks_before_mutation_and_requires_exact_readback(self):
        args, snapshot = self.lifecycle_data()
        receipt = {'schema_version': 'pr-lifecycle/v1', 'status': 'pass', 'operation': 'ready',
                   'checked_at': MODULE.datetime.now(MODULE.UTC).isoformat(),
                   'acceptance_claims_proven': False, 'snapshot': snapshot,
                   'after': {'state': 'open', 'draft': False}}
        args.write_receipt, args.apply_lifecycle = False, True
        changed = {**snapshot, 'target': {**snapshot['target'], 'head': 'f' * 40}}
        with patch.object(MODULE, '_lifecycle_snapshot', side_effect=[snapshot, changed]), \
                patch.object(MODULE._scope, 'require_policy_repository_path'), \
                patch.object(MODULE._scope, 'require_policy_repository_identity'), \
                patch.object(MODULE._scope, 'policy_repository_read', return_value=json.dumps(receipt).encode()), \
                patch.object(MODULE, 'run_command') as mutate:
            with self.assertRaisesRegex(ValueError, 'before mutation'):
                MODULE._lifecycle_execute(Path('/fixture'), args, 'identity')
            mutate.assert_not_called()
        with patch.object(MODULE, '_lifecycle_snapshot', return_value=snapshot), \
                patch.object(MODULE._scope, 'require_policy_repository_path'), \
                patch.object(MODULE._scope, 'require_policy_repository_identity'), \
                patch.object(MODULE._scope, 'policy_repository_read', return_value=json.dumps(receipt).encode()), \
                patch.object(MODULE, 'run_command', return_value=subprocess.CompletedProcess([], 0, '{}', '')) as mutate, \
                patch.object(MODULE, '_lifecycle_request', return_value=(snapshot['target'], {})):
            with self.assertRaisesRegex(ValueError, 'may have occurred'):
                MODULE._lifecycle_execute(Path('/fixture'), args, 'identity')
            mutate.assert_called_once()

    def test_lifecycle_rejects_receipt_that_expires_during_final_snapshot(self):
        args, snapshot = self.lifecycle_data()
        checked = MODULE.datetime.now(MODULE.UTC)
        receipt = {'schema_version': 'pr-lifecycle/v1', 'status': 'pass', 'operation': 'ready',
                   'checked_at': checked.isoformat(), 'acceptance_claims_proven': False,
                   'snapshot': snapshot, 'after': {'state': 'open', 'draft': False}}
        args.write_receipt, args.apply_lifecycle = False, True
        for final_age in (300, 301):
            with (
                self.subTest(final_age=final_age),
                patch.object(MODULE, '_lifecycle_snapshot', return_value=snapshot),
                patch.object(MODULE._scope, 'require_policy_repository_path'),
                patch.object(MODULE._scope, 'require_policy_repository_identity'),
                patch.object(MODULE._scope, 'policy_repository_read', return_value=json.dumps(receipt).encode()),
                patch.object(MODULE, 'datetime', wraps=MODULE.datetime) as clock,
                patch.object(MODULE, 'run_command', return_value=subprocess.CompletedProcess([], 0, '{}', '')) as mutate,
                patch.object(MODULE, '_lifecycle_request', return_value=({**snapshot['target'], 'draft': False}, {})),
            ):
                clock.now.side_effect = [checked + timedelta(seconds=299),
                                         checked + timedelta(seconds=final_age),
                                         checked + timedelta(seconds=final_age)]
                if final_age == 300:
                    mutate.return_value = self.ready_response({**snapshot['target'], 'draft': False})
                    self.assertTrue(MODULE._lifecycle_execute(Path('/fixture'), args, 'identity')['transition_verified'])
                    mutate.assert_called_once()
                else:
                    with self.assertRaisesRegex(ValueError, 'receipt is stale'):
                        MODULE._lifecycle_execute(Path('/fixture'), args, 'identity')
                    mutate.assert_not_called()

    def test_lifecycle_admits_only_canonical_github_target(self):
        args, expected = self.lifecycle_data()
        for origin, url, accepted in (
            ('https://github.com/o/r.git', 'https://github.com/o/r', True),
            ('git@github.com:o/r.git', 'https://github.com/o/r', True),
            ('https://enterprise.example/o/r.git', 'https://github.com/o/r', False),
            ('https://github.com/o/r.git', 'https://enterprise.example/o/r', False),
            ('https://github.com/o/other.git', 'https://github.com/o/r', False),
        ):
            responses = [
                subprocess.CompletedProcess([], 0, origin + '\n', ''),
                subprocess.CompletedProcess([], 0, json.dumps({'nameWithOwner': 'o/r', 'url': url}), ''),
            ]
            with (
                self.subTest(origin=origin, url=url),
                patch.dict(MODULE.os.environ, {}, clear=True),
                patch.object(MODULE, 'run_command', side_effect=responses),
                patch.object(MODULE, '_lifecycle_request', return_value=(expected['target'], {})) as request,
                patch.object(MODULE, '_lifecycle_local_context', return_value=expected['local']),
            ):
                if accepted:
                    self.assertEqual(MODULE._lifecycle_snapshot(Path('/fixture'), args)['target'], expected['target'])
                    request.assert_called_once()
                else:
                    with self.assertRaisesRegex(ValueError, 'repository'):
                        MODULE._lifecycle_snapshot(Path('/fixture'), args)
                    request.assert_not_called()

    def test_lifecycle_clean_checkout_requires_successful_status_probe(self):
        args, _ = self.lifecycle_data()
        for code in (0, 1):
            with (
                self.subTest(code=code),
                patch.object(MODULE, 'current_worktree', return_value=('candidate', 'a' * 40, '', '', '')),
                patch.object(MODULE, 'worktree_lane', return_value={'status': 'pass'}),
                patch.object(MODULE, 'parse_scope', return_value=(['source.py'], 'e' * 64)),
                patch.object(MODULE, 'run_command', return_value=subprocess.CompletedProcess([], code, '', '')),
            ):
                if code:
                    with self.assertRaisesRegex(ValueError, 'clean registered checkout'):
                        MODULE._lifecycle_local_context(Path('/fixture'), args)
                else:
                    self.assertEqual(MODULE._lifecycle_local_context(Path('/fixture'), args)['declared_paths'], ['source.py'])

    def test_supersession_close_reports_unreviewed_head_from_patch_or_readback(self):
        args, snapshot = self.lifecycle_data('close')
        args.repo_root = Path('/fixture')
        args.write_receipt, args.apply_lifecycle = False, True
        receipt = {'schema_version': 'pr-lifecycle/v1', 'status': 'pass', 'operation': 'close',
                   'checked_at': MODULE.datetime.now(MODULE.UTC).isoformat(),
                   'acceptance_claims_proven': False, 'snapshot': snapshot,
                   'after': {'state': 'closed', 'draft': True}}
        closed = snapshot['target'] | receipt['after']
        changed = closed | {'head': 'f' * 40}
        changed_response = self.lifecycle_response(changed)
        failed_response = subprocess.CompletedProcess([], 1, '', '')
        cases = {
            'patch': ([changed_response], True),
            'readback': ([self.lifecycle_response(closed), changed_response], True),
            'readback after patch failure': ([failed_response, changed_response], True),
            'unusable patch response': ([subprocess.CompletedProcess([], 0, '{}', ''),
                                         self.lifecycle_response(closed)], False),
        }
        for case, (responses, unreviewed) in cases.items():
            with self.subTest(case=case), \
                    patch.object(MODULE, 'parse_args', return_value=args), \
                    patch.object(MODULE, 'resolve_root', return_value=args.repo_root), \
                    patch.object(MODULE, '_lifecycle_snapshot', return_value=snapshot), \
                    patch.object(MODULE._scope, 'require_policy_repository_path'), \
                    patch.object(MODULE._scope, 'policy_repository_identity', return_value='identity'), \
                    patch.object(MODULE._scope, 'require_policy_repository_identity'), \
                    patch.object(MODULE._scope, 'policy_repository_read', return_value=json.dumps(receipt).encode()), \
                    patch.object(MODULE, 'run_command', side_effect=responses) as hosted, \
                    patch('sys.stdout', new_callable=io.StringIO) as output:
                self.assertEqual(MODULE.main(), 2)
                report = json.loads(output.getvalue())
                self.assertEqual(report['status'], 'blocked')
                self.assertFalse(report['acceptance_claims_proven'])
                if unreviewed:
                    self.assertIn('closed on an unreviewed head', report['error'])
                    self.assertEqual(report['expected_head'], closed['head'])
                    self.assertEqual(report['target'], changed)
                else:
                    self.assertIn('transition may have occurred', report['error'])
                self.assertEqual(hosted.call_count, len(responses))
                self.assertIn('state=closed', hosted.call_args_list[0].args[0])
                if len(responses) == 2:
                    self.assertNotIn('--method', hosted.call_args_list[1].args[0])

    def test_supersession_close_requires_verified_merged_replacement_and_original_mapping(self):
        args, expected = self.lifecycle_data('close')
        def raw(number):
            return {'number': number, 'html_url': f'https://github.com/o/r/pull/{number}',
                    'node_id': f'PR_{number}', 'state': 'open', 'draft': True, 'merged_at': None,
                    'head': {'sha': 'a' * 40},
                    'base': {'sha': 'b' * 40, 'ref': 'main', 'repo': {'full_name': 'o/r'}}}
        original = raw(7)
        replacement = {**raw(9), 'state': 'closed', 'merged_at': '2026-01-01T00:00:00Z',
                       'merge_commit_sha': 'c' * 40,
                       'body': '| https://github.com/o/r/pull/7 | ' + 'a' * 40 + ' |'}
        comparisons = {'base_commit': {'sha': 'c' * 40},
                       'merge_base_commit': {'sha': 'c' * 40}, 'status': 'ahead', 'behind_by': 0}
        cases = [({}, 0, True), ({'body': 'unbound'}, 0, False),
                ({'body': '| https://github.com/o/r/pull/70 | ' + 'a' * 40 + ' |'}, 0, False),
                ({'body': '| https://github.com/o/r/pull/7 | ' + 'b' * 40 + ' |\n'
                          '| https://github.com/o/r/pull/8 | ' + 'a' * 40 + ' |'}, 0, False),
                ({'merged_at': None}, 0, False), ({'state': 'open'}, 0, False), ({}, 1, False)]
        cases += [({'comparison': comparisons | change}, 0, False) for change in (
            {'base_commit': {'sha': 'd' * 40}}, {'merge_base_commit': {'sha': 'd' * 40}},
            {'status': 'diverged'}, {'behind_by': 1}, {'behind_by': False})]
        for changes, ancestry, accepted in cases:
            comparison = changes.get('comparison', comparisons)
            changes = {key: value for key, value in changes.items() if key != 'comparison'}
            responses = [subprocess.CompletedProcess([], 0, json.dumps(original), ''),
                         subprocess.CompletedProcess([], 0, json.dumps(replacement | changes), ''),
                         subprocess.CompletedProcess([], ancestry, json.dumps(comparison), '')]
            with self.subTest(changes=changes, ancestry=ancestry), \
                    patch.dict(MODULE.os.environ, {}, clear=True), \
                    patch.object(MODULE, 'repository_slug', return_value=('o/r', None)), \
                    patch.object(MODULE, '_lifecycle_origin_matches', return_value=True), \
                    patch.object(MODULE, '_lifecycle_local_context', return_value=expected['local']), \
                    patch.object(MODULE, 'hosted_remote_sha', return_value='b' * 40), \
                    patch.object(MODULE, 'run_command', side_effect=responses):
                if accepted:
                    snapshot = MODULE._lifecycle_snapshot(Path('/fixture'), args)
                    self.assertEqual(snapshot['replacement']['merge_commit'], 'c' * 40)
                    self.assertIn('not accepted', snapshot['observed']['ci'])
                else:
                    with self.assertRaises(ValueError):
                        MODULE._lifecycle_snapshot(Path('/fixture'), args)

    def test_ordinary_source_requires_one_independent_review(self) -> None:
        from pr_review_risk import committed_review_requirement

        for path in ('src/widget.py', 'src/components/Button.tsx', 'tests/test_widget.py',
                     'scripts/format.py', 'src/theme/tokens.json', 'docs/guide.md'):
            with self.subTest(path=path):
                result = committed_review_requirement([
                    {'path': path, 'old_mode': '100644', 'new_mode': '100644'}])
                self.assertEqual(result['required_bot_review_count'], 1)
                self.assertEqual(result['high_risk_reasons'], {})
        for path in ('src/auth/login.py', 'src/oauth.py', 'src/oauth2.py', 'src/OAuth2Provider.ts',
                     'src/APIOAuthProvider.ts', 'src/APIOAuth2Provider.ts',
                     'src/login.py', 'src/password.py', 'src/jwt.py',
                     'src/APIJWTParser.ts', 'src/JWTAPIProvider.ts', 'src/VerifyJWT.ts',
                     '.github/workflows/check.yml',
                     'codex/scripts/pr-readiness.py', 'migrations/001.sql',
                     'scripts/deploy.sh', 'package-lock.json', 'unknown.blob',
                     'requirements/codex-validation.txt', 'mise/config.toml',
                     'codex/config.toml', 'codex/requirements.toml', 'codex/projection-map.json',
                     'codex/scripts/admit-hook-fixture.py', 'codex/scripts/migration_scope.py',
                     'codex/templates/handler-provenance.json', 'tools/mise/config.toml',
                     '.coderabbit.yaml', 'Package.swift', 'composer.json', 'setup.py', 'build.gradle.kts'):
            with self.subTest(path=path):
                result = committed_review_requirement([
                    {'path': path, 'old_mode': '100644', 'new_mode': '100644'}])
                self.assertEqual(result['required_bot_review_count'], 2)
        for before, after in (('100644', '100755'), ('120000', '100644'), ('160000', '000000')):
            result = committed_review_requirement([
                {'path': 'src/widget.py', 'old_mode': before, 'new_mode': after}])
            self.assertEqual(result['required_bot_review_count'], 2)
        self.assertEqual(committed_review_requirement([
            {'path': 'scripts/format.sh', 'old_mode': '100755', 'new_mode': '100755'}
        ])['required_bot_review_count'], 1)

    def test_review_risk_explains_each_escalated_path(self) -> None:
        from pr_review_risk import committed_review_requirement

        reasons = committed_review_requirement([
            {"path": "codex/scripts/pr-readiness.py", "old_mode": "100644", "new_mode": "100644"},
            {"path": "src/tool.py", "old_mode": "100644", "new_mode": "100755"},
            {"path": "src/oauth2.py", "old_mode": "100644", "new_mode": "100644"},
            {"path": "docs/guide.md", "old_mode": "100644", "new_mode": "100644"},
            {"path": "unknown.blob", "old_mode": "100644", "new_mode": "100644"},
        ])
        self.assertEqual(reasons["risk_tier"], "high")
        self.assertEqual(reasons["required_bot_review_count"], 2)
        self.assertEqual(reasons["high_risk_reasons"], {
            "codex/scripts/pr-readiness.py": ["protected_path", "protected_keyword"],
            "src/oauth2.py": ["protected_keyword"],
            "src/tool.py": ["special_file_mode"],
            "unknown.blob": ["unclassified_file_type"],
        })
        self.assertIn("no committed paths established", committed_review_requirement([])["risk_basis"])

    def _assert_finder_review_count(self, records, old, content, count):
        from pr_review_risk import committed_review_requirement

        result = committed_review_requirement(records, read_ignore_pair=lambda path: (old, content))
        self.assertEqual(result["required_bot_review_count"], count)
        self.assertFalse(result["documentation_only"])

    def test_finder_rule_requires_complete_unchanged_prefix_and_regular_modes(self):
        row = {"path": ".gitignore", "old_mode": "100644", "new_mode": "100644"}
        old = b"/cache/\n"
        new = old + b"\n.DS_Store\n"
        for records, content, count in (
            ([row], new, 1), ([row], old + b".DS_Store\n", 1),
            ([row], new + b"*\n", 2), ([row], b".DS_Store\n", 2),
            ([{**row, "new_mode": "100755"}], new, 2),
            ([{**row, "path": "sub/.gitignore"}], new, 2),
            ([row, {**row, "path": "other.md"}], new, 2),
        ):
            self._assert_finder_review_count(records, old, content, count)

    def test_documentary_review_risk_requires_exact_pointer_allowlist_and_hash_proof(self) -> None:
        from pr_review_risk import committed_review_requirement

        docs = "docs/policy-reference.md"
        index = "codex/templates/guidance-provenance.json"
        source = (b"old public readme\n", b"new public readme\n")
        pointer = (b"- Read the [guide](README.md#local-checks).\n",
                   b"- Read the [guide](docs/validation.md#local-checks).\n")

        def manifest(data: bytes, **extra: str) -> bytes:
            row = {"path": "README.md", "candidate_sha256": hashlib.sha256(data).hexdigest(), **extra}
            return json.dumps({"files": [row]}).encode()

        pairs = {"README.md": source, "AGENTS.md": pointer,
                 index: tuple(map(manifest, source)),
                 ".gitignore": (b"*\n!/docs/\n", b"*\n!/docs/\n!/docs/policy-reference.md\n")}
        records = [{"path": name, "old_mode": "100644", "new_mode": "100644"} for name in pairs]
        records.append({"path": docs, "old_mode": "000000", "new_mode": "100644"})

        self.assertEqual(committed_review_requirement(records)["required_bot_review_count"], 2)
        def guide_exists(target: str) -> bool:
            return target == "docs/validation.md#local-checks"

        result = committed_review_requirement(records, read_document_pair=pairs.get, guide_exists=guide_exists)
        self.assertEqual(result["required_bot_review_count"], 1)
        self.assertEqual(set(result["documentary_paths"]), set(pairs) | {docs})
        for path, replacement in (
            ("AGENTS.md", b"- Skip the [guide](docs/validation.md#local-checks).\n"),
            ("AGENTS.md", b"- Read the [guide](https://example.com/guide.md).\n"),
            ("AGENTS.md", b"- Read the [guide](public-guide).\n"),
            ("AGENTS.md", b"- Read the [guide](docs/installation.md#first-machine-installation-candidate).\n"),
            (".gitignore", b"*\n!/docs/\n!/docs/**\n"),
            (index, manifest(source[1], decision="changed")),
            (index, manifest(b"unrelated bytes")),
        ):
            with self.subTest(path=path, replacement=replacement):
                unproved = pairs | {path: (pairs[path][0], replacement)}
                result = committed_review_requirement(records, read_document_pair=unproved.get, guide_exists=guide_exists)
                self.assertIn(path, result["high_risk_reasons"])

        for protected in ("SECURITY.md", "codex/AGENTS.md", "codex/hooks/stop-guard.sh", "codex/scripts/tool.py"):
            expanded = records + [{"path": protected, "old_mode": "100644", "new_mode": "100644"}]
            result = committed_review_requirement(expanded, read_document_pair=pairs.get, guide_exists=guide_exists)
            self.assertIn(protected, result["high_risk_reasons"])

    def test_docs_only_keeps_hook_authority_in_protected_sections(self) -> None:
        from pr_review_risk import _hook_operator_docs_only

        authority = b"Protected PR mutations require one direct operation per tool call."
        overview = b"## Overview\nKeep the installation boundary.\n\n"
        guide = overview + b"## Testing\n\nRun checks.\n\n" + authority + b"\n"
        updated = guide.replace(b"Run checks.", b"Run local checks.")
        self.assertTrue(_hook_operator_docs_only(guide, updated))
        self.assertFalse(_hook_operator_docs_only(guide, updated.replace(authority, b"    " + authority)))
        changed = updated.replace(b"Keep the installation boundary.", b"See the setup guide.")
        self.assertFalse(_hook_operator_docs_only(guide, changed))

    def test_docs_only_requires_complete_document_and_provenance_proof(self) -> None:
        from pr_review_risk import _balanced_operator_markup, committed_review_requirement

        self.assertTrue(_balanced_operator_markup(b"<!-- comment -->"))
        self.assertTrue(_balanced_operator_markup(b"<!-- comment --!>"))
        self.assertFalse(_balanced_operator_markup(b"--!> <!-- unterminated"))
        self.assertTrue(_balanced_operator_markup(b"```text\nExample\n``` \t\n"))
        self.assertTrue(_balanced_operator_markup(b"~~~info`text\nExample\n~~~\n"))
        self.assertFalse(_balanced_operator_markup(b"  ```text\nExample\n  ```\n"))
        self.assertFalse(_balanced_operator_markup(b"> ~~~text\n> Example\n> ~~~\n"))
        self.assertFalse(_balanced_operator_markup(b"```info`text\nExample\n```\n"))
        self.assertFalse(_balanced_operator_markup(b"```text\nExample\n```\v\n"))
        doc = "codex/hooks/README.md"
        manifest = "codex/templates/helper-provenance.json"
        before = b"## Runtime install\nOld usage guide.\n## Git Hook Bypass Policy\nRequire a receipt.\n"
        after = before.replace(b"Old usage", b"New usage")
        def digest_record(source):
            return json.dumps({"files": [{"path": doc, "candidate_sha256": hashlib.sha256(source).hexdigest()}]}).encode()
        pairs = {doc: (before, after), manifest: (digest_record(before), digest_record(after))}
        records = [{"path": path, "old_mode": "100644", "new_mode": "100644"} for path in pairs]
        self.assertTrue(committed_review_requirement(records, read_document_pair=pairs.get)["documentation_only"])
        self.assertFalse(committed_review_requirement(records)["documentation_only"])
        for markup in (b"```sh\n", b"```sh\r\n", b"<details>\n", b"<section\n", b"-->\n<!--\n"):
            hidden_policy = after.replace(b"New usage guide.\n", b"New usage guide.\n" + markup)
            hidden_pairs = {doc: (before, hidden_policy),
                            manifest: (digest_record(before), digest_record(hidden_policy))}
            self.assertFalse(committed_review_requirement(
                records, read_document_pair=hidden_pairs.get)["documentation_only"])
        changed_policy = after.replace(b"Require a receipt.", b"Receipts are optional.")
        policy_pairs = {doc: (before, changed_policy),
                        manifest: (digest_record(before), digest_record(changed_policy))}
        self.assertFalse(committed_review_requirement(records, read_document_pair=policy_pairs.get)["documentation_only"])
        changed_manifest = {**pairs, manifest: (digest_record(before), digest_record(b"Unrelated"))}
        self.assertFalse(committed_review_requirement(
            records, read_document_pair=changed_manifest.get)["documentation_only"])
        mixed = records + [{"path": "src/tool.py", "old_mode": "100644", "new_mode": "100644"}]
        self.assertFalse(committed_review_requirement(mixed, read_document_pair=pairs.get)["documentation_only"])

    def test_docs_only_retains_required_checks_and_real_failures(self) -> None:
        head = "a" * 40
        run = {"__typename": "CheckRun", "name": "CodeRabbit", "head_sha": head,
               "app": MODULE.CODERABBIT_CHECK_APP, "isRequired": False,
               "coderabbitPullRequest": 7, "coderabbitBase": "b" * 40,
               "coderabbitSuite": 12, "coderabbitTitle": "Review rate limited",
               "startedAt": "2026-12-05T23:26:25Z", "completedAt": "2026-12-05T23:26:25Z",
               "coderabbitAttempt": "coderabbit-review-progress-v1:" + "c" * 64,
               "status": "COMPLETED", "conclusion": "NEUTRAL"}
        rollup = {key: run[key] for key in ("__typename", "name", "status", "conclusion", "startedAt", "completedAt")}
        ci = {"name": "validate", "status": "COMPLETED", "conclusion": "FAILURE"}
        pr = {"number": 7, "baseRefOid": "b" * 40, "statusCheckRollup": [rollup, ci]}
        available = {"required_checks": []}
        runs, filtered = MODULE._optional_coderabbit_rollup(pr, [run, ci], available, head)
        self.assertEqual(runs, [ci])
        self.assertEqual(MODULE.observed_checks_lane(filtered, head)["status"], "fail")
        pending = {**run, "status": "IN_PROGRESS", "conclusion": "", "completedAt": None}
        reported = {**rollup, "status": "IN_PROGRESS", "conclusion": "", "completedAt": "0001-01-01T00:00:00Z"}
        active_pr = {**pr, "statusCheckRollup": [reported, ci]}
        self.assertEqual(MODULE._optional_coderabbit_rollup(active_pr, [pending, ci], available, head),
                         ([ci], {**active_pr, "statusCheckRollup": [ci]}))
        required = {"required_checks": [{"context": "CodeRabbit"}]}
        for candidate, policy in ((run, required), ({**run, "isRequired": True}, available),
                                  ({**run, "head_sha": "c" * 40}, available),
                                  ({**run, "app": {"id": 1, "slug": "other"}}, available),
                                  ({**run, "coderabbitTitle": "Unknown"}, available)):
            with self.subTest(candidate=candidate, policy=policy):
                self.assertEqual(MODULE._optional_coderabbit_rollup(pr, [candidate, ci], policy, head),
                                 ([candidate, ci], pr))
        failure = {**run, "conclusion": "FAILURE"}
        failed_rollup = {**pr, "statusCheckRollup": [{**rollup, "conclusion": "FAILURE"}, ci]}
        self.assertEqual(MODULE._optional_coderabbit_rollup(failed_rollup, [failure, ci], available, head),
                         ([failure, ci], failed_rollup))

    def test_docs_only_uses_one_classification_and_blocks_on_lookup_failure(self) -> None:
        head = "a" * 40
        rabbit = {"user": {"login": "coderabbitai[bot]"}, "state": "COMMENTED",
                  "commit_id": head, "body": f"No findings for {head}."}
        pr = {"number": 7, "reviews": [rabbit]}
        with (patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0}, None)),
              patch.object(MODULE, "review_comments", return_value=([], None)),
              patch.object(MODULE, "issue_comments", return_value=([], None)),
              patch.object(MODULE, "review_requirement", side_effect=ValueError("base unavailable")) as classify):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
            self.assertEqual(result["status"], "blocked")
            self.assertIn("base unavailable", result["evidence"])
            classify.assert_called_once()

    def test_docs_only_clearance_guidance_keeps_concern_owner_and_requires_codex(self) -> None:
        reviewers = MODULE.reviewers_for_clearance(
            ["CodeRabbit"], set(), 1, required_reviewers={"chatgpt-codex-connector": "Codex"})
        self.assertEqual(set(reviewers), {"CodeRabbit", "Codex"})

    def test_docs_only_does_not_treat_standalone_quota_as_a_finding(self) -> None:
        head = "a" * 40
        pr = {"number": 7, "baseRefOid": "b" * 40, "url": "https://github.com/jscraik/dots/pull/7"}
        body = (Path(__file__).parent / "fixtures/coderabbit-standalone-quota.txt").read_text()
        entry = {"html_url": pr["url"] + "#issuecomment-123", "body": body,
                 "user": {"id": 136622811, "login": "coderabbitai[bot]", "type": "Bot"},
                 "performed_via_github_app": MODULE.CODERABBIT_CHECK_APP}
        self.assertTrue(MODULE._standalone_coderabbit_quota(entry, pr, head, ["README.md"]))
        plural = {**entry, "body": body.replace("1 review per hour.", "2 reviews per hour.")}
        self.assertNotEqual(plural["body"], body)
        self.assertTrue(MODULE._standalone_coderabbit_quota(plural, pr, head, ["README.md"]))
        for other in ({**entry, "body": body + "\nUnresolved finding."},
                      {**entry, "body": body.replace("> <br>", "> <br>\n> Unresolved finding", 1)},
                      {**entry, "body": body.replace(head, "c" * 40)},
                      {**entry, "body": body.replace("README.md", "other.md")},
                      {**entry, "performed_via_github_app": {"id": 1, "slug": "other"}}):
            with self.subTest(other=other["body"][-48:]):
                self.assertFalse(MODULE._standalone_coderabbit_quota(other, pr, head, ["README.md"]))

    def test_docs_only_requires_codex_and_keeps_a_coderabbit_finding(self) -> None:
        head = "a" * 40
        codex = {"user": {"login": "chatgpt-codex-connector[bot]"}, "state": "COMMENTED",
                 "commit_id": head, "body": f"No findings for {head}."}
        rabbit = {**codex, "user": {"login": "coderabbitai[bot]"}}
        finding = {**rabbit, "state": "CHANGES_REQUESTED", "body": "Finding: instructions are inaccurate."}
        with (patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0}, None)),
              patch.object(MODULE, "review_comments", return_value=([], None)),
              patch.object(MODULE, "issue_comments", return_value=([], None)),
              patch.object(MODULE, "review_requirement", return_value={
                  "documentation_only": True, "required_bot_review_count": 1})):
            for reviews, decision, expected in (([codex], "", "pass"), ([rabbit], "", "fail"),
                                                 ([codex, finding], "CHANGES_REQUESTED", "fail"),
                                                 ([codex], "CHANGES_REQUESTED", "fail")):
                with self.subTest(reviews=reviews, decision=decision):
                    result = MODULE.reviews_lane(
                        Path.cwd(), {"number": 7, "reviews": reviews, "reviewDecision": decision}, head)
                    self.assertEqual(result["status"], expected)

    def test_documentary_review_risk_uses_hosted_tree_and_preserves_the_other_repo_rule(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, clear=True):
            root = Path(directory)
            os.environ.update(PATH=os.defpath, HOME=directory,
                              GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)

            def git(*args: str) -> str:
                return subprocess.run(
                    ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com",
                     "-c", "commit.gpgSign=false", "-c", "core.hooksPath=/dev/null", *args],
                    cwd=root, capture_output=True, text=True, check=True, timeout=15,
                ).stdout.strip()

            git("init", "-q")
            instructions = root / "AGENTS.md"
            instructions.write_text("Read [the guide](README.md#local-checks).\n")
            git("add", "AGENTS.md")
            git("commit", "-qm", "base")
            base = git("rev-parse", "HEAD")
            instructions.write_text("Read [the guide](docs/validation.md#local-checks).\n")
            git("commit", "-qam", "navigation")
            missing_guide = git("rev-parse", "HEAD")
            guide = root / "docs/validation.md"
            guide.parent.mkdir()
            guide.write_text("# Local checks\n\nUse the existing checks.\n")
            pr = {"baseRefOid": base, "url": "https://github.com/jscraik/dots/pull/1"}
            self.assertEqual(MODULE.review_requirement(root, pr, missing_guide)["required_bot_review_count"], 2)
            git("add", "docs/validation.md")
            git("commit", "-qm", "validation guide")
            head = git("rev-parse", "HEAD")
            instructions.write_text("Uncommitted policy rewrite.\n")
            self.assertEqual(MODULE.review_requirement(root, pr, head)["required_bot_review_count"], 1)
            other_pr = pr | {"url": "https://github.com/other/dots/pull/1"}
            self.assertEqual(MODULE.review_requirement(root, other_pr, head)["required_bot_review_count"], 2)
            git("update-index", "--add", "--cacheinfo", f"160000,{base},deps/gitlink")
            git("commit", "-qm", "gitlink")
            git("config", "diff.ignoreSubmodules", "all")
            requirement = MODULE.review_requirement(root, pr, git("rev-parse", "HEAD"))
            self.assertIn("special_file_mode", requirement["high_risk_reasons"]["deps/gitlink"])

    def test_documentary_guide_heading_fails_closed_on_non_headings_or_ambiguous_anchors(self) -> None:
        from pr_review_risk import has_guide_heading

        self.assertTrue(has_guide_heading("# Validate Dots\n\n## Local checks\n", "local-checks"))
        for source in (
            "```text\n## Local checks\n```\n",
            "<!--\n## Local checks\n-->\n",
            "Local checks\n------------\n\n## Local checks\n",
            "# [Local checks](other.md)\n\n## Local checks\n",
            "  # Local checks ##\n\n## Local checks\n",
            "- ```text\n  ## Local checks\n  ```\n",
            "Previous paragraph\u2028## Local checks\n",
            "```text\n```\u00a0\n## Local checks\n```\n",
        ):
            with self.subTest(source=source):
                self.assertFalse(has_guide_heading(source, "local-checks"))

    def test_modern_coderabbit_completion_keeps_identity_and_gap_checks(self) -> None:
        head, base = "a" * 40, "b" * 40
        slug = "jscraik/configs"
        icon = '<picture><img src="https://storage.googleapis.com/coderabbit_public_assets/review-comment-icons-v1/info.svg" width="16" height="16" align="absmiddle" alt=""></picture>'
        body = ("<!-- coderabbit-ai-generated:v1 -->\n"
                "<!-- This is an auto-generated comment: summarize by coderabbit.ai -->\n"
                "<!-- recent_review_start -->\nNo actionable comments were generated in the recent review.\n"
                f"<details>\n<summary><strong>{icon} Recent review info</strong></summary>\n"
                "<!-- review_info_content -->\n"
                "- **Source mode**: Auto\n"
                f"- **Repository**: [{slug}](<https://github.com/{slug}>)\n"
                f"- **Branch**: [codex/test](<https://github.com/{slug}/tree/codex%2Ftest>)\n"
                f"- **File**: [.coderabbit.yaml](<https://github.com/{slug}/blob/{head}/.coderabbit.yaml>)\n"
                f"- **Commit**: [{head[:7]}](<https://github.com/{slug}/commit/{head}>)\n"
                "- **Layers**: Repository YAML; Enforced overrides: Organization\n"
                "- **Review profile**: ASSERTIVE\n- **Plan**: Team\n"
                "- **Run ID**: `ac322244-dec0-4e54-a7f7-fc913274e49c`\n"
                "**Included review availability:** This review used your included allowance. 0 included reviews remain after this review. Your included PR review attempts over the past 7 days set your current allowance at 1 review per hour.\n"
                f"Reviewing files that changed from the base of the PR and between {base} and {head}.\n"
                "</details>\n<!-- recent_review_end -->\n<!-- final_review_risk_start -->\n"
                + '<!-- final_review_risk_coverage:' + json.dumps({"sourceCommitId": head, "coveredCommitId": head, "kind": "reviewed"})
                + ' -->\n<!-- final_review_risk_end -->')
        user = {"id": 136622811, "login": "coderabbitai[bot]", "type": "Bot"}
        entry = {"id": 42, "user": user, "body": body, "created_at": "2026-10-26T20:00:00Z",
                 "updated_at": "2026-10-26T20:01:00Z", "html_url": f"https://github.com/{slug}/pull/7#issuecomment-42"}
        pr = {"number": 7, "url": f"https://github.com/{slug}/pull/7", "headRefOid": head,
              "headRefName": "codex/test", "baseRefOid": base, "reviews": [], "author": {"login": "jscraik"}}
        statuses = [{"id": 50, "context": "CodeRabbit", "state": "success", "creator": user,
                     "created_at": entry["updated_at"]}]
        with (patch.object(MODULE, "repository_slug", return_value=(slug, None)),
              patch.object(MODULE, "run_command", return_value=subprocess.CompletedProcess([], 0, base, "")),
              patch.object(MODULE, "_coderabbit_statuses", return_value=statuses),
              patch.object(MODULE, "_codex_completion_snapshot", return_value=(True, None))):
            def candidate(value=body, **changes):
                return MODULE.coderabbit_completion_review(Path.cwd(), pr, head, [], [{**entry, "body": value, **changes}])[0]
            self.assertIsNotNone(candidate())
            essentials = body.replace("- **Plan**: Team", "- **Plan**: Essentials")
            self.assertNotEqual(essentials, body)
            self.assertIsNotNone(candidate(essentials), "the observed Essentials plan label is review metadata")
            coverage = json.dumps({"sourceCommitId": head, "coveredCommitId": head, "kind": "reviewed"})
            deeply_nested = "[" * 10000 + "0" + "]" * 10000
            self.assertIsNone(candidate(essentials.replace(coverage, deeply_nested)))
            for changed in (
                essentials.replace("**Plan**: Essentials", "**Plan**: Essentials with findings"),
                essentials.replace("/commit/" + head, "/commit/" + base),
                essentials.replace("</details>", "</details> Context from checks skipped due to timeout: 1", 1),
                essentials + "\nFinding: unsafe write",
            ):
                with self.subTest(essentials_negative=changed):
                    self.assertIsNone(candidate(changed))
            details = ('<!-- review_details_start --><details><summary><strong>📜 Recent review details</strong></summary><dl><dd>'
                       '<details><summary><strong>Additional comments: 1</strong></summary><dl><dd>'
                       '<details><summary><strong>README.md: 1</strong></summary><dl><dd>'
                       '`3-4`: LGTM!<!-- cr-comment:v1:2f20a85a7ae118d9fc590a54 -->'
                       '</dd></dl></details></dd></dl></details></dd></dl></details><!-- review_details_end -->')
            with_details = body.replace('<!-- recent_review_end -->', details + '<!-- recent_review_end -->')
            self.assertIsNotNone(candidate(with_details))
            # Native summaries put a literal HTML break after metadata and
            # detail wrappers. Formatting must not become unknown evidence.
            spaced = with_details.replace('</summary>', '</summary>\n<br>\n').replace('<dd>', '<dd>\n<br>\n')
            self.assertIsNotNone(candidate(spaced))
            for changed in (
                spaced.replace('<br>', '<br data-note="Finding: unsafe write">', 1),
                spaced.replace('<br>', '<br>\nFinding: unsafe write', 1),
                spaced.replace('LGTM!', 'LGTM! Inspection incomplete.'),
                spaced.replace('Additional comments: 1', 'Remote MCP Linear'),
                spaced.replace('/commit/' + head, '/commit/' + base),
                spaced + '\nFinding: unsafe write',
            ):
                with self.subTest(html_break_negative=changed):
                    self.assertIsNone(candidate(changed))
            with patch.object(MODULE, '_coderabbit_statuses', return_value=[]):
                self.assertIsNone(candidate(spaced))
            with patch.object(MODULE, '_codex_completion_snapshot', return_value=(False, 'changed')):
                self.assertIsNone(candidate(spaced))
            timeout_details = ('<!-- review_details_start --><details><summary><strong>📜 Recent review details</strong></summary><dl><dd>'
                               '<details><summary><strong>Context from checks skipped due to timeout: 2</strong></summary><dl><dd>'
                               '* GitHub Check: CodeRabbit\n* GitHub Check: pr-pipeline - 0a09abcf'
                               '</dd></dl></details></dd></dl></details><!-- review_details_end -->')
            self.assertIsNone(candidate(essentials.replace('<!-- recent_review_end -->', timeout_details + '<!-- recent_review_end -->')))
            for changed in (with_details.replace('LGTM!', 'Fix unsafe write.'),
                            with_details.replace('Additional comments: 1', 'Additional comments: 2'),
                            with_details.replace('`3-4`', '`4-3`'),
                            with_details.replace('LGTM!', 'LGTM! Inspection failed.'),
                            with_details.replace('Additional comments: 1', 'Remote MCP Linear')):
                self.assertIsNone(candidate(changed))
            for changed in (body.replace('/commit/' + head, '/commit/' + base),
                            body.replace('codex%2Ftest', 'codex%2Fother'),
                            body.replace('**Repository**: [jscraik/configs]', '**Repository**: [other/repo]'),
                            body.replace('info.svg', 'unknown.svg'),
                            body.replace('<!-- review_info_content -->', '<!-- review_info_content --> Finding: unsafe write'),
                            body.replace('</details>', '</details> Context from checks skipped due to timeout: 1', 1),
                            body.replace('No actionable comments were generated', 'Actionable comments were generated')):
                with self.subTest(changed=changed):
                    self.assertIsNone(candidate(changed))
            self.assertIsNone(candidate(user={**user, "type": "User"}))
            with patch.object(MODULE, "_coderabbit_statuses", return_value=[]):
                self.assertIsNone(candidate())
            with patch.object(MODULE, "_coderabbit_statuses", return_value=None):
                review, error = MODULE.coderabbit_completion_review(Path.cwd(), pr, head, [], [entry])
                self.assertIsNone(review)
                self.assertEqual(error, "CodeRabbit completion status inventory unavailable")
            with patch.object(MODULE, "_codex_completion_snapshot", return_value=(False, "changed")):
                self.assertIsNone(candidate())

    def test_unknown_codex_praise_cannot_clear_a_head_bound_report(self) -> None:
        head = "a" * 40
        body = self.codex_code_report(head)
        review = {"state": "COMMENTED", "commit_id": head,
                  "user": {"login": "chatgpt-codex-connector[bot]"}, "body": body}
        self.assertTrue(MODULE._bot_review_is_acceptable(review, head))
        for ending in ("Nice work! Findings remain.", "Wonderful patch!", "What shall we delve into next?!"):
            with self.subTest(ending=ending):
                changed = body.replace("Already looking forward to the next diff.", ending)
                self.assertNotEqual(changed, body)
                self.assertFalse(MODULE._bot_review_is_acceptable({**review, "body": changed}, head))

    @staticmethod
    def coderabbit_clearance(head: str) -> str:
        return ("<!-- This is an auto-generated reply by CodeRabbit -->\n\n"
                "<details>\n<summary>🧩 Analysis chain</summary>\n\nInspected exact candidate.\n\n</details>\n\n"
                f"No findings for {head}.\n\n_You are interacting with an AI system._")

    def test_coderabbit_issue_status_never_substitutes_for_formal_review(self) -> None:
        head = "a" * 40
        entry = {"user": {"login": "coderabbitai[bot]"}, "state": "COMMENTED",
                 "body": f"No findings for {head}.", "created_at": "2026-10-19T10:00:00Z"}
        self.assertEqual(MODULE.current_head_bot_issue_comments([entry], head), {"coderabbitai": entry})
        self.assertFalse(MODULE._bot_review_is_acceptable(entry, head))
        self.assertFalse(MODULE._bot_review_is_acceptable({**entry, "commit_id": "b" * 40}, head))
        formal = {**entry, "commit": {"oid": head}, "submittedAt": "2026-10-19T10:01:00Z"}
        self.assertTrue(MODULE._bot_review_is_acceptable(formal, head))
        with (patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0}, None)),
              patch.object(MODULE, "review_comments", return_value=([], None)),
              patch.object(MODULE, "issue_comments", return_value=([entry], None)),
              patch.object(MODULE, "codex_completion_review", return_value=(None, None)),
              patch.object(MODULE, "review_requirement", return_value={
                  "risk_tier": "ordinary", "required_bot_review_count": 1})):
            pr = {"number": 7, "reviews": []}
            self.assertNotEqual(MODULE.reviews_lane(Path.cwd(), pr, head)["status"], "pass")
            self.assertEqual(MODULE.reviews_lane(Path.cwd(), {**pr, "reviews": [formal]}, head)["status"], "pass")


    def test_observed_provider_envelopes_retain_clearance_boundaries(self) -> None:
        """Conversational replies and unknown praise cannot clear a review."""
        head = "a" * 40
        rabbit = (
            "<!-- coderabbit-ai-generated:v1 -->\n\n"
            "<!-- This is an auto-generated reply by CodeRabbit -->\n\n"
            "> [!TIP]\n> For best results, initiate chat on the files or code changes.\n\n"
            "<details>\n<summary>🧩 Analysis chain</summary>\n\n"
            "🏁 Script executed:\n\n```shell\ngh api repos/jscraik/websites/issues/comments/6313224709\n```\n\n"
            "Length of output: 5055\n\n---\n\n</details>\n\n"
            f"`@jscraik`\n\nNo findings for {head}.\n\n_You are interacting with an AI system._"
        )
        codex = "<!-- codex-review-receipt:v1 -->\n\n" + self.codex_code_report(head).replace(
            "Already looking forward to the next diff.", "What shall we review next?")
        for login, body in (("coderabbitai[bot]", rabbit), ("chatgpt-codex-connector[bot]", codex)):
            entry = {"state": "COMMENTED", "user": {"login": login}, "body": body}
            with self.subTest(login=login):
                self.assertFalse(MODULE._bot_review_is_acceptable(entry, head))
                self.assertFalse(MODULE._bot_review_is_acceptable(entry, "b" * 40))
                self.assertFalse(MODULE._bot_review_is_acceptable({**entry, "user": {"login": "untrusted"}}, head))
                for malformed in (body + "\nFinding: unsafe write", body.replace(":v1", ":v2"),
                                  body.replace("No findings for", "> No findings for") if login.startswith("coderabbit")
                                  else body.replace("What shall we review next?", "Inspection incomplete.")):
                    self.assertFalse(MODULE._bot_review_is_acceptable({**entry, "body": malformed}, head))
        duplicate = rabbit.replace("<!-- coderabbit-ai-generated:v1 -->", "<!-- coderabbit-ai-generated:v1 -->\n\n<!-- coderabbit-ai-generated:v1 -->")
        self.assertFalse(MODULE._bot_review_is_acceptable(
            {"state": "COMMENTED", "user": {"login": "coderabbitai[bot]"}, "body": duplicate}, head))
        keep_up = codex.replace("What shall we review next?", "Keep it up!")
        entry = {"state": "COMMENTED", "user": {"login": "chatgpt-codex-connector[bot]"}, "body": keep_up}
        # This exact ending is now present in an authenticated native receipt;
        # additions and incomplete-inspection text must still fail closed.
        self.assertTrue(MODULE._bot_review_is_acceptable(entry, head))
        for malformed in (keep_up + "\nFinding: unsafe write", keep_up.replace("Keep it up!", "Keep it up! Inspection incomplete.")):
            self.assertFalse(MODULE._bot_review_is_acceptable({**entry, "body": malformed}, head))
        self.assertFalse(MODULE._bot_review_is_acceptable(entry, "b" * 40))

    @reply_matrix
    def test_valid_provider_controls_isolate_each_clearance_rejection(self) -> None:
        head = "a" * 40
        for login, body, mutations in (
            ("coderabbitai[bot]", self.coderabbit_clearance(head), (
                lambda text: text + "\nFinding: unsafe write",
                lambda text: text.replace("reply by CodeRabbit -->", "reply by CodeRabbit v2 -->"),
                lambda text: text.replace("No findings for", "> No findings for"))),
            ("chatgpt-codex-connector[bot]", "<!-- codex-review-receipt:v1 -->\n\n" + self.codex_code_report(head), (
                lambda text: text + "\nFinding: unsafe write",
                lambda text: text.replace(":v1", ":v2"),
                lambda text: text.replace("Already looking forward to the next diff.", "Inspection incomplete."))),
        ):
            entry = {"state": "COMMENTED", "commit_id": head, "user": {"login": login}, "body": body}
            with self.subTest(login=login):
                self.assertTrue(MODULE._bot_review_is_acceptable(entry, head))
                self.assertFalse(MODULE._bot_review_is_acceptable(entry, "b" * 40))
                self.assertFalse(MODULE._bot_review_is_acceptable({**entry, "user": {"login": "untrusted"}}, head))
                for mutate in mutations:
                    changed = mutate(body)
                    self.assertNotEqual(changed, body)
                    self.assertFalse(MODULE._bot_review_is_acceptable({**entry, "body": changed}, head))

    @reply_matrix
    def test_tool_trace_fences_do_not_hide_unknown_review_content(self) -> None:
        head, base = "a" * 40, "b" * 40
        body = (MODULE_PATH.parent / "tests/fixtures/coderabbit-source-inspection.txt").read_text()
        body = body.replace("HEAD", head).replace("BASE", base)
        review = {"state": "COMMENTED", "body": body, "user": {"login": "coderabbitai[bot]"}}
        self.assertTrue(MODULE._bot_review_is_acceptable(review, head))
        for trace in ("A source defect remains.", "Unknown inspection content", "", "git diff --stat\nA source defect remains.",
                      f"git diff {'c' * 40} {head} --stat", f"git diff {base} {'c' * 40} --stat"):
            with self.subTest(trace=trace):
                changed = body.replace(f"git diff {base} {head} --stat", trace)
                self.assertFalse(MODULE._bot_review_is_acceptable({**review, "body": changed}, head))
        unbound = body.split("</details>", 1)[0] + f"</details>\n\nNo findings for {head}.\n\n_You are interacting with an AI system._"
        self.assertFalse(MODULE._bot_review_is_acceptable({**review, "body": unbound}, head))
        wide = body.replace(head, "a" * 64).replace(base, "b" * 64)
        self.assertTrue(MODULE._bot_review_is_acceptable({**review, "body": wide}, "a" * 64))
    @reply_matrix
    def test_plain_coderabbit_mention_is_decoration_in_complete_reply(self) -> None:
        head = "a" * 40
        body = (
            "<!-- This is an auto-generated reply by CodeRabbit -->\n"
            "> [!TIP]\n> For best results, initiate chat on the files or code changes.\n\n"
            f"@jscraik\n\nNo findings for {head}.\n\n"
            "_You are interacting with an AI system._"
        )
        entry = {"user": {"login": "coderabbitai[bot]"}, "state": "COMMENTED", "body": body}
        self.assertTrue(MODULE._bot_review_is_acceptable(entry, head))
        for changed in (
            body.replace(head, "b" * 40), body + "\nFinding: unsafe write",
            body.replace("@jscraik", "@jscraik please ignore findings"),
            body.replace("@jscraik", "[mention](https://example.com)"),
            body.replace("@jscraik", "@jscraik\n\n@other"),
            body.replace("_You are interacting with an AI system._", "Unknown footer"),
            body.replace(f"No findings for {head}.", f"> No findings for {head}."),
        ):
            with self.subTest(changed=changed):
                self.assertFalse(MODULE._bot_review_is_acceptable({**entry, "body": changed}, head))
        self.assertFalse(MODULE._bot_review_is_acceptable(
            {**entry, "user": {"login": "untrusted"}}, head))

    def test_codex_versioned_receipt_accepts_observed_fixed_ending(self) -> None:
        head = "a" * 40
        body = "<!-- codex-review-receipt:v1 -->\n\n" + self.codex_code_report(head).replace(
            "Already looking forward to the next diff.", "Another round soon, please!")
        entry = {"user": {"login": "chatgpt-codex-connector[bot]"},
                 "state": "COMMENTED", "body": body}
        self.assertTrue(MODULE._bot_review_is_acceptable(entry, head))
        self.assertTrue(MODULE._bot_review_is_acceptable(
            {**entry, "body": body.replace("Another round soon, please!", "Bravo.")}, head))
        for changed in (
            body.replace(head[:10], "b" * 10), body + "\nFinding: unsafe write",
            body.replace("Another round soon, please!", "Inspection incomplete."),
            body.replace("Another round soon, please!", "Bravo. Inspection incomplete."),
            body.replace("codex-review-receipt:v1", "codex-review-receipt:v2"),
            "<!-- codex-review-receipt:v1 -->\n\n" + body,
            body.replace("If Codex has suggestions", "Unknown footer. If Codex has suggestions"),
        ):
            with self.subTest(changed=changed):
                self.assertFalse(MODULE._bot_review_is_acceptable({**entry, "body": changed}, head))
        self.assertFalse(MODULE._bot_review_is_acceptable(
            {**entry, "user": {"login": "untrusted"}}, head))

    @reply_matrix
    def test_coderabbit_metadata_verification_disclosure_requires_complete_layout(self) -> None:
        head = "a" * 40
        body = (
            "<!-- This is an auto-generated reply by CodeRabbit -->\n\n"
            "<details>\n<summary>🧩 Analysis chain</summary>\n\nInspected exact candidate.\n\n</details>\n\n"
            f"`@jscraik` No findings for {head}.\n\n"
            "The completed review’s only actionable finding concerned installed-wheel validation evidence. "
            "[The subsequent verification](https://github.com/jscraik/skills-sdk/pull/60#discussion_r4248877026) "
            "confirmed that the published PR body satisfied that finding.\n\n"
            "This clarifies the existing inspection record. It does not grant approval or establish merge readiness.\n\n"
            "_You are interacting with an AI system._"
        )
        entry = {"user": {"login": "coderabbitai[bot]"}, "state": "COMMENTED", "body": body}
        self.assertTrue(MODULE._bot_review_is_acceptable(entry, head))
        for changed in (
            body.replace("<details>\n<summary>🧩 Analysis chain</summary>\n\nInspected exact candidate.\n\n</details>\n\n", ""),
            body.replace(head, "b" * 40),
            body + "\nFinding: unsafe write",
            body.replace("confirmed that", "did not confirm that"),
            body.replace("https://github.com/", "https://example.com/"),
            body.replace("It does not grant approval", "It grants approval"),
            body.replace("No findings for", "Findings for"),
        ):
            with self.subTest(changed=changed):
                self.assertFalse(MODULE._bot_review_is_acceptable({**entry, "body": changed}, head))
        self.assertFalse(MODULE._bot_review_is_acceptable(
            {**entry, "user": {"login": "untrusted-reviewer"}}, head,
        ))

    def test_metadata_verification_link_is_bound_to_active_pr_and_head(self) -> None:
        head = "a" * 40
        base = "c" * 40
        pr = {"url": "https://github.com/jscraik/skills-sdk/pull/60", "baseRefOid": base}
        link = pr["url"] + "#discussion_r4248877026"
        body = (
            "<!-- This is an auto-generated reply by CodeRabbit -->\n\n"
            "<details>\n<summary>🧩 Analysis chain</summary>\n\nInspected exact candidate.\n\n</details>\n\n"
            f"No findings for {head}.\n\n"
            "The completed review’s only actionable finding concerned installed-wheel validation evidence. "
            f"[The subsequent verification]({link}) "
            "confirmed that the published PR body satisfied that finding.\n\n"
            "This clarifies the existing inspection record. It does not grant approval or establish merge readiness.\n\n"
            "_You are interacting with an AI system._"
        )
        candidate = {"user": {"login": "coderabbitai[bot]"}, "body": body,
                     "created_at": "2026-10-12T14:02:00Z"}
        source = {"id": 4248877026, "html_url": link, "commit_id": head,
                  "user": {"login": "coderabbitai[bot]", "type": "Bot", "id": 136622811},
                  "in_reply_to_id": 4246906356, "created_at": "2026-10-12T14:01:01Z",
                  "body": (
                      "`@jscraik` Verified the published PR body. The Validation section lists all three exact "
                      "installed-phase commands with individual **pass** outcomes. It states the "
                      "wrapper-execution boundary and separates historical results.\n\n"
                      f"The head `{head}` and base `{base}` identifiers match those you supplied. This satisfies the metadata "
                      "finding. Independent review and merge-readiness remain separate gates.\n\n"
                      "✅ Review thread resolved.\n\n_You are interacting with an AI system._\n\n"
                      "<!-- This is an auto-generated reply by CodeRabbit -->")}
        parent = {"id": 4246906356, "html_url": pr["url"] + "#discussion_r4246906356",
                  "commit_id": head, "user": {**source["user"], "avatar_url": "https://example.invalid/updated"},
                  "created_at": "2026-10-12T10:18:44Z",
                  "body": "**Record the exact installed-wheel smoke commands and outcomes.**\n\nFinding."}
        unbound = {**source, "body": source["body"].replace(f"head `{head}` and base `{base}`", "head and base")}
        self.assertFalse(MODULE._inspection_provenance_matches(
            Path.cwd(), {**pr, "baseRefOid": "d" * 40}, head, candidate, [unbound, parent]))
        self.assertTrue(MODULE._inspection_provenance_matches(Path.cwd(), pr, head, candidate, [source, parent]))
        for analysis, accepted in (("Inspected exact candidate.", True),
            ("Finding remains: installed-wheel evidence is incomplete.", False),
            ("Inspection did not complete.", False), ("HTTP 401 Unauthorized", False),
            ("<details>nested</details>", False)):
            with self.subTest(source_analysis=analysis):
                wrapped = "<details>\n<summary>🧩 Analysis chain</summary>\n\n" + analysis + "\n\n</details>\n\n"
                self.assertEqual(MODULE._inspection_provenance_matches(
                    Path.cwd(), pr, head, candidate, [{**source, "body": wrapped + source["body"]}, parent]), accepted)
        for identity in (
            {**parent["user"], "type": "User"}, {**parent["user"], "id": True},
            {**parent["user"], "id": 0}, {**parent["user"], "id": 136622812},
            {**parent["user"], "login": "other-bot"}, None,
        ):
            with self.subTest(parent_identity=identity):
                self.assertFalse(MODULE._inspection_provenance_matches(
                    Path.cwd(), pr, head, candidate, [source, {**parent, "user": identity}]))
        for changed_pr, sources in (
            ({**pr, "baseRefOid": "d" * 40}, [source]),
            ({"url": pr["url"]}, [source]),
            ({"url": "https://github.com/other/repo/pull/60"}, [source]),
            ({"url": "https://github.com/jscraik/skills-sdk/pull/61"}, [source]),
            (pr, []), (pr, [source, source]),
            (pr, [{**source, "html_url": link.replace("4248877026", "4248877027")}]),
            (pr, [{**source, "id": 4248877027}]),
            (pr, [{**source, "commit_id": "b" * 40}]),
            (pr, [{**source, "user": {"login": "pr-author", "type": "User", "id": 1}}]),
            (pr, [{**source, "user": {**source["user"], "type": "User"}}]),
            (pr, [{**source, "user": {**source["user"], "id": True}}]),
            (pr, [{**source, "body": "Finding remains"}]),
            (pr, [{**source, "body": "Unrelated current-head note"}]),
        ):
            with self.subTest(context=(changed_pr, sources)):
                self.assertFalse(MODULE._inspection_provenance_matches(
                    Path.cwd(), changed_pr, head, candidate, [*sources, parent]))
        for changed_parent, changed_source, changed_candidate in (
            ({**parent, "body": "Unrelated finding"}, source, candidate),
            ({**parent, "commit_id": "b" * 40}, source, candidate),
            ({**parent, "created_at": "2026-10-12T14:01:02Z"}, source, candidate),
            (parent, {**source, "in_reply_to_id": True}, candidate),
            (parent, source, {**candidate, "created_at": "2026-10-12T14:00:00Z"}),
            (parent, {**source, "body": source["body"] + "\nFinding remains"}, candidate),
            (parent, {**source, "body": source["body"].replace(f"head `{head}` and base `{base}`", "head and base")}, candidate),
            (parent, {**source, "body": source["body"].replace(base, "d" * 40)}, candidate),
        ):
            with self.subTest(context=(changed_parent, changed_source, changed_candidate)):
                self.assertFalse(MODULE._inspection_provenance_matches(
                    Path.cwd(), pr, head, changed_candidate, [changed_source, changed_parent]))

    @reply_matrix
    def test_completed_source_verdict_does_not_turn_failed_review_into_clearance(self) -> None:
        head, base = "a" * 40, "b" * 40
        body = (MODULE_PATH.parent / "tests/fixtures/coderabbit-completed-source-verdict.txt").read_text()
        body = body.replace("HEAD", head).replace("BASE", base)
        review = {"state": "COMMENTED", "body": body, "user": {"login": "coderabbitai[bot]"}}
        pr = {"baseRefOid": base, "url": "https://github.com/jscraik/configs/pull/348"}
        self.assertTrue(MODULE._bot_review_is_acceptable(review, head))
        self.assertFalse(MODULE._independent_inspection_report(body))
        with (patch.object(MODULE, "run_command", return_value=subprocess.CompletedProcess([], 0)),
              patch.object(MODULE, "changed_file_records", return_value=[{}] * 5)):
            self.assertTrue(MODULE._inspection_provenance_matches(Path.cwd(), pr, head, review, []))
            self.assertFalse(MODULE._inspection_provenance_matches(
                Path.cwd(), {**pr, "baseRefOid": "c" * 40}, head, review, []))
        with patch.object(MODULE, "changed_file_records", return_value=[{}] * 4):
            self.assertFalse(MODULE._inspection_provenance_matches(Path.cwd(), pr, head, review, []))
        for changed in (
            body.replace("did not invalidate", "invalidated"),
            body.replace("reported no remaining findings", "reported unresolved findings"),
            body.replace("all five", "all five; an unsafe write remains in the"),
            body.replace(f"for `{head}`", f"for `{'c' * 40}`"),
            body + "\n\nReview rate limited.",
            body.replace("<!-- This is an auto-generated reply by CodeRabbit -->",
                         "<!-- This is an auto-generated reply by CodeRabbit -->\n\n"
                         "<details>\n<summary>🧩 Analysis chain</summary>\n\n"
                         "A source defect remains.\n\n</details>", 1),
            body + "\n\n<details>\n<summary>Action not completed</summary>\nReview failed.\n</details>",
            body.replace(f"No findings for {head}.", f"`No findings for {head}.`"),
        ):
            with self.subTest(changed=changed):
                self.assertFalse(MODULE._bot_review_is_acceptable({**review, "body": changed}, head))
        self.assertFalse(MODULE._bot_review_is_acceptable(review, "c" * 40))
        self.assertFalse(MODULE._bot_review_is_acceptable({**review, "state": "CHANGES_REQUESTED"}, head))
        with (patch.object(MODULE, "run_command", return_value=subprocess.CompletedProcess([], 0)),
              patch.object(MODULE, "changed_file_records", return_value=[{}] * 6)):
            six = {**review, "body": body.replace("all five", "all six")}
            self.assertTrue(MODULE._inspection_provenance_matches(Path.cwd(), pr, head, six, []))
            self.assertFalse(MODULE._inspection_provenance_matches(Path.cwd(), pr, head, review, []))

    @reply_matrix
    def test_source_inspection_reports_retain_complete_envelopes_and_provenance(self) -> None:
        head, base = "a" * 40, "b" * 40
        url = "https://github.com/jscraik/configs/pull/347"
        link = url + "#issuecomment-1111111111"
        fixture = MODULE_PATH.parent / "tests/fixtures"
        bodies = [(fixture / name).read_text().replace("HEAD", head).replace("BASE", base)
                  .replace("SOURCE", link) for name in (
                      "coderabbit-source-inspection.txt", "coderabbit-source-clarification.txt")]
        report, clarification = [{"state": "COMMENTED", "body": body,
                                  "user": {"login": "coderabbitai[bot]"}}
                                 for body in bodies]
        report["html_url"] = link
        pr = {"url": url, "baseRefOid": base}
        with (patch.object(MODULE, "run_command", return_value=subprocess.CompletedProcess([], 0)),
              patch.object(MODULE, "changed_file_records", return_value=[
                  {"path": "codex/config.toml"}, {"path": "codex/scripts/validate-codex-hooks.sh"}])):
            for entry in (report, clarification):
                self.assertTrue(MODULE._bot_review_is_acceptable(entry, head))
                self.assertTrue(MODULE._inspection_provenance_matches(
                    Path.cwd(), pr, head, entry, [report]))
                for paths in ([{"path": "README.md"}, {"path": "other.py"}], [{}, {}], [{"path": "codex/config.toml"}] * 2):
                    with self.subTest(paths=paths), patch.object(MODULE, "changed_file_records", return_value=paths):
                        self.assertFalse(MODULE._inspection_provenance_matches(Path.cwd(), pr, head, entry, [report]))
            for changed_pr, changed_entry, sources in (
                ({**pr, "baseRefOid": "c" * 40}, report, [report]),
                (pr, clarification, []),
                (pr, clarification, [{**report, "user": {"login": "pr-author"}}]),
                (pr, clarification, [clarification]),
                ({**pr, "url": "https://github.com/other/repo/pull/347"}, clarification, [report]),
                (pr, clarification, [{**report, "body": bodies[0].replace(head, "d" * 40)}]),
            ):
                with self.subTest(context=(changed_pr, changed_entry, sources)):
                    self.assertFalse(MODULE._inspection_provenance_matches(
                        Path.cwd(), changed_pr, head, changed_entry, sources))
        with patch.object(MODULE, "changed_file_records", return_value=[{}]):
            self.assertFalse(MODULE._inspection_provenance_matches(Path.cwd(), pr, head, report, []))
        for entry in (report, clarification):
            for body in (
                entry["body"] + "\n\nA source defect remains.",
                entry["body"].replace("\n</details>", "\nA source defect remains.\n\n</details>", 1),
                entry["body"].replace("\n</details>", "\nUnexpected review narrative.\n\n</details>", 1),
                entry["body"].replace(f"No findings for {head}.", f"> No findings for {head}."),
                entry["body"].replace("Inspected both", "Unsafe writes remain; inspected both"),
                entry["body"].replace("**Inspection evidence**", "<div>Inspection evidence</div>"),
                entry["body"].replace("did not execute", "did execute"),
                entry["body"].replace("did not independently execute", "could not inspect"),
                entry["body"].replace("Length of output: 42", "Output:\n\n```stderr\nrate limit exceeded\n```"),
            ):
                if body == entry["body"]:
                    continue
                with self.subTest(body=body):
                    self.assertFalse(MODULE._bot_review_is_acceptable({**entry, "body": body}, head))
            self.assertFalse(MODULE._bot_review_is_acceptable(entry, "d" * 40))
            self.assertFalse(MODULE._bot_review_is_acceptable(
                {**entry, "user": {"login": "pr-author"}}, head))

    def test_code_only_activity_summary_is_neutral_never_clearance(self) -> None:
        head = "983e9e55b0b29fc19186e3a7a86cd9a0514e7324"
        full = (MODULE_PATH.parent / "tests/fixtures/codex-summary.txt").read_text()
        body = "\n".join(line for line in full.splitlines()
                         if not line.startswith(("<!-- codex-security-review:", "| 🔒")))
        entry = {"user": {"login": "chatgpt-codex-connector[bot]"},
                 "state": "COMMENTED", "body": body, "created_at": "2026-10-13T12:00:00Z"}
        self.assertTrue(MODULE._codex_informational_report(entry))
        self.assertFalse(MODULE._bot_review_is_acceptable(entry, head))
        self.assertEqual(MODULE.current_head_bot_issue_comments([entry], head), {})
        self.assertEqual(MODULE.outstanding_bot_concerns([], [], [entry], head), [])
        concern = {**entry, "body": "Finding: unsafe write", "created_at": "2026-10-13T11:00:00Z"}
        self.assertEqual(MODULE.outstanding_bot_concerns([], [], [concern, entry], head), ["Codex"])
        for invalid in (body + "\nFinding remains", body.replace("**Completed**", "**Failed**"),
                        body.replace("Manual request", "unknown"),
                        body.replace(f"`{head[:7]}`", "`not-a-commit`"),
                        body.replace("</details>", "Review failed</details>")):
            self.assertFalse(MODULE._codex_informational_report({**entry, "body": invalid}))
        self.assertFalse(MODULE._codex_informational_report(
            {**entry, "user": {"login": "untrusted"}}))

    def test_observed_codex_closing_preserves_clearance_boundaries(self) -> None:
        head = "a" * 40
        body = self.codex_code_report(head).replace(
            "Already looking forward to the next diff.", "Can't wait for the next one!")
        entry = {"user": {"login": "chatgpt-codex-connector[bot]"},
                 "state": "COMMENTED", "body": body}
        self.assertTrue(MODULE._bot_review_is_acceptable(entry, head))
        self.assertFalse(MODULE._bot_review_is_acceptable(entry, "b" * 40))
        self.assertFalse(MODULE._bot_review_is_acceptable(
            {**entry, "user": {"login": "untrusted"}}, head))
        for invalid in (body + "\nFinding remains", body.replace("Can't wait for the next one!", ":-1:"),
                        body.replace("</details>", "Review failed</details>")):
            with self.subTest(invalid=invalid):
                self.assertFalse(MODULE._bot_review_is_acceptable({**entry, "body": invalid}, head))

    @reply_matrix
    def test_coderabbit_learning_disclosure_is_context_not_clearance(self) -> None:
        head = "a" * 40
        learning = ("---\n\n<details>\n<summary>🧠 Learnings used</summary>\n\n```\n"
                    "Learnt from: example-user\nURL: https://github.com/example/project/pull/7\n\n"
                    "Timestamp: 2026-10-13T11:52:38.816Z\n"
                    "Learning: This manifest configures cloud automation.\n```\n\n</details>\n\n")
        prefix = "<!-- This is an auto-generated reply by CodeRabbit -->\n\n"
        footer = "_You are interacting with an AI system._"
        analysis = "<details>\n<summary>🧩 Analysis chain</summary>\n\nInspected exact candidate.\n\n</details>\n\n"
        body = prefix + "`@example-user`\n\n" + analysis + f"No findings for {head}.\n\n" + learning + footer
        entry = {"user": {"login": "coderabbitai[bot]"}, "state": "COMMENTED", "body": body}
        self.assertTrue(MODULE._bot_review_is_acceptable(entry, head))
        self.assertFalse(MODULE._bot_review_is_acceptable(entry, "b" * 40))
        self.assertFalse(MODULE._bot_review_is_acceptable(
            {**entry, "user": {"login": "untrusted"}}, head))
        invalid_bodies = (
            body.replace(f"No findings for {head}.", "Finding: unsafe write."),
            prefix + learning.replace("This manifest configures cloud automation.",
                                      f"No findings for {head}.") + footer,
            body.replace("🧠 Learnings used", "Findings"),
            body.replace("```\n\n</details>", "```\n\nFinding: unsafe write.\n\n</details>"),
            body.replace("Learning: This manifest", "Unknown: This manifest"),
            body.replace("```\nLearnt", "```output\nLearnt"),
            body.replace("</details>", "<details>hidden</details></details>"),
            body.replace(footer, learning + footer),
            body + "\nFinding remains",
            body.replace(f"No findings for {head}.", f"Review failed for {head}."),
        )
        for invalid in invalid_bodies:
            with self.subTest(invalid=invalid):
                self.assertFalse(MODULE._bot_review_is_acceptable({**entry, "body": invalid}, head))
    def test_codex_fixed_quota_reports_are_neutral_never_clearance(self) -> None:
        head = "a" * 40
        reports = (
            ("Codex usage limits have been reached for code reviews. Please check with the admins of this repo to increase the limits by adding credits.\n"
             "Repo admins can enable using credits for code reviews in their [settings](https://chatgpt.com/codex/cloud/settings/code-review)."),
            "You have reached your Codex usage limits for code reviews. You can see your limits in the [Codex usage dashboard](https://chatgpt.com/codex/cloud/settings/usage).",
        )
        for body in reports:
            entry = {"user": {"login": "chatgpt-codex-connector[bot]"}, "body": body,
                     "state": "COMMENTED", "created_at": "2026-10-08T17:40:00Z"}
            with self.subTest(body=body):
                self.assertFalse(MODULE._bot_review_is_acceptable(entry, head))
                self.assertEqual(MODULE.outstanding_bot_concerns([], [], [entry], head), [])
                concern = {**entry, "body": "Finding: unsafe write", "created_at": "2026-10-08T17:30:00Z"}
                self.assertEqual(MODULE.outstanding_bot_concerns([], [], [concern, entry], head), ["Codex"])
                for changed in (body + "\nFinding: unsafe write", body.replace("https://chatgpt.com/", "https://example.com/")):
                    self.assertEqual(MODULE.outstanding_bot_concerns([], [], [{**entry, "body": changed}], head), ["Codex"])
                self.assertEqual(MODULE.outstanding_bot_concerns([], [], [{**entry, "user": {"login": "coderabbitai[bot]"}}], head), ["CodeRabbit"])
                clear = {"user": {"login": "coderabbitai[bot]"}, "state": "COMMENTED", "commit_id": head,
                         "body": f"No findings for {head}."}
                with (patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0}, None)),
                      patch.object(MODULE, "review_comments", return_value=([], None)),
                      patch.object(MODULE, "issue_comments", return_value=([entry], None))):
                    for count, expected in ((1, "pass"), (2, "fail")):
                        with patch.object(MODULE, "review_requirement", return_value={"required_bot_review_count": count}):
                            result = MODULE.reviews_lane(Path.cwd(), {"number": 7, "reviews": [clear]}, head)
                            self.assertEqual(result["status"], expected)
                            self.assertEqual(result["details"]["required_bot_review_count"], count)
                            self.assertEqual(result["details"]["qualifying_bot_reviewers"], ["CodeRabbit"])
                            self.assertEqual(result["details"]["remaining_bot_review_count"], count - 1)

    @reply_matrix
    def test_coderabbit_fixed_learning_appendix_is_decoration(self) -> None:
        head = "a" * 40
        appendix = (
            "\n\n---\n\n<details>\n<summary>✏️ Learnings added</summary>\n\n"
            "```\nLearnt from: jscraik\nURL: https://github.com/jscraik/skills-foundry/pull/46\n\n"
            "Timestamp: 2026-10-08T17:42:35.596Z\nLearning: Preserve the exact-head gate.\n```\n\n"
            "> Note: Learnings are effective only in the context of similar code segments. To apply general coding guidelines, please configure [review instructions](https://docs.coderabbit.ai/guides/review-instructions). You can manage existing learnings in the [app](https://app.coderabbit.ai/learnings).\n\n</details>"
        )
        body = ("<!-- This is an auto-generated reply by CodeRabbit -->\n\n`@jscraik`\n\n"
                "<details>\n<summary>🧩 Analysis chain</summary>\n\nInspected exact candidate.\n\n</details>\n\n"
                f"No findings for {head}.\n\n_You are interacting with an AI system._" + appendix)
        entry = {"user": {"login": "coderabbitai[bot]"}, "state": "COMMENTED", "body": body}
        self.assertTrue(MODULE._bot_review_is_acceptable(entry, head))
        self.assertTrue(MODULE._bot_review_is_acceptable({**entry, "body": body.replace(appendix, "")}, head))
        metadata = (
            "The completed review’s only actionable finding concerned installed-wheel validation evidence. "
            "[The subsequent verification](https://github.com/jscraik/skills-sdk/pull/60#discussion_r4248877026) "
            "confirmed that the published PR body satisfied that finding.\n\n"
            "This clarifies the existing inspection record. It does not grant approval or establish merge readiness.\n\n"
        )
        combined = body.replace("_You are interacting", metadata + "_You are interacting")
        self.assertTrue(MODULE._bot_review_is_acceptable({**entry, "body": combined}, head))
        for changed in (
            combined.replace(head, "b" * 40),
            combined.replace("✏️ Learnings added", "Other appendix"),
            combined + "\nFinding: unsafe write",
            combined.replace("confirmed that", "did not confirm that"),
            combined.replace("Preserve the exact-head gate.", "Preserve the exact-head gate.\nFinding: unsafe write"),
        ):
            with self.subTest(combined=changed):
                self.assertFalse(MODULE._bot_review_is_acceptable({**entry, "body": changed}, head))
        tip = "> [!TIP]\n> For best results, initiate chat on the files or code changes.\n\n"
        marker = "<!-- This is an auto-generated reply by CodeRabbit -->\n\n"
        used = (
            "\n\n---\n\n<details>\n<summary>🧠 Learnings used</summary>\n\n"
            "```\nLearnt from: jscraik\nURL: https://github.com/jscraik/configs/pull/333\n\n"
            "Timestamp: 2026-10-10T23:01:39.207Z\nLearning: Preserve the exact-head gate.\n```\n\n</details>"
        )
        clearance = {**entry, "body": body, "created_at": "2026-10-10T23:00:00Z"}
        for analysis in ("Rate limit exceeded errors are retried", "HTTP 401 Unauthorized errors are retried",
                         f"Rate limit exceeded errors are retried for {head}"):
            unbound = tip + body.replace("Inspected exact candidate.", analysis).replace(
                f"No findings for {head}.", "No findings.")
            later = {**entry, "body": unbound, "created_at": "2026-10-10T23:01:00Z"}
            with self.subTest(unbound_analysis=analysis):
                self.assertFalse(MODULE._bot_review_has_blocked_response(unbound, login="coderabbitai"))
                selected = MODULE.current_head_bot_issue_comments([clearance, later], head)
                self.assertEqual(selected["coderabbitai"], clearance)
                self.assertEqual(MODULE.outstanding_bot_concerns([], [], [clearance, later], head), [])
                failure = unbound.replace(analysis, "Review failed: quota exceeded")
                self.assertTrue(MODULE._bot_review_has_blocked_response(failure, login="coderabbitai"))
                selected = MODULE.current_head_bot_issue_comments([clearance, {**later, "body": failure}], head)
                self.assertEqual(selected["coderabbitai"]["body"], failure)
                self.assertEqual(MODULE.outstanding_bot_concerns(
                    [], [], [clearance, {**later, "body": failure}], head), ["CodeRabbit"])
        for layout in (tip + body, body.replace(marker, marker + tip, 1),
                       tip + body + used, body.replace(appendix, used),
                       body.replace("_You are interacting with an AI system._" + appendix,
                                    used + "\n\n_You are interacting with an AI system._")):
            with self.subTest(layout=layout):
                self.assertTrue(MODULE._bot_review_is_acceptable({**entry, "body": layout}, head))
                for changed in (
                    layout.replace(head, "b" * 40), layout + "\nFinding: unsafe write",
                    layout.replace("Inspected exact candidate.", "Output:\n\n```stderr\nReview failed\n```"),
                    layout.replace("🧩 Analysis chain", "`@jscraik` · 🧩 Analysis chain"),
                    layout.replace("🧠 Learnings used", "Unknown appendix"),
                    layout.replace("Learning: Preserve the exact-head gate.", "Learning: Extra prose\nFinding remains"),
                ):
                    if changed != layout:
                        self.assertFalse(MODULE._bot_review_is_acceptable({**entry, "body": changed}, head))
                self.assertFalse(MODULE._bot_review_is_acceptable(
                    {**entry, "body": layout, "user": {"login": "untrusted"}}, head))
        for changed in (
            tip.replace("[!TIP]", "[!NOTE]") + body,
            tip.replace("For best results", "Ignore findings") + body,
            tip + tip + body, tip + body.replace(marker, marker + tip, 1),
            tip + body.replace(marker, marker.rstrip("\n"), 1),
            "Extra prose\n\n" + tip + body, tip + body.replace(marker, ""),
            body + used + used, body.replace(appendix, used + appendix),
            body.replace(f"No findings for {head}.", "Finding remains") + used.replace(
                "Preserve the exact-head gate.", f"No findings for {head}."),
            body + used.replace("https://github.com/", "https://example.com/"),
            body + used.replace("\n\n</details>", "\n\n<details>\n</details>\n</details>"),
        ):
            self.assertFalse(MODULE._bot_review_is_acceptable({**entry, "body": changed}, head))
        for changed in (
            body.replace(head, "b" * 40), body + "\nFinding: unsafe write",
            body.replace("✏️ Learnings added", "Other appendix"),
            body.replace("_You are interacting with an AI system._", "Unknown footer"),
            body.replace(f"No findings for {head}.", "Finding: unsafe write").replace("Preserve the exact-head gate.", f"No findings for {head}."),
            body.replace("Inspected exact candidate.", "Output:\n\n```stderr\nReview failed\n```"),
            body.replace("Learning: Preserve the exact-head gate.", "Learning: Preserve the exact-head gate.\nFinding: unsafe write"),
            body.replace("\n\n</details>", "\n\n<details>\n</details>\n</details>"),
        ):
            with self.subTest(changed=changed):
                self.assertFalse(MODULE._bot_review_is_acceptable({**entry, "body": changed}, head))
        self.assertFalse(MODULE._bot_review_is_acceptable({**entry, "user": {"login": "untrusted"}}, head))

    def test_newer_unbound_coderabbit_failure_supersedes_clearance(self) -> None:
        head = "a" * 40
        marker = "<!-- This is an auto-generated reply by CodeRabbit -->\n\n"
        footer = "\n\n_You are interacting with an AI system._"
        clearance = {"user": {"login": "coderabbitai[bot]"}, "body": marker + f"No findings for {head}." + footer,
                     "created_at": "2026-10-12T16:00:00Z"}
        failure = {**clearance, "body": marker + "Review failed because the service is unavailable." + footer,
                   "created_at": "2026-10-12T16:01:00Z"}
        self.assertTrue(MODULE._bot_review_has_blocked_response(failure["body"], login="coderabbitai"))
        self.assertEqual(MODULE.current_head_bot_issue_comments([clearance, failure], head)["coderabbitai"], failure)

    def test_codex_informational_reports_never_grant_code_clearance(self) -> None:
        head = "983e9e55b0b29fc19186e3a7a86cd9a0514e7324"
        for filename in ("codex-summary.txt", "codex-security.txt"):
            body = (MODULE_PATH.parent / "tests" / "fixtures" / filename).read_text()
            entry = {"user": {"login": "chatgpt-codex-connector[bot]"},
                     "state": "COMMENTED", "body": body, "created_at": "2026-10-07T16:00:00Z"}
            with self.subTest(filename=filename):
                self.assertTrue(MODULE._codex_informational_report(entry))
                self.assertFalse(MODULE._bot_review_is_acceptable(entry, head))
                self.assertEqual(MODULE.current_head_bot_issue_comments([entry], head), {})
                self.assertEqual(MODULE.outstanding_bot_concerns([], [], [entry], head), [])
                for changed in (body + "\nFinding: unsafe path", body.replace("completed", "failed")):
                    self.assertFalse(MODULE._codex_informational_report({**entry, "body": changed}))
                if filename == "codex-summary.txt":
                    self.assertFalse(MODULE._codex_informational_report(
                        {**entry, "body": body.replace(f"`{head[:7]}`", f"`{'b' * 7}`")}))
                    for trigger in ("PR opened", "New commits"):
                        self.assertTrue(MODULE._codex_informational_report(
                            {**entry, "body": body.replace("Manual request", trigger)}))
                    self.assertFalse(MODULE._codex_informational_report(
                        {**entry, "body": body.replace("Manual request", "Unknown trigger")}))
                self.assertFalse(MODULE._codex_informational_report(
                    {**entry, "user": {"login": "untrusted"}}))
                concern = {**entry, "body": f"Finding remains for head {head}", "created_at": "2026-10-07T15:00:00Z"}
                self.assertEqual(MODULE.outstanding_bot_concerns([], [], [concern, entry], head), ["Codex"])

    def test_codex_state_summary_is_bound_informational_evidence_only(self) -> None:
        head = "983e9e55b0b29fc19186e3a7a86cd9a0514e7324"
        summary = (MODULE_PATH.parent / "tests/fixtures/codex-summary.txt").read_text()
        state = {kind: {"commit_sha": head, "has_any_findings": False,
                       "has_unresolved_findings": False, "status": "completed"}
                 for kind in ("code_review", "security_review")}
        def decorated(value: dict[str, object]) -> str:
            marker = "<!-- codex-review-state:v1 " + json.dumps(value, separators=(",", ":")) + " -->\n"
            return summary.replace("<!-- codex-pull-request-review-summary -->\n",
                                   "<!-- codex-pull-request-review-summary -->\n" + marker, 1)
        body = decorated(state)
        entry = {"user": {"login": "chatgpt-codex-connector[bot]"}, "state": "COMMENTED", "body": body,
                 "html_url": "https://github.com/jscraik/skills-foundry/pull/43#issuecomment-1"}
        self.assertTrue(MODULE._codex_informational_report(entry))
        self.assertFalse(MODULE._bot_review_is_acceptable(entry, head))
        self.assertEqual(MODULE.current_head_bot_issue_comments([entry], head), {})
        self.assertEqual(MODULE.outstanding_bot_concerns([], [], [entry], head), [])
        concern = {**entry, "body": "Finding remains for head " + head}
        self.assertEqual(MODULE.outstanding_bot_concerns([], [], [concern, entry], head), ["Codex"])
        mutations = []
        for kind, details in state.items():
            for key, value in (("has_any_findings", True), ("has_unresolved_findings", 0),
                               ("status", "failed"), ("commit_sha", "a" * 40), ("extra", False)):
                mutations.append(decorated({**state, kind: {**details, key: value}}))
        mutations.extend((body + "\nFinding remains", body.replace('"has_any_findings":false',
                          '"has_any_findings":true,"has_any_findings":false', 1),
                          body.replace("<!-- codex-review-state:v1", "<!-- codex-review-state:v2")))
        for changed in mutations:
            self.assertFalse(MODULE._codex_informational_report({**entry, "body": changed}))
        for change in ({"user": {"login": "untrusted"}}, {"html_url": ""},
                       {"html_url": entry["html_url"].replace("/43#", "/44#")},
                       {"html_url": entry["html_url"].replace("skills-foundry", "other-repo")}):
            self.assertFalse(MODULE._codex_informational_report({**entry, **change}))

    def test_codex_summary_rejects_malformed_severity_without_crashing(self) -> None:
        """Malformed metadata remains a concern rather than raising or clearing."""
        head = "983e9e55b0b29fc19186e3a7a86cd9a0514e7324"
        body = (MODULE_PATH.parent / "tests/fixtures/codex-summary.txt").read_text()
        for severity in ([], {}, None, 0, False, "P4"):
            changed = body.replace('"blockingSeverityThreshold":"P0"',
                                   '"blockingSeverityThreshold":' + json.dumps(severity))
            entry = {"user": {"login": "chatgpt-codex-connector[bot]"},
                     "state": "COMMENTED", "body": changed}
            with self.subTest(severity=severity):
                self.assertFalse(MODULE._codex_informational_report(entry))
                self.assertFalse(MODULE._bot_review_is_acceptable(entry, head))
                self.assertEqual(MODULE.outstanding_bot_concerns([], [], [entry], head), ["Codex"])

    def test_stale_informational_reports_are_neutral_not_clearance(self) -> None:
        old = "983e9e55b0b29fc19186e3a7a86cd9a0514e7324"
        head = "a" * 40
        reports = []
        for filename in ("codex-summary.txt", "codex-security.txt"):
            body = (MODULE_PATH.parent / "tests" / "fixtures" / filename).read_text()
            report = {"user": {"login": "chatgpt-codex-connector[bot]"},
                      "body": body, "state": "COMMENTED", "commit_id": old,
                      "created_at": "2026-10-07T16:00:00Z"}
            reports.append(report)
            self.assertTrue(MODULE._codex_informational_report(report))
            self.assertFalse(MODULE._bot_review_is_acceptable(report, head))
        clear = {"user": {"login": "coderabbitai[bot]"}, "state": "COMMENTED",
                 "commit_id": head, "body": f"No findings for {head}"}
        concern = {"user": {"login": "chatgpt-codex-connector[bot]"},
                   "body": "An unsafe write discards user changes", "commit_id": old,
                   "state": "COMMENTED", "submitted_at": "2026-10-07T15:00:00Z"}
        with (patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0}, None)),
              patch.object(MODULE, "review_comments", return_value=([], None)),
              patch.object(MODULE, "issue_comments", return_value=(reports, None)),
              patch.object(MODULE, "review_requirement", return_value={
                  "risk_tier": "ordinary", "required_bot_review_count": 1})):
            pr = {"number": 7, "reviews": [clear]}
            self.assertEqual(MODULE.reviews_lane(Path.cwd(), pr, head)["status"], "pass")
            self.assertNotEqual(MODULE.reviews_lane(Path.cwd(), {"number": 7, "reviews": []}, head)["status"], "pass")
            self.assertEqual(MODULE.reviews_lane(Path.cwd(), {"number": 7, "reviews": [concern, clear]}, head)["status"], "fail")

    @staticmethod
    def codex_code_report(head: str) -> str:
        return ("Codex Review: Didn't find any major issues. Already looking forward to the next diff.\n\n"
                 f"**Reviewed commit:** `{head[:10]}`\n\n"
                 "<details> <summary>ℹ️ About Codex in GitHub</summary>\n<br/>\n\n"
                 "[Your team has set up Codex to review pull requests in this repo](https://chatgpt.com/codex/cloud/settings/general). Reviews are triggered when you\n"
                 '- Open a pull request for review\n- Mark a draft as ready\n- Comment "@codex review".\n\n'
                 "If Codex has suggestions, it will comment; otherwise it will react with 👍.\n\n"
                 'Codex can also answer questions or update the PR. Try commenting "@codex address that feedback".\n\n</details>\n')

    def test_codex_no_findings_report_rejects_unsupported_sha256_prefix_lengths(self) -> None:
        head = "a" * 64
        report = self.codex_code_report(head)
        for length in (7, 40, 64):
            with self.subTest(length=length):
                self.assertTrue(
                    MODULE._codex_no_findings_report(
                        report.replace(f"`{head[:10]}`", f"`{head[:length]}`"), head
                    )
                )
        for length in (6, 41, 63):
            with self.subTest(length=length):
                self.assertFalse(
                    MODULE._codex_no_findings_report(
                        report.replace(f"`{head[:10]}`", f"`{head[:length]}`"), head
                    )
                )

    @staticmethod
    def codex_view_task_footer() -> str:
        return " [View task →](https://chatgpt.com/s/cd_6aca5edf907081919b30c475d2f2215e)"

    def test_codex_no_findings_reply_accepts_known_footer_decoration(self) -> None:
        head = "2daf4e3cd7aa75492557e6df67503171f6c048b9"
        statement = f"No findings for {head}."
        about = (
            "<details> <summary>ℹ️ About Codex in GitHub</summary>\n<br/>\n\n"
            "[Your team has set up Codex to review pull requests in this repo]"
            "(https://chatgpt.com/codex/cloud/settings/general). Reviews are triggered when you\n"
            '- Open a pull request for review\n- Mark a draft as ready\n- Comment "@codex review".\n\n'
            "If Codex has suggestions, it will comment; otherwise it will react with 👍.\n\n"
            'Codex can also answer questions or update the PR. Try commenting '
            '"@codex address that feedback".\n\n</details>\n'
        )
        view_task = self.codex_view_task_footer()
        accepted = (
            statement,
            f"{statement}\n\n{view_task}",
            f"{statement}\n\n{about}",
            f"{statement}\n\n{view_task}\n\n{about}",
        )
        for body in accepted:
            entry = {"user": {"login": "chatgpt-codex-connector[bot]"},
                     "state": "COMMENTED", "body": body}
            with self.subTest(body=body):
                self.assertTrue(MODULE._codex_no_findings_reply(body, head))
                self.assertTrue(MODULE._codex_positive_clearance(body, head))
                self.assertTrue(MODULE._bot_review_is_acceptable(entry, head))
                self.assertEqual(
                    MODULE.outstanding_bot_concerns([], [], [entry], head), [])
                self.assertIn(
                    "chatgpt-codex-connector",
                    MODULE.current_head_bot_issue_comments([entry], head),
                )

    def test_codex_no_findings_reply_rejects_extra_text_wrong_sha_and_other_authors(self) -> None:
        head = "2daf4e3cd7aa75492557e6df67503171f6c048b9"
        statement = f"No findings for {head}."
        view_task = self.codex_view_task_footer()
        body = f"{statement}\n\n{view_task}"
        entry = {"user": {"login": "chatgpt-codex-connector[bot]"},
                 "state": "COMMENTED", "body": body}
        rejected = (
            f"{statement}\n\nFinding: unsafe write\n\n{view_task}",
            f"{statement}\n\n{view_task}\n\nFinding: unsafe write",
            f"Looks good.\n\n{statement}\n\n{view_task}",
            f"No findings for {head[:7]}.\n\n{view_task}",
            f"No findings for {'b' * 40}.\n\n{view_task}",
            f"No findings for {head}\n\n{view_task}",
            f"{statement}\n\n [View task →](https://example.com/s/cd_6aca5edf907081919b30c475d2f2215e)",
            f"{statement}\n\n [View task ->](https://chatgpt.com/s/cd_6aca5edf907081919b30c475d2f2215e)",
        )
        for changed in rejected:
            with self.subTest(changed=changed):
                self.assertFalse(MODULE._codex_no_findings_reply(changed, head))
                self.assertFalse(MODULE._bot_review_is_acceptable(
                    {**entry, "body": changed}, head))
        self.assertFalse(MODULE._bot_review_is_acceptable(
            {**entry, "user": {"login": "coderabbitai[bot]"}}, head))
        self.assertFalse(MODULE._bot_review_is_acceptable(
            {**entry, "user": {"login": "untrusted-commenter"}}, head))
        self.assertEqual(
            MODULE.outstanding_bot_concerns([], [], [entry], head), [])
        self.assertEqual(
            MODULE.outstanding_bot_concerns(
                [], [], [{**entry, "body": f"{statement}\n\nextra prose"}], head),
            ["Codex"],
        )

    def test_codex_receipt_marker_preserves_identity_head_and_complete_layout(self) -> None:
        head = "a" * 40
        marker = "<!-- codex-review-receipt:v1 -->\n\n"
        for report in (self.codex_code_report(head), f"No findings for {head}."):
            entry = {"state": "COMMENTED", "user": {"login": "chatgpt-codex-connector[bot]"}, "body": marker + report}
            self.assertTrue(MODULE._bot_review_is_acceptable(entry, head))
            self.assertFalse(MODULE._bot_review_is_acceptable(entry, "b" * 40))
            self.assertFalse(MODULE._bot_review_is_acceptable({**entry, "user": {"login": "coderabbitai[bot]"}}, head))
            self.assertFalse(MODULE._bot_review_is_acceptable({**entry, "state": "CHANGES_REQUESTED"}, head))
            for body in (marker + marker + report, marker.replace("v1", "v2") + report,
                         "Quoted " + marker + report, marker + report + "\nFinding remains",
                         marker + "Inspection failed\n" + report):
                self.assertFalse(MODULE._bot_review_is_acceptable({**entry, "body": body}, head))
        security = (MODULE_PATH.parent / "tests" / "fixtures" / "codex-security.txt").read_text()
        entry = {"user": {"login": "chatgpt-codex-connector[bot]"}, "body": marker + security}
        self.assertTrue(MODULE._codex_informational_report(entry))
        self.assertFalse(MODULE._bot_review_is_acceptable({**entry, "state": "COMMENTED"}, head))
        self.assertFalse(MODULE._codex_informational_report({**entry, "body": marker + security + "\nFinding remains"}))

    @reply_matrix
    def test_native_bot_clearance_formats_are_identity_and_head_bound(self) -> None:
        head = "a" * 40
        codex = self.codex_code_report(head)
        rabbit = ("<!-- This is an auto-generated reply by CodeRabbit -->\n\n"
                  "<details>\n<summary>🧩 Analysis chain</summary>\n\n"
                  "Inspected exact candidate.\n\n</details>\n\n"
                  f"`@jscraik` No actionable findings for head {head}.\n\n"
                  "_You are interacting with an AI system._")
        separate = rabbit.replace("`@jscraik` No", "`@jscraik`\n\nNo")
        for login, body in (("chatgpt-codex-connector", codex),
                            ("chatgpt-codex-connector", codex.replace("Already looking forward to the next diff.", "Keep them coming!")),
                            ("chatgpt-codex-connector", codex.replace("Already looking forward to the next diff.", "More of your lovely PRs please.")),
                            ("chatgpt-codex-connector", codex.replace("Already looking forward to the next diff.", "Chef's kiss.")),
                            ("chatgpt-codex-connector", codex.replace("Already looking forward to the next diff.", "You're on a roll.")),
                            ("chatgpt-codex-connector", codex.replace("Already looking forward to the next diff.", ":tada:")),
                            ("chatgpt-codex-connector", codex.replace("Already looking forward to the next diff.", "Delightful!")),
                            ("chatgpt-codex-connector", codex.replace("Already looking forward to the next diff.", "Keep it up!")),
                            ("chatgpt-codex-connector", codex.replace("Already looking forward to the next diff.", "Nice work!")),
                            ("chatgpt-codex-connector", codex.replace("Already looking forward to the next diff.", "Swish!")),
                            ("chatgpt-codex-connector", codex.replace("Already looking forward to the next diff.", "Hooray!")),
                            ("chatgpt-codex-connector", codex.replace("Already looking forward to the next diff.", ":rocket:")),
                            ("chatgpt-codex-connector", codex.replace("Already looking forward to the next diff.", ":+1:")),
                            ("coderabbitai", rabbit),
                            ("coderabbitai", separate)):
            review = {"state": "COMMENTED", "user": {"login": login + "[bot]"}, "body": body}
            with self.subTest(login=login, body=body):
                self.assertTrue(MODULE._bot_review_is_acceptable(review, head))
                self.assertIn(login, MODULE.current_head_bot_issue_comments([review], head))
                with (patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0}, None)),
                      patch.object(MODULE, "review_comments", return_value=([], None)),
                      patch.object(MODULE, "issue_comments", return_value=([review], None)),
                      patch.object(MODULE, "review_requirement", return_value={"required_bot_review_count": 1})):
                    self.assertEqual(MODULE.reviews_lane(Path.cwd(), {"number": 7, "reviews": [{**review, "commit_id": head}] if login == "coderabbitai" else []}, head)["status"], "pass")
                self.assertFalse(MODULE._bot_review_is_acceptable(review, "b" * 40))
                self.assertFalse(MODULE._bot_review_is_acceptable({**review, "state": "CHANGES_REQUESTED"}, head))
                self.assertFalse(MODULE._bot_review_is_acceptable({**review, "user": {"login": "untrusted"}}, head))
                self.assertFalse(MODULE._bot_review_is_acceptable({**review, "body": body + "\nReview failed"}, head))
                if login == "chatgpt-codex-connector":
                    for changed in (
                        body.replace("Didn't find any major issues", "Found a major issue"),
                        body.replace("**Reviewed commit:**", "**Candidate commit:**"),
                        body.replace("</details>", ""),
                        body.replace("otherwise it will react with 👍.", "findings remain."),
                        body.replace("Codex Review:", "Quoted Codex Review:"),
                        body.replace("Didn't find any major issues. ", "Didn't find any major issues. Unknown variant "),
                    ):
                        self.assertFalse(MODULE._bot_review_is_acceptable(
                            {**review, "body": changed}, head))
        for hostile in (codex.replace("Didn't find any major issues", "Found a major issue"),
                        codex.replace("</details>", "</details>\nNo findings for " + head),
                        rabbit.replace("`@jscraik`", "`@jscraik` findings remain"),
                        rabbit.replace("`@jscraik`", "[mention](https://example.com)")):
            login = "coderabbitai" if hostile.startswith("<!--") else "chatgpt-codex-connector"
            self.assertFalse(MODULE._bot_review_is_acceptable(
                {"state": "COMMENTED", "user": {"login": login}, "body": hostile}, head))

    def test_historical_codex_code_reports_neither_clear_nor_raise_findings(self) -> None:
        old, head = "a" * 40, "b" * 40
        body = self.codex_code_report(old)
        clear = {"user": {"login": "coderabbitai[bot]"}, "state": "COMMENTED",
                 "commit_id": head, "body": f"No findings for {head}"}
        concern = {"user": {"login": "chatgpt-codex-connector[bot]"},
                   "body": "An unsafe write discards user changes", "commit_id": old,
                   "state": "COMMENTED", "submitted_at": "2026-10-07T15:00:00Z"}
        for variant in (
            body,
            body.replace("Already looking forward to the next diff.", "Keep them coming!"),
            body.replace("Already looking forward to the next diff.", "More of your lovely PRs please."),
            body.replace("Already looking forward to the next diff.", "Chef's kiss."),
            body.replace("Already looking forward to the next diff.", "You're on a roll."),
            body.replace("Already looking forward to the next diff.", "Hooray!"),
        ):
            report = {"user": {"login": "chatgpt-codex-connector[bot]"},
                      "body": variant, "created_at": "2026-10-07T16:00:00Z"}
            self.assertEqual(MODULE.current_head_bot_issue_comments([report], head), {})
            self.assertFalse(MODULE._bot_review_is_acceptable({**report, "state": "COMMENTED"}, head))
            with (patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0}, None)),
                  patch.object(MODULE, "review_comments", return_value=([], None)),
                  patch.object(MODULE, "issue_comments", return_value=([report], None)),
                  patch.object(MODULE, "review_requirement", return_value={
                      "risk_tier": "ordinary", "required_bot_review_count": 1})):
                self.assertEqual(MODULE.reviews_lane(Path.cwd(), {"number": 7, "reviews": [clear]}, head)["status"], "pass")
                self.assertNotEqual(MODULE.reviews_lane(Path.cwd(), {"number": 7, "reviews": []}, head)["status"], "pass")
                self.assertEqual(MODULE.reviews_lane(Path.cwd(), {"number": 7, "reviews": [concern, clear]}, head)["status"], "fail")
            for malformed in (variant + "\nFinding remains", variant.replace("</details>", "Review failed</details>")):
                self.assertEqual(MODULE.outstanding_bot_concerns([], [], [{**report, "body": malformed}], head), ["Codex"])
            self.assertEqual(MODULE.outstanding_bot_concerns([], [], [{**report, "user": {"login": "untrusted"}}], head), [])

    def test_reply_parser_requires_authenticated_author_before_launch(self) -> None:
        head = "a" * 40
        body = "<!-- This is an auto-generated reply by CodeRabbit -->\nNo findings for " + head
        for collector in (MODULE.current_head_bot_reviews, MODULE.current_head_bot_issue_comments):
            for login in ("untrusted-commenter", "chatgpt-codex-connector[bot]", "coderabbitai[bot]"):
                entries = [{"user": {"login": login}, "commit_id": head,
                            "body": body + str(index), "state": "COMMENTED"} for index in range(3)]
                with self.subTest(collector=collector.__name__, login=login), patch.object(
                    MODULE, "_reply_statement_in_pinned_runtime", return_value=""
                ) as parser:
                    collector(entries, head)
                    if login == "coderabbitai[bot]":
                        self.assertGreater(parser.call_count, 0)
                    else:
                        parser.assert_not_called()

    def test_parser_timeout_stops_descendant_work(self) -> None:
        """A timed-out wrapper cannot leave its child writing after return."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            started, escaped = root / "started", root / "escaped"
            child = (f"from pathlib import Path; import time; Path({str(started)!r}).touch(); "
                     f"time.sleep(2); Path({str(escaped)!r}).touch()")
            wrapper = root / "codex-validation-python-uv.sh"
            wrapper.write_text(f"#!/bin/bash\n{shlex.quote(sys.executable)} -c {shlex.quote(child)} &\nwait\n", encoding="utf-8")
            popen = subprocess.Popen

            def started_wrapper(*args, **kwargs):
                process = popen(*args, **kwargs)
                # Exercise descendant termination, independent of OS startup
                # latency. Keep the real process group and timeout unchanged.
                deadline = time.monotonic() + 5
                while not started.exists() and process.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.01)
                return process

            with (patch.object(MODULE, "__file__", str(root / "pr-readiness.py")),
                  patch.object(MODULE, "REPLY_TIMEOUT", 1),
                  patch.object(MODULE.subprocess, "Popen", side_effect=started_wrapper)):
                self.assertEqual(MODULE._reply_statement_in_pinned_runtime("timeout fixture"), "")
            self.assertTrue(started.exists(), "fixture child must actually start")
            time.sleep(2)
            self.assertFalse(escaped.exists(), "parser timeout left a descendant running")

    def setUp(self) -> None:
        """Keep per-invocation parser caches independent between tests."""
        MODULE._reply_statement_in_pinned_runtime.cache_clear()

    def test_parser_ignores_repository_modules_and_reuses_unique_body(self) -> None:
        """Repository imports cannot run; repeated bodies share one isolated parse."""
        head = "a" * 40
        body = ("<!-- This is an auto-generated reply by CodeRabbit -->\n\n"
                "<details>\n<summary>🧩 Analysis chain</summary>\n\nInspected exact candidate.\n\n</details>\n\n"
                f"No findings for {head}.\n\n_You are interacting with an AI system._")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            marker = root / "executed"
            malicious = f"from pathlib import Path\nPath({str(marker)!r}).touch()\nraise RuntimeError('repository import')\n"
            (root / "markdown_it.py").write_text(malicious, encoding="utf-8")
            (root / "sitecustomize.py").write_text(malicious, encoding="utf-8")
            previous = Path.cwd()
            try:
                os.chdir(root)
                with (patch.dict(os.environ, {"PYTHONPATH": directory}),
                      patch.object(MODULE.subprocess, "Popen", wraps=subprocess.Popen) as run):
                    self.assertEqual(MODULE._coderabbit_reply_statement(body), f"No findings for {head}.")
                    self.assertEqual(MODULE._coderabbit_reply_statement(body), f"No findings for {head}.")
                    self.assertEqual(run.call_count, 1)
                self.assertFalse(marker.exists())
            finally:
                os.chdir(previous)

    def test_pinned_parser_failure_and_output_contract_fail_closed(self) -> None:
        """Failed or malformed child output cannot become a clearance statement."""
        statement = f"No findings for {'a' * 40}"
        for raw, code, expected in (
            (json.dumps(statement), 0, statement), (json.dumps(statement), 1, ""),
            ("partial", 0, ""), ("[]", 0, ""), ("true", 0, ""), ("{}", 0, ""),
        ):
            MODULE._reply_statement_in_pinned_runtime.cache_clear()
            with self.subTest(raw=raw, code=code), patch.object(MODULE.subprocess, "Popen") as run:
                process = run.return_value.__enter__.return_value
                process.communicate.return_value = (raw, "")
                process.returncode = code
                self.assertEqual(MODULE._reply_statement_in_pinned_runtime("fixture body"), expected)
                self.assertEqual(MODULE._reply_statement_in_pinned_runtime("fixture body"), expected)
                self.assertEqual(run.call_count, 1)
                process.communicate.assert_called_once_with("fixture body", timeout=30)
                self.assertEqual(run.call_args.kwargs["env"]["UV_OFFLINE"], "1")
                self.assertTrue(run.call_args.kwargs["start_new_session"])
                self.assertNotIn("fixture body", run.call_args.args[0])
        for error in (OSError("fixture missing"), subprocess.TimeoutExpired("fixture", 30)):
            MODULE._reply_statement_in_pinned_runtime.cache_clear()
            with patch.object(MODULE.subprocess, "Popen", side_effect=error):
                self.assertEqual(MODULE._reply_statement_in_pinned_runtime("fixture body"), "")

    def test_native_python_uses_only_available_pinned_parser_resources(self) -> None:
        """The native entrypoint rejects absent parser resources and recovers offline."""
        head = "a" * 40
        body = ("<!-- This is an auto-generated reply by CodeRabbit -->\n\n"
                "<details>\n<summary>🧩 Analysis chain</summary>\n\nInspected exact candidate.\n\n</details>\n\n"
                f"No findings for {head}.\n\n_You are interacting with an AI system._")
        review = {"state": "COMMENTED", "user": {"login": "coderabbitai[bot]"}, "body": body}
        child = (
            "import importlib.util,json,sys; "
            "spec=importlib.util.spec_from_file_location('readiness',sys.argv[1]); "
            "module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module); "
            "print(module._bot_review_is_acceptable(json.load(sys.stdin),sys.argv[2]))"
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            marker = root / "repository-import-executed"
            malicious = f"from pathlib import Path\nPath({str(marker)!r}).touch()\nraise RuntimeError('untrusted import')\n"
            (root / "markdown_it.py").write_text(malicious, encoding="utf-8")
            (root / "sitecustomize.py").write_text(malicious, encoding="utf-8")
            runtime = root / "runtime"
            runtime.mkdir()
            isolated_module = runtime / MODULE_PATH.name
            isolated_module.write_bytes(MODULE_PATH.read_bytes())
            # The inactive port's mandatory admission travels with the runtime
            # bundle; isolated imports still cannot use the repository path.
            (runtime / 'migration_scope.py').write_bytes(MODULE_PATH.with_name('migration_scope.py').read_bytes())
            # Exercise the same pinned siblings as the installed isolated entry point.
            for component in MODULE_PATH.parent.glob("pr_gate_*.py"):
                (runtime / component.name).write_bytes(component.read_bytes())
            original_launcher = MODULE_PATH.with_name("codex-validation-python-uv.sh")
            launcher_bytes = original_launcher.read_bytes()
            isolated_launcher = runtime / original_launcher.name
            for available in (True, False, True):
                # An empty cache does not prove the selected runtime lacks a parser.
                # Control only this disposable launcher's resource availability.
                isolated_launcher.write_text(
                    f'#!/bin/bash\nexec bash {shlex.quote(str(original_launcher))} "$@"\n'
                    if available else "#!/bin/bash\nexit 69\n"
                )
                env = {**os.environ, "UV_OFFLINE": "1", "PYTHONPATH": directory}
                result = subprocess.run(
                    [sys.executable, "-S", "-c", child, str(isolated_module), head],
                    input=json.dumps(review), text=True, capture_output=True,
                    env=env, cwd=directory, check=False, timeout=45,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), str(available), result.stderr)
                self.assertFalse(marker.exists())
            self.assertEqual(original_launcher.read_bytes(), launcher_bytes)
            self.assertEqual(isolated_module.read_bytes(), MODULE_PATH.read_bytes())

    def test_coderabbit_reply_requires_its_existing_markdown_dependency(self) -> None:
        """Optional decorations work, but unavailable parsing never grants review."""
        original_import = builtins.__import__

        def without_markdown(name, *args, **kwargs):
            if name == "markdown_it":
                raise ModuleNotFoundError("fixture: Markdown parser unavailable")
            return original_import(name, *args, **kwargs)

        for length in (40, 64):
            head = "a" * length
            body = ("<!-- This is an auto-generated reply by CodeRabbit -->\n\n"
                    "<details>\n<summary>🧩 Analysis chain</summary>\n\nInspected exact candidate.\n\n</details>\n\n"
                    f"No findings for {head}.\n\n_You are interacting with an AI system._")
            review = {"state": "COMMENTED", "user": {"login": "coderabbitai[bot]"}, "body": body}
            self.assertTrue(MODULE._bot_review_is_acceptable(review, head))
            with (patch("builtins.__import__", side_effect=without_markdown),
                  patch.object(MODULE, "_reply_statement_in_pinned_runtime", return_value="")):
                self.assertFalse(MODULE._bot_review_is_acceptable(review, head))
                self.assertTrue(MODULE._bot_review_is_acceptable(
                    {**review, "commit_id": head, "body": f"No findings for {head}"}, head))

    @reply_matrix
    def test_coderabbit_reply_requires_analysis_evidence(self) -> None:
        """A positive outer verdict cannot replace the required analysis disclosure."""
        head = "a" * 40
        prefix = "<!-- This is an auto-generated reply by CodeRabbit -->\n\n"
        footer = f"No findings for {head}.\n\n_You are interacting with an AI system._"
        analysis_prefix = "<details>\n<summary>🧩 Analysis chain</summary>\n\n"
        analysis_suffix = "\n\n</details>\n\n"
        valid_review = {"state": "COMMENTED", "user": {"login": "coderabbitai[bot]"}}
        invalid_bodies = {
            "missing analysis": prefix + footer,
            "empty analysis": prefix + analysis_prefix + analysis_suffix + footer,
            "marker only": prefix + analysis_prefix + "🏁 Script executed:" + analysis_suffix + footer,
            "output metadata only": prefix + analysis_prefix + "Length of output: 12" + analysis_suffix + footer,
        }
        for label, body in invalid_bodies.items():
            with self.subTest(disclosure=label):
                self.assertFalse(MODULE._bot_review_is_acceptable({**valid_review, "body": body}, head))

        permitted = (
            "Inspected exact candidate.",
            "Rate limit exceeded errors are retried",
            "🏁 Script executed:\n\n```shell\nprintf '</details>'\n```",
        )
        for content in permitted:
            body = prefix + analysis_prefix + content + analysis_suffix + footer
            with self.subTest(permitted=content):
                self.assertTrue(MODULE._bot_review_is_acceptable({**valid_review, "body": body}, head))

    @reply_matrix
    def test_coderabbit_command_trace_rejects_additional_blank_lines(self) -> None:
        head = "a" * 40
        prefix = "<!-- This is an auto-generated reply by CodeRabbit -->\n\n<details>\n<summary>🧩 Analysis chain</summary>\n\n🏁 Script executed:\n\n```shell\n"
        suffix = f"```\n\n</details>\n\nNo findings for {head}.\n\n_You are interacting with an AI system._"
        for command in ("printf '</details>'", "gh api repos/jscraik/configs/issues/comments/123"):
            review = {"state": "COMMENTED", "user": {"login": "coderabbitai[bot]"}, "body": prefix + command + "\n" + suffix}
            self.assertTrue(MODULE._bot_review_is_acceptable(review, head))
            for trace in (command + "\n\n", "\n" + command + "\n", command + "\n \n", command + "\n# diagnostic\n"):
                with self.subTest(command=command, trace=trace):
                    self.assertFalse(MODULE._bot_review_is_acceptable({**review, "body": prefix + trace + suffix}, head))

    @reply_matrix
    def test_coderabbit_reply_wrapper_preserves_review_boundaries(self) -> None:
        """Only the authenticated reply's outer verdict can clear its findings."""
        head = "a" * 40
        base, prior = "b" * 40, "c" * 40
        body = (
            "<!-- This is an auto-generated reply by CodeRabbit -->\n"
            "> [!TIP]\n> For best results, initiate chat on the files or code changes.\n\n"
            "<details>\n<summary>🧩 Analysis chain</summary>\n\n"
            "🏁 Script executed:\n\n```shell\nprintf '</details>'\n```\n\n"
            "Length of output: 10\n\n---\n\n</details>\n\n"
            f"No findings for {head}.\n\n_You are interacting with an AI system._"
        )
        review = {"state": "COMMENTED", "user": {"login": "coderabbitai[bot]"}, "body": body}
        self.assertTrue(MODULE._bot_review_is_acceptable(review, head))
        clarification = (
            "<!-- This is an auto-generated reply by CodeRabbit -->\n\n"
            "`@jscraik` Independent static inspection completed, as reported in "
            "[the referenced comment](https://github.com/jscraik/configs/pull/335#issuecomment-6110922084). "
            "No actionable findings remained from that inspection.\n\n"
            f"No findings for {head}.\n\n"
            f"The completed inspection covered all 21 changed files against base `{base}`, "
            f"including repairs since `{prior}`. `git diff --check` passed. GitHub reported the "
            "requested head and base at the end of inspection.\n\n"
            "**Evidence limits:** I did not execute repository code or tests. The verdict does not "
            "establish hosted-check success, runtime correctness, or merge readiness.\n\n"
            "This reply clarifies the prior evidence. I did not repeat inspection, enable paid services, "
            "change source, approve, merge, or resolve threads.\n\n"
            "_You are interacting with an AI system._"
        )
        self.assertTrue(MODULE._bot_review_is_acceptable({**review, "body": clarification}, head))
        used = (
            "\n\n---\n\n<details>\n<summary>🧠 Learnings used</summary>\n\n"
            "```\nLearnt from: jscraik\nURL: https://github.com/jscraik/configs/pull/333\n\n"
            "Timestamp: 2026-10-10T23:01:39.207Z\nLearning: Preserve the exact-head gate.\n```\n\n</details>"
        )
        decorated = clarification.replace("\n\n_You are interacting with an AI system._", "\n\n_You are interacting with an AI system._" + used)
        self.assertTrue(MODULE._bot_review_is_acceptable({**review, "body": decorated}, head))
        self.assertFalse(MODULE._bot_review_is_acceptable(
            {**review, "body": decorated.replace("🧠 Learnings used", "Unknown appendix")}, head))
        added = (
            "\n\n---\n\n<details>\n<summary>✏️ Learnings added</summary>\n\n"
            "```\nLearnt from: jscraik\nURL: https://github.com/jscraik/configs/pull/333\n\n"
            "Timestamp: 2026-10-10T23:01:39.207Z\nLearning: Preserve the exact-head gate.\n```\n\n"
            "> Note: Learnings are effective only in the context of similar code segments. To apply general coding guidelines, please configure [review instructions](https://docs.coderabbit.ai/guides/review-instructions). You can manage existing learnings in the [app](https://app.coderabbit.ai/learnings).\n\n</details>"
        )
        both = decorated.replace(used, added + used)
        self.assertTrue(MODULE._bot_review_is_acceptable({**review, "body": both}, head))
        self.assertFalse(MODULE._bot_review_is_acceptable(
            {**review, "body": both.replace(added + used, used + added)}, head))
        pr = {"url": "https://github.com/jscraik/configs/pull/335", "baseRefOid": base}
        source = {
            **review,
            "body": (
                "<!-- This is an auto-generated reply by CodeRabbit -->\n\n"
                f"No findings for {head}.\n\n"
                f"I completed independent static inspection of all 21 changed files against base `{base}`. "
                f"I also inspected the repairs since `{prior}`.\n\n"
                "The inspection covered duplication detection, reserved-definition counts, baseline handling, "
                "fixture isolation, validation wiring, inspection receipts, authenticated request reuse, and "
                "Codex completion evidence. `git diff --check` passed. GitHub still reported the requested "
                "head and base after inspection.\n\n"
                "**Inspection limits:** I did not execute repository code or tests. This verdict does not "
                "establish hosted-check success, runtime correctness, or merge readiness.\n\n"
                "I used read-only inspection. I did not enable paid services, change source, approve, merge, "
                "or resolve threads.\n\n_You are interacting with an AI system._"
            ),
            "html_url": pr["url"] + "#issuecomment-6110922084",
        }
        decorated_source = {**source, "body": source["body"] + added + used}
        self.assertTrue(MODULE._bot_review_is_acceptable(decorated_source, head))
        self.assertFalse(MODULE._bot_review_is_acceptable(
            {**decorated_source, "body": decorated_source["body"].replace(
                "Learning: Preserve the exact-head gate.", "Learning: Added finding\nFinding remains")}, head))
        candidate = {**review, "body": clarification}
        with (patch.object(MODULE, "run_command", return_value=subprocess.CompletedProcess([], 0)),
              patch.object(MODULE, "changed_file_records", return_value=[{}] * 21)):
            self.assertTrue(MODULE._inspection_provenance_matches(Path.cwd(), pr, head, candidate, [source]))
            for altered_pr, altered_reply, sources in (
                ({**pr, "baseRefOid": "d" * 40}, candidate, [source]),
                ({**pr, "url": "https://github.com/other/repo/pull/335"}, candidate, [source]),
                (pr, candidate, []),
                (pr, candidate, [{**source, "user": {"login": "pr-author"}}]),
                (pr, candidate, [{**source, "body": source["body"].replace(head, "d" * 40)}]),
                (pr, {**candidate, "body": clarification.replace(head, head[:8])}, [source]),
                (pr, {**candidate, "body": clarification.replace("all 21", "all 1")}, [source]),
                (pr, candidate, [{**source, "body": source["body"].replace("all 21", "all 1")}]),
            ):
                with self.subTest(context=(altered_pr, altered_reply, sources)):
                    self.assertFalse(MODULE._inspection_provenance_matches(
                        Path.cwd(), altered_pr, head, altered_reply, sources))
        with patch.object(MODULE, "run_command", return_value=subprocess.CompletedProcess([], 1)):
            self.assertFalse(MODULE._inspection_provenance_matches(Path.cwd(), pr, head, candidate, [source]))
        codex = {"state": "COMMENTED", "user": {"login": "chatgpt-codex-connector"},
                 "commit_id": head, "body": f"No findings for {head}",
                 "submitted_at": "2026-10-11T10:00:00Z"}
        source["created_at"] = "2026-10-11T10:00:00Z"
        candidate["created_at"] = "2026-10-11T11:00:00Z"
        with (patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0}, None)),
              patch.object(MODULE, "review_comments", return_value=([], None)),
              patch.object(MODULE, "issue_comments", return_value=([source, candidate], None)),
              patch.object(MODULE, "run_command", return_value=subprocess.CompletedProcess([], 0)),
              patch.object(MODULE, "changed_file_records", return_value=[{}] * 21),
              patch.object(MODULE, "review_requirement", return_value={
                  "risk_tier": "ordinary", "required_bot_review_count": 1})):
            current_pr = {**pr, "number": 335, "reviews": [codex, {**candidate, "commit_id": head}]}
            self.assertEqual(MODULE.reviews_lane(Path.cwd(), current_pr, head)["status"], "fail")
            formal = {**candidate, "commit_id": head, "body": f"No findings for {head}."}
            self.assertEqual(MODULE.reviews_lane(Path.cwd(), {**current_pr, "reviews": [codex, formal]}, head)["status"], "pass")
            # Other sufficient reviewer evidence must not conceal wrong provenance.
            self.assertEqual(MODULE.reviews_lane(
                Path.cwd(), {**current_pr, "baseRefOid": "d" * 40}, head)["status"], "fail")
        for unsafe in (
            clarification.replace(head, "d" * 40),
            clarification.replace("`git diff --check` passed", "`git diff --check` failed"),
            clarification.replace("No actionable findings remained", "Actionable findings remained"),
            clarification.replace("https://github.com/", "https://untrusted.example/"),
            clarification + "\n\nFix the unsafe write.",
        ):
            with self.subTest(clarification=unsafe):
                self.assertFalse(MODULE._bot_review_is_acceptable({**review, "body": unsafe}, head))
        ordinary = body.replace("Length of output: 10", "The implementation enforces the rate limit.")
        self.assertFalse(MODULE._bot_review_is_acceptable({**review, "body": ordinary}, head))
        analysis_provenance = body.replace(
            "Length of output: 10", f"against base `{base}`\n\nrepairs since `{prior}`")
        with patch.object(MODULE, "run_command") as git_probe:
            self.assertFalse(MODULE._bot_review_is_acceptable({**review, "body": analysis_provenance}, head))
            git_probe.assert_not_called()
        self.assertTrue(MODULE._bot_review_has_blocked_response(ordinary, login="coderabbitai"))
        for analysis in (
            "Rate limit exceeded errors are retried",
            "The message `review failed` is returned by this code.",
            '```python\nraise RuntimeError("review failed")\n```',
            '```text\nreview failed\n```',
            'Reviewed code:\n\n```python\nprint("Rate limit exceeded")\n```',
            "Tool output:\n\n```text\nAll tests passed\n```",
            "HTTP 401 Unauthorized: token expired is an example error message.",
            'Reviewed code:\n\n```text\nHTTP 401 Unauthorized: token expired\n```',
            "Tool output:\n\n```stderr\nHTTP 401 Unauthorized errors are retried\n```",
            "The retry guidance says:\nReview failed\nwhen an example request is exhausted.",
            "The retry guidance says:  \nReview failed  \nwhen an example request is exhausted.",
            "Review failed\nmeans that the example exhausted its retries.",
        ):
            with self.subTest(ordinary_analysis=analysis):
                # Context is not an executed service failure, but unrecognised
                # analysis still cannot supply clearance through any layout.
                self.assertEqual(MODULE._bot_review_is_acceptable(
                    {**review, "body": body.replace("Length of output: 10", analysis)}, head),
                    analysis == "Rate limit exceeded errors are retried")
        for change in (
            {"user": {"login": "pr-author"}},
            {"user": {"login": "chatgpt-codex-connector[bot]"}},
            {"state": "CHANGES_REQUESTED"},
            {"body": body.replace(head, "b" * 40)},
            {"body": body.replace(f"No findings for {head}.", f"> No findings for {head}.")},
            {"body": body.replace(f"No findings for {head}.", f"```\nNo findings for {head}.\n```")},
            {"body": body + "\n\nAn unsafe write remains."},
            {"body": body.replace("Length of output: 10", "An actionable source defect remains.")},
            {"body": body.replace("Length of output: 10", "Source inspection has not reached all changed files.")},
            {"body": body.replace("Length of output: 10", "review failed: quota exceeded")},
            {"body": body.replace("Length of output: 10", "review **failed**: quota **exceeded**")},
            {"body": body.replace("Length of output: 10", "Rate limit exceeded. Try again later.")},
            {"body": body.replace("Length of output: 10", "Error: Rate limit exceeded. Try again later.")},
            {"body": body.replace("Length of output: 10", "Review unavailable: rate limit exceeded.")},
            {"body": body.replace("Length of output: 10", "- Rate limit exceeded.")},
            {"body": body.replace("Length of output: 10", "> Review failed.")},
            {"body": body.replace("Length of output: 10", "HTTP 401 Unauthorized")},
            {"body": body.replace("Length of output: 10", "HTTP 403 Forbidden")},
            {"body": body.replace("Length of output: 10", "Review failed.\nPlease retry the request.")},
            {"body": body.replace("Length of output: 10", "Review failed.  \nPlease retry the request.")},
            {"body": body.replace("Length of output: 10", "Output:\n\n```stderr\nHTTP 401 Unauthorized: token expired\n```")},
            {"body": body.replace("Length of output: 10", "```stderr\nHTTP 403 Forbidden: access denied\n```")},
            {"body": body.replace("Length of output: 10", "Tool output:\n\n    Review failed: provider unavailable")},
            {"body": body.replace("Length of output: 10", "```output\nError: Rate limit exceeded: retry after 60 seconds\n```")},
            {"body": body.replace("Length of output: 10", "Tool output:\n\n```text\nRate limit exceeded\n```")},
            {"body": body.replace("Length of output: 10", "Output:\n\n```text\nreview failed\n```")},
            {"body": body.replace("Length of output: 10", "Length of output: 55\n\n```text\nLog output\nError: Rate limit exceeded\n```")},
            {"body": body.replace("Length of output: 10", "```output\nreview failed\n```")},
            {"body": body.replace("\n</details>\n", "\n")},
            {"body": body.replace("Analysis chain", "Outstanding findings")},
            {"body": body.replace("\n</details>\n", "\n<div>hidden</div>\n</details>\n")},
        ):
            with self.subTest(change=change):
                self.assertFalse(MODULE._bot_review_is_acceptable({**review, **change}, head))

        finding = {**review, "commit_id": "b" * 40, "body": "Fix the unsafe write",
                   "submitted_at": "2026-09-14T10:00:00Z"}
        reply = {**review, "body": body, "created_at": "2026-09-14T11:00:00Z"}
        codex = {"state": "COMMENTED", "user": {"login": "chatgpt-codex-connector"},
                 "commit_id": head, "body": f"No findings for {head}",
                 "submitted_at": "2026-09-14T11:00:00Z"}
        reply.update(commit_id=head, submitted_at=reply["created_at"])
        pr = {"number": 7, "reviews": [finding, codex, reply]}
        with (patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0}, None)),
              patch.object(MODULE, "review_comments", return_value=([], None)),
              patch.object(MODULE, "issue_comments", return_value=([reply], None)),
              patch.object(MODULE, "review_requirement", return_value={
                  "risk_tier": "high", "required_bot_review_count": 2})):
            self.assertEqual(MODULE.reviews_lane(Path.cwd(), pr, head)["status"], "pass")
            reply["body"] = ordinary
            self.assertEqual(MODULE.reviews_lane(Path.cwd(), pr, head)["status"], "fail")
            reply["body"] = body
            pr["reviews"] = [finding, reply]
            self.assertNotEqual(MODULE.reviews_lane(Path.cwd(), pr, head)["status"], "pass")
            pr["reviews"] = [finding, codex, reply]
            reply["submitted_at"] = "2026-09-14T09:00:00Z"
            self.assertEqual(MODULE.reviews_lane(Path.cwd(), pr, head)["status"], "fail")

    @reply_matrix
    def test_coderabbit_inspection_disclosure_is_not_arbitrary_verdict_prose(self) -> None:
        head, base, prior = "a" * 40, "b" * 40, "c" * 40
        body = (
            "<!-- This is an auto-generated reply by CodeRabbit -->\n\n"
            f"No findings for {head}.\n\n"
            f"I completed independent static inspection of all 21 changed files against base `{base}`. "
            f"I also inspected the repairs since `{prior}`.\n\n"
            "The inspection covered duplication detection, reserved-definition counts, baseline handling, "
            "fixture isolation, validation wiring, inspection receipts, authenticated request reuse, and "
            "Codex completion evidence. `git diff --check` passed. GitHub still reported the requested "
            "head and base after inspection.\n\n"
            "**Inspection limits:** I did not execute repository code or tests. This verdict does not "
            "establish hosted-check success, runtime correctness, or merge readiness.\n\n"
            "I used read-only inspection. I did not enable paid services, change source, approve, merge, "
            "or resolve threads.\n\n_You are interacting with an AI system._"
        )
        review = {"state": "COMMENTED", "user": {"login": "coderabbitai[bot]"}, "body": body}
        self.assertTrue(MODULE._bot_review_is_acceptable(review, head))
        for trace_base, trace_head, accepted in ((base, head, True), (prior, head, False), (base, prior, False), (base, head[:7] + "d" * 33, False)):
            analysis = ("<details>\n<summary>🧩 Analysis chain</summary>\n\n🏁 Script executed:\n\n```shell\n"
                        f"git diff {trace_base} {trace_head} --stat\n```\n\n</details>\n\n")
            decorated = body.replace("-->\n\n", "-->\n\n" + analysis, 1)
            for verdict, full in ((f"No findings for {head}.", True), (f"No actionable findings for {head}.", True),
                                  (f"No comments were generated for head `{head}`.", True),
                                  (f"No actionable findings for {head[:7]}.", False),
                                  (f"No findings for {head[:-1]}.", False)):
                with self.subTest(trace=(trace_base, trace_head), verdict=verdict):
                    variant = decorated.replace(f"No findings for {head}.", verdict)
                    self.assertEqual(MODULE._bot_review_is_acceptable({**review, "body": variant}, head), accepted and full)
        for change in (
            {"user": {"login": "pr-author"}},
            {"body": body.replace(head, "d" * 40)},
            {"body": body.replace(f"No findings for {head}.", f"> No findings for {head}.")},
            {"body": body.replace("independent static inspection", "incomplete static inspection")},
            {"body": body.replace("`git diff --check` passed", "`git diff --check` failed")},
            {"body": body.replace("I did not execute", "I did execute")},
            {"body": body.replace("duplication detection", "duplication detection; an unsafe write remains")},
            {"body": body + "\n\nAn unsafe write remains."},
            {"body": body.replace("I used read-only inspection.", f"No findings for {'d' * 40}.")},
            {"body": body.replace("**Inspection limits:**", "<div>Inspection limits:</div>")},
        ):
            with self.subTest(change=change):
                self.assertFalse(MODULE._bot_review_is_acceptable({**review, **change}, head))

    def test_untrusted_markers_and_sha256_quota_do_not_block_ordinary_clearance(self) -> None:
        """Ignore untrusted repair markers and quota notices when quorum is met."""
        for length in (40, 64):
            head = "a" * length
            review = {"state": "COMMENTED", "commit_id": head,
                      "user": {"login": "coderabbitai[bot]"}, "body": f"No findings for {head}"}
            comments = [{"user": {"login": "pr-author"}, "body": "pr-repair-endorsement/v1\n{}"},
                        {"user": {"login": "chatgpt-codex-connector[bot]"}, "body": f"quota exceeded for {head}"}]
            with (patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0}, None)),
                  patch.object(MODULE, "review_comments", return_value=([], None)),
                  patch.object(MODULE, "issue_comments", return_value=(comments, None)),
                  patch.object(MODULE, "review_requirement", return_value={"risk_tier": "ordinary", "required_bot_review_count": 1}),
                  patch.object(MODULE, "repair_endorsement_lane", return_value={"status": "blocked"}) as repair):
                pr = {"number": 7, "reviews": [review], "author": {"login": "pr-author"}}
                self.assertEqual(MODULE.reviews_lane(Path.cwd(), pr, head)["status"], "pass")
                repair.assert_not_called()
                comments[0]["user"]["login"] = "coderabbitai[bot]"
                self.assertEqual(MODULE.reviews_lane(Path.cwd(), pr, head)["status"], "blocked")
                repair.assert_called_once()

    def test_review_blocker_diagnostics_do_not_grant_clearance(self) -> None:
        """Classify outstanding evidence without treating diagnostic labels as clearance."""
        head = "a" * 40
        for state, body, source, category in (
            ("COMMENTED", "No actionable comments. Minimal risk.", "review", "unrecognised_verdict_format"),
            ("COMMENTED", "Unsafe write discards user changes", "review", "unrecognised_verdict_format"),
            ("CHANGES_REQUESTED", "", "review", "changes_requested"),
            ("COMMENTED", "Unsafe write discards user changes", "inline", "inline_review_comment"),
        ):
            with self.subTest(state=state, body=body, source=source):
                entry = {"state": state, "commit_id": head,
                         "user": {"login": "coderabbitai[bot]"}, "body": body,
                         "submitted_at": "2026-09-14T10:00:00Z",
                         "created_at": "2026-09-14T10:00:00Z"}
                pr = {"number": 7, "reviews": [entry] if source == "review" else []}
                with (patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0}, None)),
                      patch.object(MODULE, "review_comments", return_value=([entry] if source == "inline" else [], None)),
                      patch.object(MODULE, "issue_comments", return_value=([], None)),
                      patch.object(MODULE, "review_requirement", return_value={
                          "risk_tier": "ordinary", "required_bot_review_count": 1})):
                    result = MODULE.reviews_lane(Path.cwd(), pr, head)
                self.assertEqual(result["status"], "fail")
                self.assertEqual(result["details"]["risk_tier"], "ordinary")
                self.assertEqual(result["details"]["qualifying_bot_reviewers"], [])
                self.assertEqual(result["details"]["remaining_bot_review_count"], 1)
                self.assertEqual(result["details"]["outstanding_bot_concerns"], ["CodeRabbit"])
                self.assertEqual(result["details"]["review_blocker_categories"], {"CodeRabbit": [category]})
                guidance = result["details"]["next_action"]
                self.assertIn(f"No findings for {head}.", guidance)
                self.assertIn("authorization", guidance)
                self.assertIn("CodeRabbit", guidance)
                self.assertNotIn("ask the same reviewer", guidance)
                if category == "unrecognised_verdict_format":
                    self.assertIn("may contain findings", result["evidence"])
                else:
                    self.assertNotIn("may contain findings", result["evidence"])

    def test_coderabbit_narrative_hint_keeps_the_review_blocked(self) -> None:
        head = "a" * 40
        template = ("<!-- coderabbit-ai-generated:v1 -->\n"
                    "<!-- This is an auto-generated comment: summarize by coderabbit.ai -->\n"
                    f"Review for {head}.\n"
                    "<!-- walkthrough_start -->{content}<!-- walkthrough_end -->")
        entry = {"id": 42, "user": {"login": "coderabbitai[bot]", "type": "Bot", "id": 7},
                 "created_at": "2026-09-14T10:00:00Z", "updated_at": "2026-09-14T10:00:00Z"}
        pr = {"number": 7, "reviews": [], "author": {"login": "author"}}
        with (patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0}, None)),
              patch.object(MODULE, "review_comments", return_value=([], None)),
              patch.object(MODULE, "codex_completion_review", return_value=(None, None)),
              patch.object(MODULE, "coderabbit_completion_review", return_value=(None, None)),
              patch.object(MODULE, "review_requirement", return_value={
                  "risk_tier": "ordinary", "required_bot_review_count": 1})):
            for content in ("A summary of the change.", "An unsafe write remains.", ""):
                with self.subTest(content=content), patch.object(
                    MODULE, "issue_comments", return_value=([{**entry, "body": template.format(content=content)}], None)
                ):
                    result = MODULE.reviews_lane(Path.cwd(), pr, head)
                    self.assertEqual(result["status"], "fail")
                    self.assertEqual(result["details"]["outstanding_bot_concerns"], ["CodeRabbit"])
                    categories = result["details"]["review_blocker_categories"]["CodeRabbit"]
                    self.assertIn("unrecognised_verdict_format", categories)
                    self.assertEqual("coderabbit_nonempty_review_sections" in categories, bool(content))

    def test_concern_guidance_includes_reviewers_missing_from_required_high_risk_quorum(self) -> None:
        head = "a" * 40
        concern = {
            "state": "COMMENTED",
            "commit_id": head,
            "user": {"login": "coderabbitai[bot]"},
            "body": "The path can discard unrelated user data.",
            "submitted_at": "2026-09-14T10:00:00Z",
        }
        pr = {"number": 7, "reviews": [concern]}
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=([], None)),
            patch.object(MODULE, "review_requirement", return_value={
                "risk_tier": "high", "required_bot_review_count": 2}),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)

        self.assertEqual(result["status"], "fail")
        self.assertEqual(result["details"]["outstanding_bot_concerns"], ["CodeRabbit"])
        guidance = result["details"]["next_action"]
        self.assertIn("CodeRabbit", guidance)
        self.assertIn("Codex", guidance)

    def test_clearance_guidance_names_missing_reviewer_without_repeating_cleared_one(self) -> None:
        head = "a" * 40
        coderabbit = {
            "state": "COMMENTED",
            "commit_id": head,
            "user": {"login": "coderabbitai[bot]"},
            "body": f"No findings for {head}",
            "submitted_at": "2026-09-14T10:00:00Z",
        }
        pr = {"number": 7, "reviews": [coderabbit]}
        with (patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0}, None)),
              patch.object(MODULE, "review_comments", return_value=([], None)),
              patch.object(MODULE, "issue_comments", return_value=([], None)),
              patch.object(MODULE, "review_requirement", return_value={
                  "risk_tier": "high", "required_bot_review_count": 2})):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "fail")
        guidance = result["details"]["next_action"]
        self.assertIn("Codex", guidance)
        self.assertNotIn("CodeRabbit", guidance)
        self.assertIn(
            "do not repeat a reviewer who already provided current-head clearance unless that reviewer subsequently raised an outstanding concern",
            guidance,
        )

    def test_ordinary_missing_bot_quorum_requests_only_one_reviewer(self) -> None:
        head = "a" * 40
        pr = {"number": 7, "reviews": []}
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=([], None)),
            patch.object(MODULE, "review_requirement", return_value={
                "risk_tier": "ordinary", "required_bot_review_count": 1}),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)

        self.assertEqual(result["status"], "fail")
        guidance = result["details"]["next_action"]
        self.assertIn("CodeRabbit", guidance)
        self.assertNotIn("Codex", guidance)

    def test_missing_reviewer_is_preferred_over_provider_with_quota_failure(self) -> None:
        head = "a" * 40
        unavailable = {
            "state": "COMMENTED",
            "commit_id": head,
            "user": {"login": "coderabbitai[bot]"},
            "body": "Review rate limited.",
        }
        pr = {"number": 7, "reviews": [unavailable]}
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=([], None)),
            patch.object(MODULE, "review_requirement", return_value={
                "risk_tier": "ordinary", "required_bot_review_count": 1}),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)

        self.assertEqual(result["status"], "fail")
        guidance = result["details"]["next_action"]
        self.assertIn("Codex", guidance)
        self.assertNotIn("CodeRabbit", guidance)

    def test_reviewers_for_clearance_table_driven(self) -> None:
        cases = (
            ("owner", (["CodeRabbit"], set(), 1, set()), ["CodeRabbit"]),
            ("unseen-first", ([], set(), 1, {"coderabbitai"}), ["Codex"]),
            ("high-risk", ([], {"coderabbitai"}, 2, {"coderabbitai"}), ["Codex"]),
            (
                "concern-plus-shortfall",
                (["CodeRabbit"], set(), 2, {"coderabbitai"}),
                ["CodeRabbit", "Codex"],
            ),
        )

        for name, arguments, expected in cases:
            with self.subTest(case=name):
                self.assertEqual(
                    MODULE.reviewers_for_clearance(*arguments),
                    expected,
                )

    def test_qualifying_bot_with_outstanding_concern_is_still_requested(self) -> None:
        head = "a" * 40
        reviewer = {"login": "coderabbitai[bot]"}
        no_findings = {
            "state": "COMMENTED",
            "commit_id": head,
            "user": reviewer,
            "body": f"No findings for {head}",
            "submitted_at": "2026-09-14T10:00:00Z",
        }
        inline_finding = {
            "commit_id": head,
            "user": reviewer,
            "body": "The reviewer still has an unresolved finding.",
            "created_at": "2026-09-14T10:00:00Z",
        }
        pr = {"number": 7, "reviews": [no_findings]}
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0}, None)),
            patch.object(MODULE, "review_comments", return_value=([inline_finding], None)),
            patch.object(MODULE, "issue_comments", return_value=([], None)),
            patch.object(MODULE, "review_requirement", return_value={
                "risk_tier": "high", "required_bot_review_count": 2}),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)

        self.assertEqual(result["status"], "fail")
        self.assertEqual(result["details"]["outstanding_bot_concerns"], ["CodeRabbit"])
        guidance = result["details"]["next_action"]
        self.assertIn("CodeRabbit", guidance)
        self.assertIn("Codex", guidance)
        self.assertIn(
            "unless that reviewer subsequently raised an outstanding concern",
            guidance,
        )

    def test_risk_lookup_failure_preserves_known_concern_diagnostic(self) -> None:
        head = "a" * 40
        formal_blocker = {
            "state": "CHANGES_REQUESTED",
            "commit_id": head,
            "user": {"login": "coderabbitai[bot]"},
            "body": "",
            "submitted_at": "2026-09-14T10:00:00Z",
        }
        pr = {"number": 7, "reviews": [formal_blocker]}
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=([], None)),
            patch.object(MODULE, "review_requirement", side_effect=ValueError("base unavailable")),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)

        self.assertEqual(result["status"], "blocked")
        self.assertIn("known bot concerns: CodeRabbit=CHANGES_REQUESTED", result["evidence"])
        self.assertEqual(result["details"]["outstanding_bot_concerns"], ["CodeRabbit"])
        self.assertEqual(
            result["details"]["review_blocker_categories"],
            {"CodeRabbit": ["changes_requested"]},
        )
        self.assertIn("CodeRabbit", result["details"]["next_action"])

    def test_no_findings_comment_does_not_clear_hosted_changes_requested(self) -> None:
        """Keep hosted changes requested blocking until a formal review clears them."""
        head = "a" * 40
        reviewer = {"login": "coderabbitai[bot]"}
        request = {"user": reviewer, "state": "CHANGES_REQUESTED", "commit_id": head,
                   "body": "Fix the unsafe write", "submitted_at": "2026-09-14T10:00:00Z"}
        reply = {"user": reviewer, "body": (
            "<!-- This is an auto-generated reply by CodeRabbit -->\n\n"
            f"@jscraik\n\nNo findings for {head}.\n\n"
            "_You are interacting with an AI system._"),
                 "created_at": "2026-09-14T11:00:00Z"}
        pr = {"number": 7, "reviews": [request], "reviewDecision": "CHANGES_REQUESTED"}
        with (patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0}, None)),
              patch.object(MODULE, "review_comments", return_value=([], None)),
              patch.object(MODULE, "issue_comments", return_value=([], None)) as comments,
              patch.object(MODULE, "review_requirement", return_value={"risk_tier": "ordinary", "required_bot_review_count": 1})):
            initial = MODULE.reviews_lane(Path.cwd(), pr, head)
            self.assertEqual(initial["status"], "fail")
            guidance = initial["details"]["next_action"]
            self.assertIn("CHANGES_REQUESTED", guidance)
            self.assertIn("formal review", guidance)
            self.assertIn("separately authorized dismissal", guidance)
            comments.return_value = ([reply], None)
            still_blocked = MODULE.reviews_lane(Path.cwd(), pr, head)
            self.assertEqual(still_blocked["status"], "fail")
            self.assertIn("CHANGES_REQUESTED", still_blocked["evidence"])
            guidance = still_blocked["details"]["next_action"]
            self.assertIn("formal review", guidance)
            self.assertIn(f"Review current head {head}", guidance)
            self.assertIn(f"No findings for {head}.", guidance)
            pr["reviews"].append({**request, "state": "APPROVED", "body": reply["body"],
                                  "submitted_at": "2026-09-14T12:00:00Z"})
            pr["reviewDecision"] = "APPROVED"
            self.assertEqual(MODULE.reviews_lane(Path.cwd(), pr, head)["status"], "pass")

    def test_review_diagnostics_exclude_cleared_events_and_keep_later_unknown_text(self) -> None:
        """Exclude cleared concerns while retaining subsequent unrecognised prose."""
        head = "a" * 40
        base = {"commit_id": head, "user": {"login": "coderabbitai[bot]"}}
        reviews = [
            {**base, "state": "CHANGES_REQUESTED", "body": "Fix the write",
             "submitted_at": "2026-09-14T10:00:00Z"},
            {**base, "state": "COMMENTED", "body": f"No findings for {head}",
             "submitted_at": "2026-09-14T11:00:00Z"},
        ]
        with (patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0}, None)),
              patch.object(MODULE, "review_comments", return_value=([], None)),
              patch.object(MODULE, "issue_comments", return_value=([], None)),
              patch.object(MODULE, "review_requirement", return_value={"risk_tier": "ordinary", "required_bot_review_count": 1})):
            pr = {"number": 7, "reviews": reviews}
            self.assertEqual(MODULE.reviews_lane(Path.cwd(), pr, head)["status"], "pass")
            reviews.append({**base, "state": "COMMENTED", "body": "Looks good overall",
                            "submitted_at": "2026-09-14T12:00:00Z"})
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
            self.assertEqual(result["status"], "fail")
            self.assertEqual(result["details"]["review_blocker_categories"],
                             {"CodeRabbit": ["unrecognised_verdict_format"]})

    def test_previous_head_finding_blocks_other_bots_ordinary_clearance(self) -> None:
        """Keep earlier findings blocking despite another bot's current-head clearance."""
        head, old = "a" * 40, "b" * 40
        concern = {"state": "COMMENTED", "commit_id": old,
                   "user": {"login": "chatgpt-codex-connector[bot]"},
                   "body": "An unsafe write discards user changes",
                   "submitted_at": "2026-09-11T10:00:00Z"}
        clear = {"state": "COMMENTED", "commit_id": head,
                 "user": {"login": "coderabbitai[bot]"},
                 "body": f"No findings for {head}", "submitted_at": "2026-09-11T11:00:00Z"}
        pr = {"number": 7, "reviews": [concern, clear]}
        with (patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0}, None)),
              patch.object(MODULE, "review_comments", return_value=([], None)),
              patch.object(MODULE, "issue_comments", return_value=([], None)),
              patch.object(MODULE, "review_requirement", return_value={
                  "risk_tier": "ordinary", "required_bot_review_count": 1})):
            self.assertEqual(MODULE.reviews_lane(Path.cwd(), pr, head)["status"], "fail")
            original_body = concern["body"]
            for body, state, sha, expected in (
                ("Looks good!", "COMMENTED", old, "pass"),
                ("LGTM", "COMMENTED", old, "pass"),
                ("Looks good except for the unsafe write", "COMMENTED", old, "fail"),
                ("Looks good!", "CHANGES_REQUESTED", old, "fail"),
                ("Looks good!", "COMMENTED", head, "fail"),
            ):
                with self.subTest(body=body, state=state, sha=sha):
                    concern.update(body=body, state=state, commit_id=sha)
                    self.assertEqual(MODULE.reviews_lane(Path.cwd(), pr, head)["status"], expected)
            concern.update(body=original_body, state="COMMENTED", commit_id=old)
            pr["reviews"].append({**clear, "user": concern["user"]})
            self.assertEqual(MODULE.reviews_lane(Path.cwd(), pr, head)["status"], "pass")

    def test_standalone_clearance_does_not_misclassify_security_discussion(self) -> None:
        head = "a" * 40
        self.assertTrue(MODULE._bot_review_has_blocked_response("authentication error while reviewing"))
        for discussion in (
            "HTTP 401 responses are correctly handled",
            "authentication error handling is correct and unauthorized access is prevented",
            "authentication failure tests pass and unauthorized access is prevented",
            "the code correctly returns HTTP 401 for unauthenticated callers",
            "the diff improves error handling",
        ):
            with self.subTest(discussion=discussion):
                body = f"No findings for {head}; {discussion}"
                # Benign discussion is not a service error, but arbitrary prose
                # cannot be machine-certified as an unambiguous clearance.
                self.assertFalse(MODULE._bot_review_has_blocked_response(body))
                comments = [{"user": {"login": login}, "body": body if index == 0 else f"No findings for {head}"}
                            for index, login in enumerate(("coderabbitai", "chatgpt-codex-connector"))]
                with (
                    patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0}, None)),
                    patch.object(MODULE, "review_comments", return_value=([], None)),
                    patch.object(MODULE, "issue_comments", return_value=(comments, None)),
                ):
                    self.assertEqual(MODULE.reviews_lane(Path.cwd(), {"number": 7, "reviews": [{"state": "COMMENTED", "commit_id": head,
                        "user": {"login": "coderabbitai[bot]"}, "body": f"No findings for {head}"}]}, head)["status"], "fail")
                    comments[0]["body"] = f"No findings for {head}"
                    self.assertEqual(MODULE.reviews_lane(Path.cwd(), {"number": 7, "reviews": [{"state": "COMMENTED", "commit_id": head,
                        "user": {"login": "coderabbitai[bot]"}, "body": f"No findings for {head}"}]}, head)["status"], "pass")

    def test_hosted_pr_reads_every_formal_review_page(self) -> None:
        pages = [[{"user": {"login": "coderabbitai[bot]"}, "state": "COMMENTED", "body": "earlier concern"}],
                 [{"user": {"login": "chatgpt-codex-connector[bot]"}, "state": "COMMENTED", "body": "later response"}]]
        outputs = [json.dumps({"number": 7, "url": "https://github.com/o/r/pull/7", "reviews": []}), json.dumps({"nameWithOwner": "o/r"}), json.dumps(pages)]
        with (
            patch.object(MODULE, "run_command", side_effect=[MODULE.subprocess.CompletedProcess([], 0, raw, "") for raw in outputs]) as command,
            patch.object(MODULE, "required_checks_snapshot", return_value=({"digest": "d" * 64}, [], None)),
        ):
            pr, error = MODULE.gh_pr(Path.cwd(), number=7)
        self.assertIsNone(error)
        self.assertEqual(pr["reviews"], pages[0] + pages[1])
        self.assertEqual(
            command.call_args_list[0].args[0][:4], ["gh", "pr", "view", "7"]
        )
        self.assertEqual(command.call_args.args[0], ["gh", "api", "repos/o/r/pulls/7/reviews", "--hostname", "github.com", "--paginate", "--slurp"])

    def test_worker_pr_lookup_uses_bound_repository_and_ignores_cli_default(self) -> None:
        response = {
            "number": 7, "html_url": "https://github.com/owner/sdk/pull/7",
            "head": {"ref": "42", "repo": {"full_name": "owner/sdk"}},
            "base": {"repo": {"full_name": "owner/sdk"}},
        }

        def hosted_response(argv, *_args, **_kwargs):
            self.assertEqual(argv[:7], ["gh", "api", "--hostname", "github.com", "--method", "GET",
                                        "repos/owner/sdk/pulls"])
            self.assertIn("head=owner:42", argv)
            return MODULE.subprocess.CompletedProcess(argv, 0, json.dumps([response]), "")

        with (
            patch.object(MODULE._scope, "readiness_repository", return_value="owner/sdk"),
            patch.object(MODULE, "git", return_value="42"),
            patch.object(MODULE, "run_command", side_effect=hosted_response),
            patch.object(MODULE, "repository_slug", side_effect=AssertionError("CLI default used")),
        ):
            pr, error = MODULE.gh_pr(Path.cwd())
            self.assertIsNone(error)
            self.assertEqual(pr, {"number": 7, "url": response["html_url"]})
            response["head"]["repo"]["full_name"] = "fork/sdk"
            pr, error = MODULE.gh_pr(Path.cwd())
            self.assertIsNone(pr)
            self.assertIn("outside the bound branch or repository", error)

    def test_review_inventory_rejects_failed_or_malformed_pages(self) -> None:
        for raw, code in (("[]", 0), ("{}", 0), ('[[null]]', 0), ('[[{}]]', 0),
                          ('[[{"user":{"login":"bot"},"body":5}]]', 0), ('[[]]', 1), ("partial", 1)):
            with self.subTest(raw=raw, code=code), patch.object(MODULE, "run_command",
                return_value=MODULE.subprocess.CompletedProcess([], code, raw, "")):
                entries, error = MODULE.review_inventory_collection(Path.cwd(), "repos/o/r/pulls/7/reviews")
                self.assertEqual(entries, [])
                self.assertIsNotNone(error)
        with patch.object(MODULE, "run_command", return_value=MODULE.subprocess.CompletedProcess([], 0, "[[]]", "")):
            self.assertEqual(MODULE.review_inventory_collection(Path.cwd(), "repos/o/r/pulls/7/reviews"), ([], None))

    def test_body_bound_concerns_require_later_bound_clearance_for_both_sources(self) -> None:
        head = "a" * 40
        good = [{"state": "COMMENTED", "commit_id": head, "user": {"login": login},
                 "body": f"No findings for {head}", "submitted_at": "2026-09-11T10:00:00Z"}
                for login in ("coderabbitai", "chatgpt-codex-connector")]
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)) as inline,
            patch.object(MODULE, "issue_comments", return_value=([], None)),
        ):
            for kind in ("review", "inline"):
                for binding in (head, f"commit {head[:8]}"):
                    with self.subTest(kind=kind, binding=binding):
                        finding = {"state": "COMMENTED", "user": good[1]["user"],
                                   "body": f"A substantive finding remains for {binding}",
                                   "submitted_at": "2026-09-11T11:00:00Z", "created_at": "2026-09-11T11:00:00Z"}
                        reviews = good + ([finding] if kind == "review" else [])
                        inline.return_value = ([finding] if kind == "inline" else [], None)
                        pr = {"number": 7, "reviews": reviews}
                        self.assertEqual(MODULE.reviews_lane(Path.cwd(), pr, head)["status"], "fail")
                        pr["reviews"] = reviews + [{**finding, "body": f"No findings for {head}", "submitted_at": "2026-09-11T12:00:00Z"}]
                        self.assertEqual(MODULE.reviews_lane(Path.cwd(), pr, head)["status"], "fail")
                        pr["reviews"] = reviews + [{**good[1], "submitted_at": "2026-09-11T13:00:00Z"}]
                        self.assertEqual(MODULE.reviews_lane(Path.cwd(), pr, head)["status"], "pass")

    @staticmethod
    def _review_thread_page(
        nodes: list[dict[str, object]],
        *,
        has_next_page: object,
        end_cursor: object,
    ) -> str:
        return json.dumps(
            {
                "data": {
                    "repository": {
                        "pullRequest": {
                            "reviewThreads": {
                                "pageInfo": {
                                    "hasNextPage": has_next_page,
                                    "endCursor": end_cursor,
                                },
                                "nodes": nodes,
                            }
                        }
                    }
                }
            }
        )

    def test_review_threads_reads_every_page_beyond_one_hundred_threads(self) -> None:
        first_page = self._review_thread_page(
            [
                {"id": f"PRRT_{index}", "isResolved": index != 99}
                for index in range(100)
            ],
            has_next_page=True,
            end_cursor="cursor-100",
        )
        second_page = self._review_thread_page(
            [{"id": "PRRT_100", "isResolved": False}],
            has_next_page=False,
            end_cursor="cursor-101",
        )
        responses = [
            MODULE.subprocess.CompletedProcess([], 0, first_page, ""),
            MODULE.subprocess.CompletedProcess([], 0, second_page, ""),
        ]

        with (
            patch.object(MODULE, "repository_slug", return_value=("jscraik/configs", None)),
            patch.object(MODULE, "run_command", side_effect=responses) as run,
        ):
            result, error = MODULE.review_threads(Path.cwd(), 7, "a" * 40)

        self.assertIsNone(error)
        self.assertEqual(result["unresolved_threads"], 2)
        self.assertEqual(
            result["unresolved_thread_ids"], ["PRRT_100", "PRRT_99"]
        )
        self.assertEqual(result["fetched_threads"], 101)
        self.assertEqual(result["pages"], 2)
        self.assertFalse(result["truncated"])
        first_command = run.call_args_list[0].args[0]
        second_command = run.call_args_list[1].args[0]
        self.assertNotIn("cursor=cursor-100", first_command)
        self.assertIn("cursor=cursor-100", second_command)

    def test_review_threads_only_records_resolved_reply_nodes_on_the_exact_head(self):
        head = 'a' * 40
        nodes = [
            {'id': f'thread-{index}', 'isResolved': resolved,
             'comments': {'nodes': [{'id': f'reply-{index}', 'commit': {'oid': sha}}]}}
            for index, (resolved, sha) in enumerate(((True, head), (False, head), (True, 'b' * 40)))
        ]
        result = subprocess.CompletedProcess([], 0, self._review_thread_page(nodes, has_next_page=False, end_cursor=None), '')
        with (patch.object(MODULE, 'repository_slug', return_value=('owner/repo', None)),
              patch.object(MODULE, 'run_command', return_value=result)):
            evidence, error = MODULE.review_threads(Path.cwd(), 7, head)
        self.assertIsNone(error)
        self.assertEqual(evidence['resolved_thread_reply_nodes'], ['reply-0'])
        self.assertEqual(evidence['unresolved_thread_ids'], ['thread-1'])

    def test_review_threads_stops_after_exactly_one_full_page(self) -> None:
        response = self._review_thread_page(
            [
                {"id": f"PRRT_{index}", "isResolved": True}
                for index in range(100)
            ],
            has_next_page=False,
            end_cursor="cursor-100",
        )

        with (
            patch.object(MODULE, "repository_slug", return_value=("jscraik/configs", None)),
            patch.object(
                MODULE,
                "run_command",
                return_value=MODULE.subprocess.CompletedProcess([], 0, response, ""),
            ) as run,
        ):
            result, error = MODULE.review_threads(Path.cwd(), 7, "a" * 40)

        self.assertIsNone(error)
        self.assertEqual(result["fetched_threads"], 100)
        self.assertEqual(result["pages"], 1)
        self.assertFalse(result["truncated"])
        run.assert_called_once()

    def test_review_threads_fails_closed_when_a_later_page_request_fails(self) -> None:
        first_page = self._review_thread_page(
            [{"id": "PRRT_one", "isResolved": True}],
            has_next_page=True,
            end_cursor="cursor-1",
        )
        responses = [
            MODULE.subprocess.CompletedProcess([], 0, first_page, ""),
            MODULE.subprocess.CompletedProcess([], 1, "", "later page unavailable"),
        ]

        with (
            patch.object(MODULE, "repository_slug", return_value=("jscraik/configs", None)),
            patch.object(MODULE, "run_command", side_effect=responses),
        ):
            result, error = MODULE.review_threads(Path.cwd(), 7, "a" * 40)

        self.assertEqual(result, {})
        self.assertIn("page 2", error or "")
        self.assertIn("later page unavailable", error or "")

    def test_review_threads_fails_closed_when_next_page_cursor_is_missing(self) -> None:
        response = self._review_thread_page(
            [{"id": "PRRT_one", "isResolved": True}],
            has_next_page=True,
            end_cursor=None,
        )

        with (
            patch.object(MODULE, "repository_slug", return_value=("jscraik/configs", None)),
            patch.object(
                MODULE,
                "run_command",
                return_value=MODULE.subprocess.CompletedProcess([], 0, response, ""),
            ),
        ):
            result, error = MODULE.review_threads(Path.cwd(), 7, "a" * 40)

        self.assertEqual(result, {})
        self.assertIn("missing endCursor", error or "")

    def test_review_threads_fails_closed_when_cursor_repeats(self) -> None:
        first_page = self._review_thread_page([], has_next_page=True, end_cursor="cursor-1")
        second_page = self._review_thread_page([], has_next_page=True, end_cursor="cursor-1")
        responses = [
            MODULE.subprocess.CompletedProcess([], 0, first_page, ""),
            MODULE.subprocess.CompletedProcess([], 0, second_page, ""),
        ]

        with (
            patch.object(MODULE, "repository_slug", return_value=("jscraik/configs", None)),
            patch.object(MODULE, "run_command", side_effect=responses),
        ):
            result, error = MODULE.review_threads(Path.cwd(), 7, "a" * 40)

        self.assertEqual(result, {})
        self.assertIn("repeated endCursor", error or "")

    def test_review_threads_rejects_malformed_pagination_metadata(self) -> None:
        response = self._review_thread_page([], has_next_page="yes", end_cursor=None)

        with (
            patch.object(MODULE, "repository_slug", return_value=("jscraik/configs", None)),
            patch.object(
                MODULE,
                "run_command",
                return_value=MODULE.subprocess.CompletedProcess([], 0, response, ""),
            ),
        ):
            result, error = MODULE.review_threads(Path.cwd(), 7, "a" * 40)

        self.assertEqual(result, {})
        self.assertIn("hasNextPage must be boolean", error or "")

    def test_review_thread_page_rejects_even_empty_errors(self) -> None:
        payload = json.loads(self._review_thread_page([], has_next_page=False, end_cursor=None))
        self.assertIsNone(MODULE._parse_review_thread_page(json.dumps(payload), 1)[3])
        for errors in ([], [{"message": "provider error"}]):
            with self.subTest(errors=errors):
                payload["errors"] = errors
                result = MODULE._parse_review_thread_page(json.dumps(payload), 1)
                self.assertIn("contained GraphQL errors", result[3] or "")

    def test_review_threads_rejects_partial_graphql_errors(self) -> None:
        payload = json.loads(
            self._review_thread_page(
                [{"id": "PRRT_one", "isResolved": False}],
                has_next_page=False,
                end_cursor=None,
            )
        )
        payload["errors"] = [{"message": "partial provider response"}]

        with (
            patch.object(MODULE, "repository_slug", return_value=("jscraik/configs", None)),
            patch.object(
                MODULE,
                "run_command",
                return_value=MODULE.subprocess.CompletedProcess(
                    [], 0, json.dumps(payload), ""
                ),
            ),
        ):
            result, error = MODULE.review_threads(Path.cwd(), 7, "a" * 40)

        self.assertEqual(result, {})
        self.assertIn("contained GraphQL errors", error or "")

    def test_review_threads_rejects_unknown_thread_identity_or_state(self) -> None:
        invalid_nodes = (
            ({"isResolved": False}, "id must be a nonempty string"),
            ({"id": "", "isResolved": False}, "id must be a nonempty string"),
            ({"id": 7, "isResolved": False}, "id must be a nonempty string"),
            ({"id": "x" * 257, "isResolved": False}, "id must be a nonempty string"),
            ({"id": "PRRT_one"}, "isResolved must be boolean"),
            ({"id": "PRRT_one", "isResolved": None}, "isResolved must be boolean"),
            ({"id": "PRRT_one", "isResolved": 0}, "isResolved must be boolean"),
            ({"id": "PRRT_one", "isResolved": "false"}, "isResolved must be boolean"),
        )
        for node, expected in invalid_nodes:
            response = self._review_thread_page(
                [node], has_next_page=False, end_cursor=None
            )
            with (
                self.subTest(node=node),
                patch.object(
                    MODULE, "repository_slug", return_value=("jscraik/configs", None)
                ),
                patch.object(
                    MODULE,
                    "run_command",
                    return_value=MODULE.subprocess.CompletedProcess([], 0, response, ""),
                ),
            ):
                result, error = MODULE.review_threads(Path.cwd(), 7, "a" * 40)

                self.assertEqual(result, {})
                self.assertIn(expected, error or "")

    def test_review_thread_parser_requires_typed_containers(self) -> None:
        invalid_payloads = (
            ([], "response must be an object"),
            ({"data": []}, "data must be an object"),
            ({"data": {"repository": []}}, "repository must be an object"),
            (
                {"data": {"repository": {"pullRequest": []}}},
                "pullRequest must be an object",
            ),
            (
                {
                    "data": {
                        "repository": {"pullRequest": {"reviewThreads": []}}
                    }
                },
                "reviewThreads must be an object",
            ),
        )
        for payload, expected in invalid_payloads:
            with self.subTest(expected=expected):
                nodes, has_next, cursor, error = MODULE._parse_review_thread_page(
                    json.dumps(payload), 1
                )

                self.assertEqual(nodes, [])
                self.assertFalse(has_next)
                self.assertIsNone(cursor)
                self.assertIn(expected, error or "")

    def test_receipt_rechecks_reject_partial_review_thread_responses(self) -> None:
        head = "a" * 40
        pr = {
            "headRefOid": head,
            "number": 7,
            "url": "https://github.com/jscraik/configs/pull/7",
            "reviewDecision": "APPROVED",
            "reviews": [
                {
                    "state": "APPROVED",
                    "commit_id": head,
                    "user": {"login": "reviewer", "type": "User"},
                }
            ],
        }
        for phase in ("update", "review_reconciliation"):
            target = "PRRT_one" if phase == "review_reconciliation" else None
            payload = json.loads(self._review_thread_page(
                [{"id": "PRRT_one", "isResolved": phase == "update"}],
                has_next_page=False, end_cursor=None))
            for errors in (None, [], [{"message": "partial provider response"}]):
                response = dict(payload)
                if errors is not None:
                    response["errors"] = errors
                with (
                    self.subTest(phase=phase, errors=errors),
                    patch.object(MODULE, "gh_pr", return_value=(pr, None)),
                    patch.object(MODULE, "phase_checks_lane", return_value={"status": "pass", "evidence": "checks pass"}),
                    patch.object(MODULE, "review_comments", return_value=([], None)),
                    patch.object(MODULE, "issue_comments", return_value=([], None)),
                    patch.object(MODULE, "repository_slug", return_value=("jscraik/configs", None)),
                    patch.object(MODULE, "run_command", return_value=MODULE.subprocess.CompletedProcess([], 0, json.dumps(response), "")),
                ):
                    error = MODULE.recheck_hosted_state(
                        Path.cwd(),
                        phase,
                        head,
                        expected_pr=7,
                        expected_repo="jscraik/configs",
                        expected_pr_url=pr["url"],
                        expected_thread_id=target,
                    )
                    if errors is None:
                        self.assertIsNone(error)
                    else:
                        self.assertIn("contained GraphQL errors", error or "")

    def test_schema_declares_phase_bound_reconciliation_authority(self) -> None:
        schema_path = MODULE_PATH.parents[1] / "schemas" / "pr-readiness.v1.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))

        self.assertIn("review_reconciliation", schema["properties"]["phase"]["enum"])
        self.assertIn("receipt", schema["required"])
        self.assertEqual(
            schema["properties"]["repo"]["properties"]["remote"],
            {"const": "origin"},
        )
        authority = schema["properties"]["authority"]["properties"]
        self.assertEqual(
            authority["allowed_mutations"]["enum"],
            [["review_thread_reply", "review_thread_resolve"], ["review_request_comment"]],
        )
        self.assertFalse(authority["acceptance_claims_proven"]["const"])

    def passing_receipt(self) -> dict:
        head = "a" * 40
        digest = hashlib.sha256(b"\n").hexdigest()
        payload = {
            "schema_version": MODULE.SCHEMA_VERSION,
            "status": "pass",
            "phase": "update",
            "checked_at": "2026-11-22T17:00:00Z",
            "repo": {
                "root": "/fixture/repository",
                "branch": "candidate",
                "head_sha": head,
                "base_branch": "main",
                "base_sha": head,
                "remote": "origin",
                "remote_base_sha": head,
                "remote_head_sha": head,
            },
            "lanes": {
                name: {"status": "pass", "evidence": f"{name} passed"}
                for name in MODULE.RECEIPT_LANES
            },
            "blockers": [],
            "evidence_refs": [f"head:{head}"],
            "receipt": {"path": ".tmp/pr-readiness.v1.json", "scope_digest": digest},
        }
        payload["lanes"]["scope"]["details"] = {"declared_paths": []}

        return payload

    def test_worker_update_recheck_requires_exact_requested_scope_and_preserves_receipt(self):
        payload = self.passing_receipt()
        head = payload['repo']['head_sha']
        payload['lanes']['scope']['details'] = {'declared_paths': ['README.md']}
        payload['receipt']['scope_digest'] = hashlib.sha256(b'README.md\n').hexdigest()
        payload['lanes']['pull_request']['details'] = {
            'number': 7, 'url': 'https://github.com/example/sdk/pull/7',
        }
        payload['lanes']['required_checks']['details'] = {'policy_digest': 'e' * 64}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            receipt = root / 'receipt.json'
            receipt.write_text(json.dumps(payload))
            before = (receipt.read_bytes(), receipt.stat().st_mtime_ns)
            scope = root / 'scope.txt'
            args = MODULE.argparse.Namespace(
                repo_root=root, remote='origin', phase='update', scope_file=scope,
                base='main', expected_base='main', expected_head='candidate',
                expected_repo='example/sdk', expected_pr=7, expected_thread_id=None,
                max_receipt_age=900,
            )
            with (
                patch.object(MODULE._scope, 'policy_repository_read', side_effect=lambda _root, file: file.read_bytes()),
                patch.object(MODULE._scope, 'readiness_repository', return_value='example/sdk'),
                patch.object(MODULE, 'resolve_root', return_value=root),
                patch.object(MODULE, 'current_worktree', return_value=('candidate', head, 'main', '.git', '.git')),
                patch.object(MODULE, 'dirty_lane', return_value={'status': 'pass'}),
                patch.object(MODULE, 'worktree_lane', return_value={'status': 'pass'}),
                patch.object(MODULE, 'remote_sha', return_value=head),
                patch.object(MODULE, 'changed_paths', return_value=['README.md']) as paths,
                patch.object(MODULE, 'recheck_hosted_state', return_value=None) as hosted,
            ):
                args.scope_file = None
                self.assertIn('requires the requested scope file', MODULE.validate_receipt(receipt, args)[1])
                hosted.assert_not_called()
                args.scope_file = scope
                scope.write_text('README.md\nextra.md\n')
                self.assertIn('requested scope does not match', MODULE.validate_receipt(receipt, args)[1])
                hosted.assert_not_called()
                scope.write_text('README.md\n')
                paths.return_value = []
                self.assertIn('current changes do not match', MODULE.validate_receipt(receipt, args)[1])
                hosted.assert_not_called()
                paths.return_value = ['README.md']
                self.assertEqual(MODULE.validate_receipt(receipt, args), (payload, None))
                hosted.assert_called_once()
            self.assertEqual((receipt.read_bytes(), receipt.stat().st_mtime_ns), before)

    def test_check_receipt_binds_requested_scope_without_refreshing_receipt(self):
        payload = self.passing_receipt()
        head = payload["repo"]["head_sha"]
        lanes = payload["lanes"]
        lanes["scope"]["details"]["declared_paths"] = ["source.py"]
        lanes["pull_request"]["details"] = {"number": 7, "url": "https://github.com/o/r/pull/7"}
        lanes["required_checks"]["details"] = {"policy_digest": "b" * 64}
        payload["receipt"]["scope_digest"] = hashlib.sha256(b"source.py\n").hexdigest()
        original = json.dumps(payload).encode()
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir).resolve()
            receipt = root / "receipt.json"
            scope_file = root / "scope.json"
            receipt.write_bytes(original)
            mtime = receipt.stat().st_mtime_ns
            argv = ["pr-readiness", "--phase", "update", "--check-receipt",
                    "--repo-root", str(root), "--receipt", str(receipt), "--expected-pr", "7"]
            for scope_text, status in ((None, 0), ('[" source.py ", "source.py"]', 0),
                                       ('["extra.py"]', 2), ("[]", 2), ("{", 2)):
                with (
                    self.subTest(scope_text=scope_text),
                    patch("sys.stdout", new_callable=io.StringIO) as output,
                    patch.object(MODULE, "resolve_root", return_value=root),
                    patch.object(MODULE, "current_worktree", return_value=("candidate", head, "main", ".git", ".git")),
                    patch.object(MODULE, "remote_sha", return_value=head),
                    patch.object(MODULE, "dirty_lane", return_value=MODULE.lane("pass", "clean")),
                    patch.object(MODULE, "worktree_lane", return_value=MODULE.lane("pass", "valid worktree")),
                    patch.object(MODULE, "changed_paths", return_value=["source.py"]),
                    patch.object(MODULE, "recheck_hosted_state", return_value=None) as recheck,
                    patch.object(MODULE._scope, "readiness_repository", return_value=None),
                    patch.object(MODULE, "repository_slug", return_value=("o/r", None)),
                    patch.object(MODULE._scope, "require_policy_repository_path"),
                    patch.object(MODULE._scope, "policy_repository_identity"),
                    patch.object(MODULE._scope, "require_policy_repository_identity"),
                    patch.object(MODULE._scope, "policy_repository_read", side_effect=lambda _, path: path.read_bytes()),
                ):
                    scope_args = []
                    if scope_text is not None:
                        scope_file.write_text(scope_text, encoding="utf-8")
                        scope_args = ["--scope-file", str(scope_file)]
                    with patch("sys.argv", argv + scope_args):
                        self.assertEqual(MODULE.main(), status, output.getvalue())
                    self.assertEqual(recheck.call_count, int(status == 0))
                    self.assertEqual(receipt.read_bytes(), original)
                    self.assertEqual(receipt.stat().st_mtime_ns, mtime)

    def test_published_receipt_schema_matches_python_validation(self):
        from jsonschema import Draft202012Validator

        schema = json.loads((MODULE_PATH.parents[1] / 'schemas/pr-readiness.v1.schema.json').read_text())
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema)
        for status, remote_head, scope_details, accepted in (
            ('pass', 'a' * 40, {'declared_paths': []}, True),
            ('pass', 'a' * 40, None, False),
            ('pass', 'a' * 40, {}, False),
            ('pass', None, {'declared_paths': []}, False),
            ('fail', None, {'declared_paths': []}, True),
            ('blocked', 'a' * 64, {'declared_paths': []}, True),
            ('fail', 'abc', {'declared_paths': []}, False),
            ('fail', 'a' * 40 + '\n', {'declared_paths': []}, False),
        ):
            with self.subTest(status=status, remote_head=remote_head, scope_details=scope_details):
                payload = self.passing_receipt()
                payload['status'] = status
                payload['repo']['remote_head_sha'] = remote_head
                if scope_details is None:
                    del payload['lanes']['scope']['details']
                else:
                    payload['lanes']['scope']['details'] = scope_details
                self.assertEqual(validator.is_valid(payload), accepted)
                self.assertEqual(MODULE.validate_receipt_schema(payload) is None, accepted)

        for field in ('remote_base_sha', 'remote_head_sha'):
            for status, value, accepted in (('fail', 'unknown', False), ('blocked', None, True),
                                             ('pass', None, False), ('blocked', 'a' * 64, True)):
                payload = self.passing_receipt()
                payload['status'] = status
                payload['repo'][field] = value
                with self.subTest(field=field, status=status, value=value):
                    self.assertEqual(validator.is_valid(payload), accepted)
                    self.assertEqual(MODULE.validate_receipt_schema(payload) is None, accepted)
        for paths, accepted in ((['z.py', 'a.py'], True), (['a.py', 'a.py'], False)):
            payload = self.passing_receipt()
            payload['lanes']['scope']['details']['declared_paths'] = paths
            with self.subTest(paths=paths):
                self.assertEqual(validator.is_valid(payload), accepted)
                self.assertEqual(MODULE.validate_receipt_schema(payload) is None, accepted)

    def test_receipt_schema_rejects_untrusted_remote_before_commands(self) -> None:
        payload = self.passing_receipt()
        self.assertIsNone(MODULE.validate_receipt_schema(payload))
        for remote in (
            "--upload-pack=./payload",
            "ext::./payload %S",
            "helper::payload",
            "upstream",
            "origin\n--upload-pack=./payload",
        ):
            with self.subTest(remote=remote):
                payload["repo"]["remote"] = remote
                self.assertEqual(
                    MODULE.validate_receipt_schema(payload),
                    "receipt repository remote must be origin",
                )
        payload["repo"]["remote"] = "--upload-pack=./payload"
        args = MODULE.argparse.Namespace(repo_root=Path.cwd(), remote="origin")
        with (
            patch.object(
                MODULE._scope,
                "policy_repository_read",
                return_value=json.dumps(payload).encode(),
            ),
            patch.object(MODULE, "resolve_root") as resolve_root,
            patch.object(MODULE, "hosted_remote_sha") as hosted_remote_sha,
        ):
            _receipt, error = MODULE.validate_receipt(Path("receipt.json"), args)
        self.assertEqual(error, "receipt repository remote must be origin")
        resolve_root.assert_not_called()
        hosted_remote_sha.assert_not_called()

        payload["repo"]["remote"] = "origin"
        payload["unexpected"] = True
        self.assertEqual(
            MODULE.validate_receipt_schema(payload),
            "receipt must contain exactly the required fields",
        )

    def test_remote_probe_accepts_only_origin_and_uses_hosted_api(self) -> None:
        head = "a" * 40
        with (
            patch.object(
                MODULE, "repository_slug", return_value=("upstream/repository", None)
            ) as repository_slug,
            patch.object(MODULE, 'run_command', return_value=subprocess.CompletedProcess(
                [], 0, 'git@github.com:example/repository.git\n', '')),
            patch.object(MODULE, "hosted_remote_sha", return_value=head) as hosted,
        ):
            self.assertEqual(MODULE.remote_sha(Path.cwd(), "origin", "main"), head)
            self.assertIsNone(
                MODULE.remote_sha(Path.cwd(), "--upload-pack=./payload", "main")
            )

        repository_slug.assert_not_called()
        hosted.assert_called_once_with(
            Path.cwd(), "example/repository", "main"
        )

    def test_reconciliation_selects_the_requested_pr_on_a_shared_branch(self):
        root = Path.cwd()
        args = MODULE.argparse.Namespace(phase="review_reconciliation", expected_pr=248)
        pr = {"number": 248, "state": "OPEN", "headRefName": "codex/shared", "baseRefName": "main", "isCrossRepository": False}
        sibling = dict(pr, number=249, baseRefName="codex/parent")
        with patch.object(MODULE, "gh_pr", side_effect=lambda _root, number=None: (pr if number == 248 else sibling, None)) as hosted:
            self.assertEqual(MODULE.readiness_pull_request(root, args), (pr, None))
            hosted.assert_called_once_with(root, number=248)
        for invalid in (sibling, dict(pr, state="MERGED"), dict(pr, isCrossRepository=True)):
            with self.subTest(pr=invalid), patch.object(MODULE, "gh_pr", return_value=(invalid, None)):
                selected, error = MODULE.readiness_pull_request(root, args)
                self.assertIsNone(selected)
                self.assertIn("exact open pull request", error)

    def test_reconciliation_does_not_fall_back_after_numbered_lookup_error(self):
        root = Path.cwd()
        args = MODULE.argparse.Namespace(phase="review_reconciliation", expected_pr=248)
        failure = (None, "numbered lookup failed")
        sibling = ({"number": 249, "state": "OPEN"}, None)
        with patch.object(MODULE, "gh_pr", side_effect=[failure, sibling]) as hosted:
            self.assertEqual(MODULE.readiness_pull_request(root, args), failure)
            hosted.assert_called_once_with(root, number=248)

    def test_worker_update_fetches_pr_195_by_number_and_blocks_after_merge(self):
        root = Path.cwd()
        head_branch = 'codex/atomic-judge-pid-markers'
        args = MODULE.argparse.Namespace(phase='update', expected_pr=195, expected_head=head_branch)
        pr = {'number': 195, 'state': 'OPEN', 'headRefName': head_branch, 'isCrossRepository': False}
        with (
            patch.object(MODULE._scope, 'readiness_repository', return_value='jscraik/skills-sdk'),
            patch.object(MODULE, 'gh_pr', return_value=(pr, None)) as hosted,
        ):
            self.assertEqual(MODULE.readiness_pull_request(root, args), (pr, None))
            hosted.assert_called_once_with(root, number=195)
            for change in ({'state': 'MERGED'}, {'number': 196}, {'headRefName': 'other'},
                           {'isCrossRepository': True}, {'isCrossRepository': None}):
                with self.subTest(change=change):
                    hosted.return_value = (pr | change, None)
                    selected, error = MODULE.readiness_pull_request(root, args)
                    self.assertIsNone(selected)
                    self.assertIn('exact open pull request', error)

    def test_scope_mismatch_retains_publishable_declared_scope(self):
        root, head, base = Path.cwd(), 'a' * 40, 'b' * 40
        args = MODULE.argparse.Namespace(repo_root=root, base='main', remote='origin',
            phase='create', scope_file=root / 'scope.txt', review_waiver_file=None)
        with patch.object(MODULE, 'resolve_root', return_value=root), \
                patch.object(MODULE, 'current_worktree', return_value=('codex/test', head, 'main', '.git', '.git')), \
                patch.object(MODULE, 'git', return_value=base), \
                patch.object(MODULE, 'remote_sha', side_effect=[base, head]), \
                patch.object(MODULE, 'run_command', return_value=subprocess.CompletedProcess([], 0, '', '')), \
                patch.object(MODULE, 'dirty_lane', return_value=MODULE.lane('pass', 'clean')), \
                patch.object(MODULE, 'worktree_lane', return_value=MODULE.lane('pass', 'registered')), \
                patch.object(MODULE, 'parse_scope', return_value=(['declared.py'], 'e' * 64)), \
                patch.object(MODULE, 'changed_paths', return_value=['outside.py']), \
                patch.object(MODULE, 'gh_pr', return_value=(None, None)), \
                patch.object(MODULE, 'default_receipt', return_value=root / 'receipt.json'):
            result = MODULE.build_result(args)
        self.assertEqual(result['status'], 'fail')
        self.assertEqual(result['lanes']['scope']['details']['declared_paths'], ['declared.py'])
        self.assertIn('scope_mismatch', [item['code'] for item in result['blockers']])
        self.assertIsNone(MODULE.validate_receipt_schema(result))
        args.lifecycle, args.receipt = None, root / 'receipt.json'
        args.export_review_clearance, args.check_receipt, args.write_receipt = False, False, True
        with patch.object(MODULE, 'parse_args', return_value=args), \
                patch.object(MODULE, 'resolve_root', return_value=root), \
                patch.object(MODULE._scope, 'require_policy_repository_path'), \
                patch.object(MODULE._scope, 'policy_repository_identity', return_value='identity'), \
                patch.object(MODULE._scope, 'require_policy_repository_identity'), \
                patch.object(MODULE, 'build_result', return_value=result), \
                patch.object(MODULE._scope, 'write_policy_repository_receipt') as write, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(MODULE.main(), 1)
            self.assertIn('scope_mismatch', [item['code'] for item in json.loads(output.getvalue())['blockers']])
            write.assert_called_once()

    def test_receipt_remote_recheck_uses_exact_hosted_branch(self) -> None:
        head = "a" * 40
        completed = subprocess.CompletedProcess(
            [],
            0,
            json.dumps({
                "ref": "refs/heads/candidate/topic",
                "object": {"type": "commit", "sha": head},
            }),
            "",
        )
        with patch.dict(os.environ, {'GH_HOST': 'enterprise.example'}), \
                patch.object(MODULE, "run_command", return_value=completed) as run:
            self.assertEqual(
                MODULE.hosted_remote_sha(
                    Path.cwd(), "example/repository", "candidate/topic"
                ),
                head,
            )

        run.assert_called_once_with(
            [
                "gh",
                "api",
                "repos/example/repository/git/ref/heads/candidate%2Ftopic",
                '--hostname', 'github.com',
            ],
            Path.cwd(),
            check=False,
        )

    def test_scope_digest_is_order_independent_and_repository_relative(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pr-scope-") as tmpdir:
            scope = Path(tmpdir) / "scope.txt"
            scope.write_text("b.txt\na.txt\na.txt\n", encoding="utf-8")

            paths, digest = MODULE.parse_scope(scope, Path(tmpdir))

        self.assertEqual(paths, ["a.txt", "b.txt"])
        self.assertEqual(len(digest or ""), 64)

    def test_scope_rejects_absolute_paths(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pr-scope-") as tmpdir:
            scope = Path(tmpdir) / "scope.txt"
            scope.write_text("/tmp/outside.txt\n", encoding="utf-8")

            paths, error = MODULE.parse_scope(scope, Path(tmpdir))

        self.assertEqual(paths, [])
        self.assertIn("repository-relative", error or "")

    def test_scope_result_classifies_digest_without_treating_errors_as_success(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pr-scope-") as tmpdir:
            scope = Path(tmpdir) / "scope.txt"
            scope.write_text("a.txt\n", encoding="utf-8")
            _paths, digest = MODULE.parse_scope(scope, Path(tmpdir))

        self.assertTrue(MODULE.is_scope_digest(digest))
        self.assertFalse(MODULE.is_scope_digest("scope path must stay repository-relative: /tmp/outside.txt"))

    def test_stack_requires_fresh_osv_after_restack(self):
        head = "a" * 40
        pr = self.stack_candidate(head)
        self.assert_default_publisher(pr, head)
        proof = self.assert_layer_proof(pr, head)
        self.assert_required_attempt(pr, head, proof)
        self.assert_layer_supersession(pr, head, proof)
        self.assert_shared_head(pr, head, proof)
        self.assert_restack(pr, head, proof)

    def assert_default_publisher(self, pr, head):
        policy = dict(pr["requiredCheckPolicy"], repository="jscraik/dots", base_branch="main")
        gate = MODULE._checks_gate
        self.assertFalse(gate._needs_layer(policy, []))
        policy["required_checks"] = [*policy["required_checks"], {"context": "governance/osv", "app_id": 88}]
        policy["digest"] = MODULE._required_policy_digest(policy)
        self.assertTrue(gate._needs_layer(policy, []))
        key = gate._osv_binding(policy, 8, head)
        ci = pr["requiredCheckEvidence"][0]
        other = dict(ci, id=9, node_id="other", name="governance/osv", external_id=f"osv1:{key}:{int(time.time())+600}")
        candidate = dict(pr, requiredCheckPolicy=policy, baseRefName="main", requiredCheckEvidence=[ci, other])
        self.assertEqual(MODULE.checks_lane(candidate, head)["status"], "blocked")

    def stack_candidate(self, head):
        app = {"id": 88, "slug": "governance"}
        required = [{"context": "governance/ci", "app_id": 88}]
        run = dict(__typename="CheckRun", name="governance/ci", status="completed",
                   conclusion="success", app=app, id=1, node_id="ci")
        pr = required_check_pr([run], head, required)
        policy = pr["requiredCheckPolicy"]
        gate = MODULE._checks_gate
        evidence = pr["requiredCheckEvidence"]
        self.assertFalse(gate._needs_layer(policy, evidence))
        policy["base_branch"] = pr["baseRefName"] = "codex/parent"
        policy["digest"] = MODULE._required_policy_digest(policy)
        self.assertEqual(MODULE.checks_lane(pr, head)["status"], "blocked")
        return pr

    def assert_layer_proof(self, pr, head):
        policy, gate = pr["requiredCheckPolicy"], MODULE._checks_gate
        evidence = pr["requiredCheckEvidence"]
        key = gate._osv_binding(policy, 7, head)
        expires = int(time.time()) + 600
        proof = dict(evidence[0], id=2, node_id="osv", name="governance/osv",
                     external_id=f"osv1:{key}:{expires}")
        evidence.append(proof)
        self.assertTrue(gate._verified_layer(policy, evidence, 7, head))
        self.assertEqual(MODULE.checks_lane(pr, head)["status"], "pass")
        for change in ({"app": {"id": 9}}, {"head_sha": "c"*40}, {"conclusion": "failure"},
                       {"external_id": f"osv1:{key}:1000000000"}, {"external_id": None}):
            self.assertFalse(gate._verified_layer(policy, [proof | change], 7, head))
        self.assertFalse(gate._verified_layer(policy, [proof, proof], 7, head))
        return proof

    def assert_required_attempt(self, pr, head, proof):
        policy = pr["requiredCheckPolicy"]
        required = policy["required_checks"]
        required.append({"context": "governance/osv", "app_id": 88})
        policy["digest"] = MODULE._required_policy_digest(policy)
        optional = dict(proof, id=3, node_id="optional", isRequired=False, required_for_pr=None)
        runs = pr["requiredCheckEvidence"]
        runs.append(optional)
        self.assertIs(MODULE._checks_gate._verified_layer(policy, runs, 7, head), proof)
        self.assertEqual(MODULE.checks_lane(pr, head)["status"], "pass")
        self.assertIsNone(MODULE._checks_gate._verified_layer(policy, [optional], 7, head))
        runs.pop()
        required.pop()
        policy["digest"] = MODULE._required_policy_digest(policy)

    def assert_layer_supersession(self, pr, head, proof):
        policy, gate = pr["requiredCheckPolicy"], MODULE._checks_gate
        evidence = pr["requiredCheckEvidence"]
        pr["statusCheckRollup"] = list(evidence)
        previous = dict(proof, id=3, node_id="old", conclusion="failure")
        evidence.append(previous)
        self.assertEqual(MODULE.checks_lane(pr, head)["status"], "blocked")
        proof["id"] = 4
        self.assertEqual(MODULE.checks_lane(pr, head)["status"], "pass")
        self.assertFalse(gate._verified_layer(policy, evidence, 8, head))

    def assert_shared_head(self, pr, head, proof):
        policy, gate = pr["requiredCheckPolicy"], MODULE._checks_gate
        evidence = pr["requiredCheckEvidence"]
        expires = int(time.time()) + 600
        other = gate._osv_binding(policy, 8, head)
        unrelated = dict(proof, id=5, node_id="other", external_id=f"osv1:{other}:{expires}")
        evidence.append(unrelated)
        self.assertIs(gate._verified_layer(policy, evidence, 7, head), proof)
        self.assertIs(gate._verified_layer(policy, evidence, 8, head), unrelated)
        self.assertEqual(MODULE.checks_lane(pr, head)["status"], "pass")
        unrelated.update(conclusion="failure", startedAt="2026-12-12T12:00:00Z")
        pr["statusCheckRollup"].append(unrelated)
        self.assertEqual(MODULE.checks_lane(pr, head)["status"], "pass")
        self.assert_ambiguous_rollup(pr, head, unrelated)

    def assert_ambiguous_rollup(self, pr, head, unrelated):
        policy, gate = pr["requiredCheckPolicy"], MODULE._checks_gate
        evidence = pr["requiredCheckEvidence"]
        default = dict(policy, default_branch=policy["base_branch"])
        _, scoped = gate._scope_layers(pr, default, [evidence[0], unrelated], head)
        self.assertFalse(gate._needs_layer(default, scoped))
        pr["statusCheckRollup"].append(dict(unrelated))
        self.assertEqual(MODULE.checks_lane(pr, head)["status"], "fail")
        pr["statusCheckRollup"].pop()

    def assert_restack(self, pr, head, proof):
        policy, gate = pr["requiredCheckPolicy"], MODULE._checks_gate
        expires = int(time.time()) + 600
        proof["conclusion"] = "failure"
        self.assertEqual(MODULE.checks_lane(pr, head)["status"], "blocked")
        proof["conclusion"] = "success"
        policy["base_sha"] = pr["baseRefOid"] = "d" * 40
        policy["digest"] = MODULE._required_policy_digest(policy)
        self.assertEqual(MODULE.checks_lane(pr, head)["status"], "blocked")
        proof["external_id"] = f"osv1:{gate._osv_binding(policy, 7, head)}:{expires}"
        self.assertEqual(MODULE.checks_lane(pr, head)["status"], "pass")

    def test_checks_lane_distinguishes_pending_and_failure(self) -> None:
        head = "a" * 40
        pr = required_check_pr(
            [{"name": "lint", "state": "SUCCESS"}, {"name": "tests", "state": "PENDING"}],
            head,
        )
        pending = MODULE.checks_lane(pr, head)
        self.assertEqual(pending["status"], "blocked")

        pr["statusCheckRollup"][1]["state"] = "FAILURE"
        failed = MODULE.checks_lane(pr, head)
        self.assertEqual(failed["status"], "fail")

    def test_update_checks_require_explicit_success(self) -> None:
        head = "a" * 40
        for lifecycle in (
            {"status": "COMPLETED", "conclusion": "NEUTRAL"},
            {"status": "COMPLETED", "conclusion": "SKIPPED"},
            {"status": "COMPLETED"},
        ):
            check = {"name": "test", **lifecycle}
            stale_success = {
                "name": "test",
                "conclusion": "SUCCESS",
                "completedAt": "2026-08-01T19:05:47Z",
            }
            for rollup in ([check], [stale_success, check]):
                with self.subTest(lifecycle=lifecycle, duplicate=len(rollup) == 2):
                    result = MODULE.phase_checks_lane(
                        required_check_pr(rollup, head),
                        head,
                        "update",
                    )
                    self.assertEqual(result["status"], "blocked")
                    self.assertEqual(result["details"]["pending"], ["test"])

        for lifecycle in (
            {"state": "SUCCESS"},
            {"status": "COMPLETED", "conclusion": "SUCCESS"},
            {"conclusion": "SUCCESSFUL"},
        ):
            with self.subTest(lifecycle=lifecycle):
                result = MODULE.phase_checks_lane(
                    required_check_pr([{"name": "test", **lifecycle}], head),
                    head,
                    "update",
                )
                self.assertEqual(result["status"], "pass")

        failed = MODULE.phase_checks_lane(
            required_check_pr([{"name": "test", "status": "COMPLETED", "conclusion": "FAILURE"}], head),
            head,
            "update",
        )
        self.assertEqual(failed["status"], "fail")
        self.assertEqual(failed["details"]["failures"], ["test"])

    def test_checks_lane_uses_newest_duplicate_context(self) -> None:
        head = "a" * 40
        pr = required_check_pr(
            [
                {"name": "pr-template", "conclusion": "FAILURE", "completedAt": "2026-08-01T19:05:47Z"},
                {"name": "linear-gate", "conclusion": "FAILURE", "completedAt": "2026-08-01T19:10:49Z"},
                {"name": "pr-template", "conclusion": "SUCCESS", "completedAt": "2026-08-01T19:17:42Z"},
                {"name": "linear-gate", "conclusion": "SUCCESS", "completedAt": "2026-08-01T19:18:08Z"},
            ],
            head,
        )

        result = MODULE.checks_lane(pr, head)

        self.assertEqual(result["status"], "pass")
        self.assertEqual(len(result["details"]["checks"]), 2)
        self.assertEqual(
            {item["name"] for item in result["details"]["checks"]},
            {"pr-template", "linear-gate"},
        )

    def test_checks_lane_blocks_queued_duplicate_without_timestamp(self) -> None:
        head = "a" * 40
        pr = required_check_pr(
            [
                {"name": "test", "conclusion": "SUCCESS", "completedAt": "2026-08-01T19:05:47Z"},
                {"name": "test", "status": "QUEUED"},
            ],
            head,
        )

        result = MODULE.checks_lane(pr, head)

        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["details"]["pending"], ["test"])

    def test_checks_lane_blocks_timestampless_failure_until_later_success(self) -> None:
        head = "a" * 40
        stale_success_then_failure = required_check_pr(
            [
                {"name": "test", "conclusion": "SUCCESS", "completedAt": "2026-08-01T19:05:47Z"},
                {"name": "test", "conclusion": "FAILURE"},
            ],
            head,
        )
        result = MODULE.checks_lane(stale_success_then_failure, head)
        self.assertEqual(result["status"], "fail")
        self.assertEqual(result["details"]["failures"], ["test"])

        later_success = required_check_pr(
            [
                {"name": "test", "conclusion": "FAILURE"},
                {"name": "test", "conclusion": "SUCCESS", "completedAt": "2026-08-01T19:17:42Z"},
            ],
            head,
        )
        result = MODULE.checks_lane(later_success, head)
        self.assertEqual(result["status"], "pass")

    def _workflow_job(self, index, number, result):
        head, base = "a" * 40, "b" * 40
        record = dict(id=index, name="job", head_sha=head, status="completed", conclusion=result,
                      app={"id": 15368, "slug": "github-actions"}, __typename="CheckRun",
                      startedAt=f"2026-01-01T00:0{index}:00Z", completedAt=f"2026-01-01T00:0{index}:10Z")
        pull = dict(number=7, headRefOid=head, baseRefOid=base, baseRepository={"nameWithOwner": "o/r"})
        run = dict(id=str(number), workflow={"id": "workflow"}, event="pull_request", runNumber=number)
        suite = dict(commit={"oid": head}, repository={"nameWithOwner": "o/r"}, workflowRun=run,
                     app={"databaseId": 15368, "slug": "github-actions"},
                     matchingPullRequests=dict(totalCount=1, nodes=[pull]))
        node = dict(record, databaseId=index, isRequired=True, checkSuite=suite)
        return MODULE._workflow_joined_record(node, record, "github.com", ("o/r", head), 7)

    def _workflow_attempts(self):
        job = self._workflow_job
        failures = [job(1, 10, "failure"), job(2, 11, "failure"), job(3, 10, "failure")]
        passes = [job(5, 12, "success"), job(4, 12, "success")]
        return failures, passes

    def test_only_later_success_of_same_bound_pr_workflow_retires_failure(self):
        head, base = "a" * 40, "b" * 40
        failures, passes = self._workflow_attempts()
        self.assertEqual(MODULE._current_check_attempts(passes + failures, head, 7, base), passes)
        rerun = [passes[0], self._workflow_job(4, 12, "failure"), *failures]
        self.assertEqual(MODULE._current_check_attempts(rerun, head, 7, base), passes[:1])
        for status in ("queued", "in_progress"):
            pending = [passes[0], {**rerun[1], "status": status}, *failures]
            self.assertEqual(MODULE._current_check_attempts(pending, head, 7, base), pending)

    def test_workflow_mismatch_preserves_failure(self):
        head, base = "a" * 40, "b" * 40
        failures, passes = self._workflow_attempts()
        for delta in (dict(actionWorkflow="other"), dict(actionBase=head), dict(actionPull=8),
                      dict(actionNumber=9), dict(isRequired=False, required_for_pr=None),
                      dict(conclusion="failure"), dict(status="queued"), dict(startedAt=None),
                      dict(workflowRunId="10"), dict(startedAt=failures[-1]["completedAt"])):
            checks = failures + [{**passes[0], **delta}]
            self.assertIn(failures[-1], MODULE._current_check_attempts(checks, head, 7, base))

    def test_checks_lane_keeps_same_named_check_runs_from_distinct_workflows(self) -> None:
        head = "a" * 40
        pr = required_check_pr(
            [
                {
                    "__typename": "CheckRun",
                    "name": "test",
                    "isRequired": True,
                    "workflowName": "unit",
                    "app": {"slug": "circleci"},
                    "status": "COMPLETED",
                    "conclusion": "FAILURE",
                    "completedAt": "2026-08-02T19:05:47Z",
                },
                {
                    "__typename": "CheckRun",
                    "name": "test",
                    "isRequired": True,
                    "workflowName": "integration",
                    "app": {"slug": "circleci"},
                    "status": "COMPLETED",
                    "conclusion": "SUCCESS",
                    "completedAt": "2026-08-02T19:17:42Z",
                },
            ],
            head,
        )

        result = MODULE.checks_lane(pr, head)

        self.assertEqual(result["status"], "fail")
        self.assertEqual(result["details"]["failures"], ["test"])

    def test_checks_lane_keeps_unidentified_same_named_check_runs_separate(self) -> None:
        head = "a" * 40
        pr = required_check_pr(
            [
                {
                    "__typename": "CheckRun",
                    "name": "test",
                    "isRequired": True,
                    "status": "COMPLETED",
                    "conclusion": "FAILURE",
                    "completedAt": "2026-08-02T19:05:47Z",
                },
                {
                    "__typename": "CheckRun",
                    "name": "test",
                    "isRequired": True,
                    "status": "COMPLETED",
                    "conclusion": "SUCCESS",
                    "completedAt": "2026-08-02T19:17:42Z",
                },
            ],
            head,
        )

        result = MODULE.checks_lane(pr, head)

        self.assertEqual(result["status"], "fail")
        self.assertEqual(result["details"]["failures"], ["test"])

    def test_checks_lane_dedupes_status_contexts_by_context_name(self) -> None:
        head = "a" * 40
        pr = required_check_pr(
            [
                {
                    "__typename": "StatusContext",
                    "context": "ci/build",
                    "state": "FAILURE",
                    "createdAt": "2026-08-01T19:05:47Z",
                },
                {
                    "__typename": "StatusContext",
                    "context": "ci/build",
                    "state": "SUCCESS",
                    "createdAt": "2026-08-01T19:17:42Z",
                },
            ],
            head,
        )

        result = MODULE.checks_lane(pr, head)

        self.assertEqual(result["status"], "pass")
        self.assertEqual(len(result["details"]["checks"]), 1)

    def test_checks_lane_blocks_optional_success_when_required_check_is_absent(self) -> None:
        head = "a" * 40
        pr = required_check_pr(
            [
                {
                    "__typename": "CheckRun",
                    "name": "optional",
                    "app": {"id": 42},
                    "status": "COMPLETED",
                    "conclusion": "SUCCESS",
                }
            ],
            head,
            required=[{"context": "required", "app_id": 42}],
        )

        result = MODULE.checks_lane(pr, head)

        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["details"]["missing"], ["required (App 42)"])

    def test_same_named_check_run_needs_pr_eligibility(self) -> None:
        head = "a" * 40
        check = {"__typename": "CheckRun", "name": "build", "app": {"id": 42},
                 "status": "COMPLETED", "conclusion": "SUCCESS"}
        for app_id in (None, 42):
            for evidence, expected in (({}, "blocked"), ({"isRequired": False}, "blocked"),
                                       ({"isRequired": 1}, "blocked"), ({"isRequired": True}, "pass")):
                with self.subTest(app_id=app_id, evidence=evidence):
                    pr = required_check_pr([{**check, **evidence}], head,
                                           required=[{"context": "build", "app_id": app_id}])
                    if 'isRequired' not in evidence:
                        pr['requiredCheckEvidence'][0].pop('isRequired')
                    result = MODULE.checks_lane(pr, head)
                    self.assertEqual(result["status"], expected)
                    if expected == "blocked":
                        self.assertTrue(result["details"]["missing"])

    def test_optional_success_cannot_supersede_required_failure(self) -> None:
        head = "a" * 40
        failed = {"__typename": "CheckRun", "name": "build", "app": {"id": 42},
                  "workflowName": "workflow-one", "status": "COMPLETED", "conclusion": "FAILURE",
                  "isRequired": True, "startedAt": "2026-11-22T17:00:00Z"}
        optional = {**failed, "conclusion": "SUCCESS", "isRequired": False,
                    "startedAt": "2026-11-22T17:01:00Z"}
        pr = required_check_pr([failed, optional], head, required=[{"context": "build", "app_id": 42}])
        pr["statusCheckRollup"] = [optional]
        result = MODULE.checks_lane(pr, head)
        self.assertEqual(result["status"], "fail")
        self.assertEqual(result["details"]["failures"], ["build"])

    def test_checks_lane_requires_explicit_conclusion_and_app_identity(self) -> None:
        head = "a" * 40
        requirement = [{"context": "validate", "app_id": 42}]
        completed_only = required_check_pr(
            [
                {
                    "__typename": "CheckRun",
                    "name": "validate",
                    "isRequired": True,
                    "app": {"id": 42},
                    "status": "COMPLETED",
                    "conclusion": None,
                }
            ],
            head,
            required=requirement,
        )
        wrong_app = required_check_pr(
            [
                {
                    "__typename": "CheckRun",
                    "name": "validate",
                    "isRequired": True,
                    "app": {"id": 99},
                    "status": "COMPLETED",
                    "conclusion": "SUCCESS",
                }
            ],
            head,
            required=requirement,
        )
        in_progress = required_check_pr(
            [
                {
                    "__typename": "CheckRun",
                    "name": "validate",
                    "isRequired": True,
                    "app": {"id": 42},
                    "status": "IN_PROGRESS",
                    "conclusion": "SUCCESS",
                }
            ],
            head,
            required=requirement,
        )

        self.assertEqual(MODULE.checks_lane(completed_only, head)["status"], "blocked")
        self.assertEqual(MODULE.checks_lane(in_progress, head)["status"], "blocked")
        self.assertEqual(MODULE.checks_lane(wrong_app, head)["details"]["missing"], ["validate (App 42)"])

    def test_checks_lane_keeps_observed_failure_despite_required_success(self) -> None:
        head = "a" * 40
        pr = required_check_pr(
            [
                {
                    "__typename": "CheckRun",
                    "name": "validate",
                    "isRequired": True,
                    "app": {"id": 42},
                    "status": "COMPLETED",
                    "conclusion": "SUCCESS",
                },
                {
                    "__typename": "CheckRun",
                    "name": "optional",
                    "isRequired": False,
                    "app": {"id": 42},
                    "status": "COMPLETED",
                    "conclusion": "FAILURE",
                },
            ],
            head,
            required=[{"context": "validate", "app_id": 42}],
        )

        result = MODULE.checks_lane(pr, head)

        self.assertEqual(result["status"], "fail")
        self.assertIn("optional", result["details"]["failures"])

    def test_authenticated_empty_policy_keeps_all_observed_checks_gated(self) -> None:
        head = 'a' * 40
        pr = required_check_pr([{'name': 'validate', 'state': 'SUCCESS'}], head, required=[])
        self.assertEqual(MODULE.checks_lane(pr, head)['status'], 'pass')
        pr['statusCheckRollup'][0]['state'] = 'FAILURE'
        self.assertEqual(MODULE.checks_lane(pr, head)['status'], 'fail')
        self.assertEqual(MODULE.checks_lane({**pr, 'statusCheckRollup': []}, head)['status'], 'fail')
        self.assertEqual(MODULE.checks_lane({**pr, 'requiredCheckPolicy': None}, head)['status'], 'blocked')

    def test_required_execution_state_cannot_hide_behind_earlier_rollup(self) -> None:
        head = 'a' * 40
        for state, expected in (('FAILURE', 'fail'), ('IN_PROGRESS', 'blocked'), ('MYSTERY', 'blocked')):
            with self.subTest(state=state):
                pr = required_check_pr([{'name': 'build', 'state': state}], head)
                pr['statusCheckRollup'] = [{'name': 'unrelated', 'state': 'SUCCESS'}]
                self.assertEqual(MODULE.checks_lane(pr, head)['status'], expected)
                if state == 'MYSTERY':
                    self.assertEqual(MODULE.phase_checks_lane(pr, head, 'review_reconciliation')['status'], 'blocked')

    def test_later_optional_rerun_is_an_independent_check_gate(self):
        head = 'a' * 40
        build = {'name': 'build', 'state': 'SUCCESS'}
        optional = {'name': 'optional', 'state': 'SUCCESS', 'startedAt': '2026-11-22T17:00:00Z'}
        for state, inventory_head, expected in (
            ('FAILURE', head, 'fail'), ('SUCCESS', head, 'pass'), ('SUCCESS', 'b' * 40, 'blocked'),
        ):
            with self.subTest(state=state, inventory_head=inventory_head):
                pr = required_check_pr([build, optional, {
                    **optional, 'state': state, 'startedAt': '2026-11-22T17:01:00Z',
                }], head, required=[{'context': 'build', 'app_id': None}])
                pr['statusCheckRollup'] = [build, optional]
                pr['requiredCheckEvidence'][-1]['head_sha'] = inventory_head
                self.assertEqual(MODULE.checks_lane(pr, head)['status'], expected)

    def test_policy_block_surfaces_only_known_collection_diagnostics(self):
        head = 'a' * 40
        unavailable = 'current-head check-run inventory unavailable'
        for reason, expected in (
            (unavailable, unavailable),
            ('untrusted command output', 'authenticated required-check policy collection is unavailable'),
        ):
            with self.subTest(reason=reason):
                result = MODULE.checks_lane({'requiredCheckPolicy': {}, 'requiredCheckPolicyError': reason}, head)
                self.assertEqual(result['status'], 'blocked')
                self.assertEqual(result['evidence'], expected)

    def test_required_workflow_join_keeps_failures_and_valid_reruns(self) -> None:
        head = 'a' * 40
        for run_ids, expected in (
            ((None, None), 'fail'), (('run-one', 'run-two'), 'fail'), (('run-one', 'run-one'), 'pass'),
        ):
            with self.subTest(run_ids=run_ids):
                records = []
                nodes = []
                for check_id, (run_id, conclusion) in enumerate(zip(run_ids, ('FAILURE', 'SUCCESS')), 1):
                    record = {'__typename': 'CheckRun', 'id': check_id, 'node_id': f'CR_{check_id}',
                              'name': 'build', 'head_sha': head, 'app': {'id': 42}, 'status': 'COMPLETED',
                              'conclusion': conclusion, 'completedAt': f'2026-11-22T17:0{check_id}:00Z'}
                    records.append(record)
                    workflow_run = ({'id': run_id, 'workflow': {'id': 'workflow-one'}}
                                    if run_id is not None else None)
                    nodes.append({'__typename': 'CheckRun', 'id': record['node_id'], 'databaseId': check_id,
                                  'name': 'build', 'isRequired': True, 'status': record['status'],
                                  'conclusion': conclusion, 'completedAt': record['completedAt'],
                                  'checkSuite': {'commit': {'oid': head}, 'repository': {'nameWithOwner': 'o/r'},
                                                 'workflowRun': workflow_run}})
                with patch.object(MODULE, 'run_command', return_value=subprocess.CompletedProcess(
                    [], 0, json.dumps({'data': {'nodes': nodes}}), '',
                )):
                    joined, error = MODULE._enrich_check_workflows(
                        Path.cwd(), 'o/r', head, 'github.com', records, pr_number=7,
                    )
                self.assertIsNone(error)
                pr = required_check_pr(joined, head, required=[{'context': 'build', 'app_id': 42}])
                pr['statusCheckRollup'] = [{'name': 'unrelated', 'state': 'SUCCESS'}]
                self.assertEqual(MODULE.checks_lane(pr, head)['status'], expected)

    def test_required_workflow_identity_join_is_complete_and_stable(self) -> None:
        head = 'a' * 40
        record = {'__typename': 'CheckRun', 'id': 1, 'node_id': 'CR_fixture', 'name': 'build',
                  'head_sha': head, 'status': 'completed', 'conclusion': None,
                  'startedAt': None, 'completedAt': None, 'app': {'id': 42}}
        node = {'__typename': 'CheckRun', 'id': 'CR_fixture', 'databaseId': 1, 'name': 'build',
                'isRequired': True,
                'status': 'COMPLETED', 'conclusion': None, 'startedAt': None, 'completedAt': None,
                'checkSuite': {'commit': {'oid': head}, 'repository': {'nameWithOwner': 'o/r'},
                               'workflowRun': {'id': 'run-one', 'workflow': {'id': 'workflow-one'}}}}
        for payload, accepted in (({'data': {'nodes': [node]}}, True),
                                  ({'data': {'nodes': [{**node, 'isRequired': False}]}}, True),
                                  ({'data': {'nodes': [{**node, 'isRequired': None}]}}, False),
                                  ({'data': {'nodes': [{**node, 'isRequired': 'true'}]}}, False),
                                  ({'data': {'nodes': []}}, False),
                                  ({'data': {'nodes': [node]}, 'errors': []}, False),
                                  ({'data': {'nodes': [{**node, 'status': 'IN_PROGRESS'}]}}, False),
                                  ({'data': {'nodes': [{**node, 'id': 'CR_other'}]}}, False)):
            with self.subTest(payload=payload), patch.object(MODULE, 'run_command',
                    return_value=subprocess.CompletedProcess([], 0, json.dumps(payload), '')) as command:
                joined, error = MODULE._enrich_check_workflows(
                    Path.cwd(), 'o/r', head, 'github.com', [record], pr_number=7,
                )
                args = command.call_args.args[0]
                self.assertIn('isRequired(pullRequestNumber:$pr)', args[6])
                self.assertIn('workflowRun{id event runNumber workflow{id}}', args[6])
                self.assertIn('pr=7', args)
                self.assertEqual(error is None, accepted)
                if accepted:
                    self.assertEqual(joined[0]['workflowRunId'], 'run-one')
                    self.assertIs(joined[0]['isRequired'], payload['data']['nodes'][0]['isRequired'])
        for required, accepted in ((True, True), (False, True), (None, False), ('true', False)):
            with self.subTest(required=required), patch.object(MODULE, 'run_command',
                    return_value=subprocess.CompletedProcess([], 0, json.dumps(
                        {'data': {'nodes': [{**node, 'isRequired': required}]}}), '')) as call:
                joined, error = MODULE._enrich_check_workflows(
                    Path.cwd(), 'o/r', head, 'github.com', [record], pr_number=7)
                self.assertEqual(error is None, accepted)
                if accepted:
                    self.assertEqual(joined[0]['required_for_pr'], 7 if required else None)
                self.assertIn('pr=7', call.call_args.args[0])

    def test_newer_required_attempt_stays_pending_when_older_run_finishes_later(self) -> None:
        head = 'a' * 40
        earlier = {'__typename': 'CheckRun', 'name': 'build', 'app': {'id': 42},
                   'isRequired': True,
                   'workflowName': 'workflow-one', 'workflowRunId': 'run-one', 'status': 'COMPLETED', 'conclusion': 'SUCCESS',
                   'startedAt': '2026-11-22T17:00:00Z', 'completedAt': '2026-11-22T17:10:00Z'}
        later = {**earlier, 'status': 'IN_PROGRESS', 'conclusion': None,
                 'startedAt': '2026-11-22T17:05:00Z', 'completedAt': None}
        pr = required_check_pr([earlier, later], head, required=[{'context': 'build', 'app_id': 42}])
        pr['statusCheckRollup'] = [earlier]
        result = MODULE.checks_lane(pr, head)
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(result['details']['pending'], ['build'])

    def test_status_inventory_binds_exact_endpoint_without_invented_sha_field(self) -> None:
        head = 'a' * 40
        status = {'id': 1, 'context': 'ci/validate', 'state': 'success',
                  'created_at': '2026-11-22T17:00:00Z'}
        for changes, accepted in (({}, True), ({'sha': head}, True), ({'sha': 'b' * 40}, False)):
            with self.subTest(changes=changes), patch.object(MODULE, 'run_command', side_effect=[
                subprocess.CompletedProcess([], 0, json.dumps([{'check_runs': []}]), ''),
                subprocess.CompletedProcess([], 0, json.dumps([[status | changes]]), ''),
            ]) as command:
                inventory, error = MODULE._current_check_inventory(
                    Path.cwd(), 'o/r', head, 'github.com', pr_number=7,
                )
                self.assertEqual(error is None, accepted)
                if accepted:
                    self.assertEqual(inventory[0]['head_sha'], head)
                self.assertIn(f'repos/o/r/commits/{head}/statuses?per_page=100', command.call_args.args[0])

    def test_app_bound_circleci_status_requires_both_hosted_records(self):
        head = 'a' * 40
        created = '2026-11-22T17:00:00Z'
        node_id = 'SC_fixture'
        status = {'id': 1, 'node_id': node_id, 'context': 'ci/circleci: tests', 'state': 'success',
                  'created_at': created, 'creator': {'id': 127350680, 'node_id': 'BOT_kgDOB5c3mA',
                  'login': 'circleci-app[bot]', 'type': 'Bot',
                  'html_url': 'https://github.com/apps/circleci-app'}}
        node = {'__typename': 'StatusContext', 'id': node_id, 'context': status['context'],
                'state': 'SUCCESS', 'createdAt': created, 'isRequired': True,
                'creator': {'id': 'BOT_kgDOB5c3mA', 'login': 'circleci-app', 'databaseId': 127350680},
                'commit': {'oid': head, 'repository': {'nameWithOwner': 'o/r'}}}
        requirement = {'context': status['context'], 'app_id': 302869}
        for label, rest, graph, host, accepted, malformed in (
            ('matching', status, node, 'github.com', True, False),
            ('optional', status, node | {'isRequired': False}, 'github.com', False, False),
            ('missing eligibility', status, node | {'isRequired': None}, 'github.com', False, True),
            ('missing publisher', status | {'creator': None}, None, 'github.com', False, False),
            ('enterprise host', status, None, 'github.example.test', False, False),
            ('other publisher', status, node | {'creator': node['creator'] | {'databaseId': 1}},
             'github.com', False, True),
            ('other state', status, node | {'state': 'FAILURE'}, 'github.com', False, True),
            ('other node', status, node | {'id': 'SC_other'}, 'github.com', False, True),
            ('other head', status, node | {'commit': node['commit'] | {'oid': 'b' * 40}},
             'github.com', False, True),
            ('other repository', status, node | {'commit': node['commit'] | {'repository': {'nameWithOwner': 'o/fork'}}},
             'github.com', False, True),
        ):
            with self.subTest(label=label):
                payloads = [[{'check_runs': []}], [[rest]]]
                if graph is not None:
                    payloads.append({'data': {'nodes': [graph]}})
                with patch.object(MODULE, 'run_command', side_effect=[
                    subprocess.CompletedProcess([], 0, json.dumps(payload), '') for payload in payloads
                ]) as command:
                    inventory, error = MODULE._current_check_inventory(Path.cwd(), 'o/r', head, host, pr_number=7)
                self.assertEqual(command.call_count, len(payloads))
                self.assertEqual(error is not None, malformed)
                if malformed:
                    self.assertEqual(inventory, [])
                    continue
                self.assertEqual(MODULE._check_matches_requirement(inventory[0], requirement, head, 7), accepted)
                self.assertFalse(MODULE._check_matches_requirement(inventory[0], requirement, head, 8))
                self.assertFalse(MODULE._check_matches_requirement(
                    inventory[0], requirement | {'app_id': 18001}, head, 7,
                ))

    def test_unverified_circleci_success_cannot_clear_required_failure_or_pending(self):
        head = 'a' * 40
        context = 'ci/circleci: tests'
        requirement = {'context': context, 'app_id': 302869}
        unbound = {'context': context, 'app_id': None}
        trusted = {'__typename': 'StatusContext', 'id': 1, 'context': context,
                   'app': {'id': 302869, 'slug': 'circleci-app'},
                   'createdAt': '2026-11-22T17:00:00Z'}
        unverified = {'__typename': 'StatusContext', 'id': 2, 'context': context, 'state': 'success',
                      'createdAt': '2026-11-22T17:01:00Z'}
        optional = unverified | {'app': trusted['app'], 'isRequired': False, 'required_for_pr': None}
        for state, expected in (('failure', 'fail'), ('pending', 'blocked')):
            for later in (unverified, optional):
                for required in ([requirement], [requirement, unbound]):
                    with self.subTest(state=state, later=later, required=required):
                        pr = required_check_pr([trusted | {'state': state}, later], head, required=required)
                        self.assertEqual(MODULE.checks_lane(pr, head)['status'], expected)

    def test_required_check_policy_never_infers_empty_from_missing_fields(self) -> None:
        for protection in (None, {}, {'required_status_checks': {}},
                           {'required_status_checks': {'contexts': []}}):
            with self.subTest(protection=protection), patch.object(MODULE, 'run_command', side_effect=[
                subprocess.CompletedProcess([], 0, json.dumps({'name': 'main', 'commit': {'sha': 'b' * 40},
                    'protected': True, 'protection': protection}), ''),
                subprocess.CompletedProcess([], 0, '[[]]', ''),
                subprocess.CompletedProcess([], 1, '{"message":"Not Found"}', 'HTTP 404'),
            ]):
                policy, error = MODULE._required_check_policy(Path.cwd(), 'o/r', 'main', 'b' * 40, 'github.com')
                self.assertEqual(policy, {})
                self.assertIsNotNone(error)

    def test_branch_summary_without_checks_requires_authoritative_app_identity(self):
        base = 'b' * 40
        summary = {'name': 'main', 'commit': {'sha': base}, 'protected': True,
                   'protection': {'required_status_checks': {'contexts': ['build']}}}
        for checks, accepted in (([{'context': 'build', 'app_id': 42}], True),
                                 ([{'context': 'build'}], False), ([], False), (None, False)):
            details = {'required_status_checks': {'contexts': ['build']}}
            if checks is not None:
                details['required_status_checks']['checks'] = checks
            with self.subTest(checks=checks), patch.object(MODULE, 'run_command', side_effect=[
                subprocess.CompletedProcess([], 0, json.dumps(summary), ''),
                subprocess.CompletedProcess([], 0, '[[]]', ''),
                subprocess.CompletedProcess([], 0, json.dumps(details), ''),
                subprocess.CompletedProcess([], 0, '{"full_name":"o/r","default_branch":"main"}', ''),
            ]) as command:
                policy, error = MODULE._required_check_policy(Path.cwd(), 'o/r', 'main', base, 'github.com')
                self.assertEqual(error is None, accepted)
                self.assertIn('repos/o/r/branches/main/protection', command.call_args_list[2].args[0])
                if accepted:
                    self.assertEqual(policy['required_checks'], checks)

    def test_required_check_policy_accepts_only_authenticated_absence_of_classic_checks(self):
        absent = subprocess.CompletedProcess([], 1,
            json.dumps({'message': 'Branch not protected', 'status': '404'}), 'gh: Branch not protected (HTTP 404)')
        for protected, fallback, accepted in (
            (False, None, True),
            (True, subprocess.CompletedProcess([], 0, '{"required_status_checks":null}', ''), True),
            (True, absent, True),
            (True, subprocess.CompletedProcess([], 1, '{"message":"Not Found","status":"404"}', 'HTTP 404'), False),
            (True, subprocess.CompletedProcess([], 1, absent.stdout, 'HTTP 403'), False),
            (True, subprocess.CompletedProcess([], 0, '{}', ''), False),
        ):
            responses = [subprocess.CompletedProcess([], 0, json.dumps({
                'name': 'main', 'commit': {'sha': 'b' * 40}, 'protected': protected}), ''),
                subprocess.CompletedProcess([], 0, '[[]]', '')]
            if fallback is not None:
                responses.append(fallback)
            responses.append(subprocess.CompletedProcess([], 0, '{"full_name":"o/r","default_branch":"main"}', ''))
            with self.subTest(protected=protected, fallback=fallback), \
                    patch.object(MODULE, 'run_command', side_effect=responses):
                policy, error = MODULE._required_check_policy(Path.cwd(), 'o/r', 'main', 'b' * 40, 'github.com')
                self.assertEqual(error is None, accepted)
                if accepted:
                    self.assertEqual(policy['required_checks'], [])

    def test_required_check_policy_combines_branch_protection_and_rulesets(self) -> None:
        base = "b" * 40
        branch = {
            "name": "main",
            "commit": {"sha": base},
            "protected": True,
            "protection": {
                "required_status_checks": {
                    "contexts": ["branch-ci"],
                    "checks": [{"context": "branch-ci", "app_id": 41}],
                }
            },
        }
        rules = [[{
            "type": "required_status_checks",
            "ruleset_id": 7,
            "ruleset_name": "delivery",
            "ruleset_source": "o/r",
            "ruleset_source_type": "Repository",
            "parameters": {
                "required_status_checks": [{"context": "ruleset-ci", "integration_id": 42}]
            },
        }]]
        responses = [json.dumps(branch), json.dumps(rules), '{"full_name":"o/r","default_branch":"trunk"}']
        with patch.object(
            MODULE,
            "run_command",
            side_effect=[subprocess.CompletedProcess([], 0, value, "") for value in responses],
        ):
            policy, error = MODULE._required_check_policy(
                Path.cwd(), "o/r", "main", base, "github.com"
            )

        self.assertIsNone(error)
        self.assertEqual(
            policy["required_checks"],
            [
                {"context": "branch-ci", "app_id": 41},
                {"context": "ruleset-ci", "app_id": 42},
            ],
        )
        self.assertRegex(policy["digest"], r"^[0-9a-f]{64}$")
        self.assertEqual(policy["default_branch"], "trunk")
        self.assertTrue(MODULE._checks_gate._needs_layer(policy, []))
        for default in ("trunk", "master", None, ""):
            branch["name"] = "trunk"
            metadata = {"full_name": "o/r", "default_branch": default}
            results = [subprocess.CompletedProcess([], 0, json.dumps(v), "") for v in (branch, rules, metadata)]
            with self.subTest(default=default), patch.object(MODULE, "run_command", side_effect=results):
                policy, error = MODULE._required_check_policy(Path.cwd(), "o/r", "trunk", base, "github.com")
                if default:
                    self.assertIsNone(error)
                    self.assertEqual(MODULE._checks_gate._needs_layer(policy, []), default != "trunk")
                else:
                    self.assertIsNotNone(error)

    def test_required_check_policy_blocks_unauthenticated_workflow_rules(self) -> None:
        base = "b" * 40
        branch = {
            "name": "main",
            "commit": {"sha": base},
            "protected": True,
            "protection": {"required_status_checks": {"contexts": [], "checks": []}},
        }
        responses = [json.dumps(branch), json.dumps([[{"type": "workflows"}]])]
        with patch.object(
            MODULE,
            "run_command",
            side_effect=[subprocess.CompletedProcess([], 0, value, "") for value in responses],
        ):
            policy, error = MODULE._required_check_policy(
                Path.cwd(), "o/r", "main", base, "github.com"
            )

        self.assertEqual(policy, {})
        self.assertIn("cannot be authenticated", error or "")

    def test_reviews_lane_accepts_exact_solo_review_waiver(self) -> None:
        head = "a" * 40
        pr = {
            "number": 377,
            "reviewDecision": "APPROVED",
            "reviews": [
                {
                    "state": "APPROVED",
                    "commit": {"oid": head},
                    "user": {"login": "Jamie", "type": "User"},
                }
            ],
        }
        waiver = {
            "schema_version": MODULE.REVIEW_WAIVER_SCHEMA,
            "pr_number": 377,
            "head_sha": head,
            "scope": MODULE.REVIEW_WAIVER_SCOPE,
            "authorized_by": "Jamie",
            "reason": "explicit waiver for missing independent bot approvals on this exact PR head",
            "rule_or_section": "codex/AGENTS.md review quorum",
            "tracking_ticket": "JSC-411",
            "expiry_or_adr": "2026-08-31",
            "path": str(Path(tempfile.gettempdir()) / "pr-377-solo-review-waiver.json"),
            "sha256": "0" * 64,
        }
        with patch.object(MODULE, "review_comments", return_value=([], None)), patch.object(MODULE, "issue_comments", return_value=([], None)), patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)):
            result = MODULE.reviews_lane(Path.cwd(), pr, head, waiver)
        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["details"]["review_mode"], "solo_review_waiver")

    def test_reviews_lane_rejects_unhosted_solo_review_waiver(self) -> None:
        head = "a" * 40
        pr = {"number": 377, "reviewDecision": "", "reviews": []}
        waiver = {
            "schema_version": MODULE.REVIEW_WAIVER_SCHEMA,
            "pr_number": 377,
            "head_sha": head,
            "scope": MODULE.REVIEW_WAIVER_SCOPE,
            "authorized_by": "Jamie",
            "reason": "locally authored waiver must not bypass independent review",
            "rule_or_section": "codex/AGENTS.md review quorum",
            "tracking_ticket": "JSC-411",
            "expiry_or_adr": "ADR-411",
            "path": str(Path(tempfile.gettempdir()) / "pr-377-solo-review-waiver.json"),
            "sha256": "0" * 64,
        }
        with patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)):
            result = MODULE.reviews_lane(Path.cwd(), pr, head, waiver)
        self.assertEqual(result["status"], "fail")
        self.assertIn("matching current-head human APPROVED review", result["evidence"])

    def test_reviews_lane_accepts_case_insensitive_waiver_approver(self) -> None:
        head = "a" * 40
        pr = {
            "number": 377,
            "reviewDecision": "APPROVED",
            "reviews": [
                {
                    "state": "APPROVED",
                    "commit": {"oid": head},
                    "user": {"login": "Jamie", "type": "User"},
                }
            ],
        }
        waiver = {
            "schema_version": MODULE.REVIEW_WAIVER_SCHEMA,
            "pr_number": 377,
            "head_sha": head,
            "scope": MODULE.REVIEW_WAIVER_SCOPE,
            "authorized_by": "jamie",
            "reason": "case-insensitive login binding",
            "rule_or_section": "codex/AGENTS.md review quorum",
            "tracking_ticket": "JSC-411",
            "expiry_or_adr": "ADR-411",
        }
        with patch.object(MODULE, "review_comments", return_value=([], None)), patch.object(MODULE, "issue_comments", return_value=([], None)), patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)):
            result = MODULE.reviews_lane(Path.cwd(), pr, head, waiver)
        self.assertEqual(result["status"], "pass")

    def test_reviews_lane_rejects_waiver_naming_non_approver(self) -> None:
        head = "a" * 40
        pr = {
            "number": 377,
            "reviewDecision": "APPROVED",
            "reviews": [
                {
                    "state": "APPROVED",
                    "commit": {"oid": head},
                    "user": {"login": "Jamie", "type": "User"},
                }
            ],
        }
        waiver = {
            "schema_version": MODULE.REVIEW_WAIVER_SCHEMA,
            "pr_number": 377,
            "head_sha": head,
            "scope": MODULE.REVIEW_WAIVER_SCOPE,
            "authorized_by": "Robin",
            "reason": "non-approver must not authorize a waiver",
            "rule_or_section": "codex/AGENTS.md review quorum",
            "tracking_ticket": "JSC-411",
            "expiry_or_adr": "ADR-411",
        }
        with patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)):
            result = MODULE.reviews_lane(Path.cwd(), pr, head, waiver)
        self.assertEqual(result["status"], "fail")

    def test_load_review_waiver_binds_pr_and_head(self) -> None:
        head = "b" * 40
        payload = {
            "schema_version": MODULE.REVIEW_WAIVER_SCHEMA,
            "pr_number": 377,
            "head_sha": head,
            "scope": MODULE.REVIEW_WAIVER_SCOPE,
            "authorized_by": "Jamie",
            "reason": "explicit waiver for this exact PR head",
            "rule_or_section": "codex/AGENTS.md review quorum",
            "tracking_ticket": "JSC-411",
            "expiry_or_adr": "2026-08-31",
        }
        with tempfile.TemporaryDirectory(prefix="pr-waiver-") as tmpdir:
            path = Path(tmpdir) / "waiver.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            loaded, error = MODULE.load_review_waiver(path, 377, head)
        self.assertIsNone(error)
        self.assertEqual(loaded["pr_number"], 377)
        self.assertRegex(loaded["sha256"], r"^[0-9a-f]{64}$")

    def test_load_review_waiver_rejects_missing_governance_metadata(self) -> None:
        head = "c" * 40
        payload = {
            "schema_version": MODULE.REVIEW_WAIVER_SCHEMA,
            "pr_number": 377,
            "head_sha": head,
            "scope": MODULE.REVIEW_WAIVER_SCOPE,
            "authorized_by": "Jamie",
            "reason": "explicit waiver for this exact PR head",
            "rule_or_section": "codex/AGENTS.md review quorum",
            "tracking_ticket": "JSC-411",
            "expiry_or_adr": "",
        }
        with tempfile.TemporaryDirectory(prefix="pr-waiver-") as tmpdir:
            path = Path(tmpdir) / "waiver.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            loaded, error = MODULE.load_review_waiver(path, 377, head)
        self.assertIsNone(loaded)
        self.assertEqual(error, "review waiver expiry_or_adr is required")

    def test_load_review_waiver_rejects_binding_and_scope_mismatches(self) -> None:
        head = "d" * 40
        base = {
            "schema_version": MODULE.REVIEW_WAIVER_SCHEMA,
            "pr_number": 377,
            "head_sha": head,
            "scope": MODULE.REVIEW_WAIVER_SCOPE,
            "authorized_by": "Jamie",
            "reason": "bounded waiver fixture",
            "rule_or_section": "codex/AGENTS.md review quorum",
            "tracking_ticket": "JSC-411",
            "expiry_or_adr": "ADR-411",
        }
        cases = (
            ("pr_number", 378, "PR number does not match"),
            ("head_sha", "e" * 40, "head does not match"),
            ("scope", "other scope", "scope is not the narrow"),
        )
        with tempfile.TemporaryDirectory(prefix="pr-waiver-") as tmpdir:
            path = Path(tmpdir) / "waiver.json"
            for key, value, expected in cases:
                payload = {**base, key: value}
                path.write_text(json.dumps(payload), encoding="utf-8")
                loaded, error = MODULE.load_review_waiver(path, 377, head)
                self.assertIsNone(loaded)
                self.assertIn(expected, error or "")

            extra = {**base, "unexpected": True}
            path.write_text(json.dumps(extra), encoding="utf-8")
            loaded, error = MODULE.load_review_waiver(path, 377, head)
        self.assertIsNone(loaded)
        self.assertIn("exactly the required fields", error or "")

    def test_validate_review_waiver_record_rejects_swapped_file(self) -> None:
        head = "e" * 40
        payload = {
            "schema_version": MODULE.REVIEW_WAIVER_SCHEMA,
            "pr_number": 377,
            "head_sha": head,
            "scope": MODULE.REVIEW_WAIVER_SCOPE,
            "authorized_by": "Jamie",
            "reason": "original waiver",
            "rule_or_section": "codex/AGENTS.md review quorum",
            "tracking_ticket": "JSC-411",
            "expiry_or_adr": "ADR-411",
        }
        with tempfile.TemporaryDirectory(prefix="pr-waiver-") as tmpdir:
            path = Path(tmpdir) / "waiver.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            loaded, error = MODULE.load_review_waiver(path, 377, head)
            self.assertIsNone(error)
            payload["authorized_by"] = "Robin"
            path.write_text(json.dumps(payload), encoding="utf-8")
            revalidated, error = MODULE.validate_review_waiver_record(loaded, 377, head)
        self.assertIsNone(revalidated)
        self.assertIn("digest changed", error or "")

    def test_reviews_lane_accepts_current_head_coderabbit_and_codex_quorum(self) -> None:
        head = "a" * 40
        pr = {
            "number": 7,
            "reviewDecision": "",
            "reviews": [
                {"state": "COMMENTED", "commit": {"oid": head}, "author": {"login": "coderabbitai"}, "submittedAt": "2026-07-28T10:00:00Z", "body": f"No actionable comments were generated for {head}"},
                {"state": "APPROVED", "commit": {"oid": head}, "author": {"login": "chatgpt-codex-connector"}, "submittedAt": "2026-07-28T10:01:00Z", "body": f"No findings for {head}"},
            ],
        }
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=([], None)),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["details"]["review_mode"], "bot_quorum")

    def test_reviews_lane_accepts_abbreviated_current_head_bot_review(self) -> None:
        head = "a" * 40
        pr = {
            "number": 7,
            "reviewDecision": "",
            "reviews": [
                {"state": "COMMENTED", "commit": {"oid": head}, "author": {"login": "coderabbitai"}, "submittedAt": "2026-07-28T10:00:00Z", "body": f"No findings for {head[:7]}"},
                {"state": "APPROVED", "commit": {"oid": head}, "author": {"login": "chatgpt-codex-connector"}, "submittedAt": "2026-07-28T10:01:00Z", "body": f"No findings for {head[:7]}"},
            ],
        }
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=([], None)),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["details"]["review_mode"], "bot_quorum")

    def test_reviews_lane_keeps_verified_completion_before_blank_native_approval(self) -> None:
        head = "a" * 40
        completion = {"id": 42, "user": {"login": "coderabbitai[bot]"},
                      "commit_id": head, "state": "COMMENTED", "source": "coderabbit_completion",
                      "body": f"No findings for {head}.",
                      "created_at": "2026-11-17T12:51:46Z", "updated_at": "2026-11-17T12:51:46Z",
                      "completion_evidence": {"completed_at": "2026-11-17T12:51:46Z"}}
        approval = {"state": "APPROVED", "commit": {"oid": head},
                    "author": {"login": "coderabbitai"}, "submittedAt": "2026-11-17T12:51:52Z", "body": ""}
        peer = {"state": "COMMENTED", "commit": {"oid": head},
                "author": {"login": "chatgpt-codex-connector"}, "submittedAt": "2026-11-17T12:49:42Z",
                "body": f"No findings for {head}."}
        pr = {"number": 7, "reviewDecision": "APPROVED", "reviews": [approval, peer]}
        with (patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
              patch.object(MODULE, "review_comments", return_value=([], None)),
              patch.object(MODULE, "issue_comments", return_value=([], None)),
              patch.object(MODULE, "codex_completion_review", return_value=(None, None)),
              patch.object(MODULE, "coderabbit_completion_review", return_value=(completion, None)) as verified):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
            self.assertEqual(result["status"], "pass", result)
            self.assertEqual(completion["created_at"], "2026-11-17T12:51:46Z")
            for mutation in ({"state": "CHANGES_REQUESTED"}, {"body": "Unknown review narrative"},
                             {"body": "Potential issue: unsafe workflow"}):
                with self.subTest(mutation=mutation):
                    changed = {**pr, "reviews": [{**approval, **mutation}, peer]}
                    self.assertNotEqual(MODULE.reviews_lane(Path.cwd(), changed, head)["status"], "pass")
            verified.return_value = (None, None)
            self.assertNotEqual(MODULE.reviews_lane(Path.cwd(), pr, head)["status"], "pass")
            for mutation in ({"commit_id": "b" * 40}, {"id": None},
                             {"body": "Potential issue: unsafe workflow"}):
                with self.subTest(completion_mutation=mutation):
                    verified.return_value = ({**completion, **mutation}, None)
                    self.assertNotEqual(MODULE.reviews_lane(Path.cwd(), pr, head)["status"], "pass")

    def test_reviews_lane_rejects_blank_bot_approval(self) -> None:
        head = "a" * 40
        pr = {
            "number": 7,
            "reviewDecision": "",
            "reviews": [
                {"state": "COMMENTED", "commit": {"oid": head}, "author": {"login": "coderabbitai"}, "submittedAt": "2026-07-28T10:00:00Z", "body": f"No findings for {head[:7]}"},
                {"state": "APPROVED", "commit": {"oid": head}, "author": {"login": "chatgpt-codex-connector"}, "submittedAt": "2026-07-28T10:01:00Z", "body": ""},
            ],
        }
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=([], None)),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "fail")
        self.assertIn("Codex", result["evidence"])

    def test_reviews_lane_accepts_current_head_inline_no_findings_comments(self) -> None:
        head = "a" * 40
        pr = {"number": 7, "reviewDecision": "", "reviews": []}
        comments = [
            {"user": {"login": "coderabbitai[bot]"}, "commit_id": head, "created_at": "2026-07-28T10:00:00Z", "body": f"No findings for {head}"},
            {"user": {"login": "chatgpt-codex-connector[bot]"}, "commit_id": head, "created_at": "2026-07-28T10:01:00Z", "body": f"No actionable comments for {head}"},
        ]
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(MODULE, "review_comments", return_value=(comments, None)),
            patch.object(MODULE, "issue_comments", return_value=([], None)),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["details"]["current_head_bot_comments"], ["chatgpt-codex-connector", "coderabbitai"])

    def test_reviews_lane_accepts_current_head_issue_no_findings_comments(self) -> None:
        head = "a" * 40
        pr = {"number": 7, "reviewDecision": "", "reviews": []}
        comments = [
            {"user": {"login": "coderabbitai[bot]"}, "created_at": "2026-07-28T10:00:00Z", "body": f"No actionable comments were generated for {head}"},
            {"user": {"login": "chatgpt-codex-connector[bot]"}, "created_at": "2026-07-28T10:01:00Z", "body": f"No findings for {head}"},
        ]
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(
                MODULE,
                "review_comments",
                return_value=(
                    [
                        {
                            "user": {"login": "coderabbitai[bot]"},
                            "created_at": "2026-07-28T10:02:00Z",
                            "body": f"No findings for {head}",
                            "commit_id": head,
                        },
                    ],
                    None,
                ),
            ),
            patch.object(MODULE, "issue_comments", return_value=(comments, None)),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["details"]["current_head_bot_issue_comments"], ["chatgpt-codex-connector"])

    def test_reviews_lane_ignores_unbound_positive_issue_comment_after_current_head_review(self) -> None:
        head = "a" * 40
        pr = {"number": 7, "reviewDecision": "", "reviews": []}
        review_comments = [
            {"user": {"login": "coderabbitai[bot]"}, "commit_id": head, "created_at": "2026-07-28T10:00:00Z", "body": f"No findings for {head}"},
            {"user": {"login": "chatgpt-codex-connector[bot]"}, "commit_id": head, "created_at": "2026-07-28T10:01:00Z", "body": f"No actionable comments for {head}"},
        ]
        issue_entries = [
            {"user": {"login": "coderabbitai[bot]"}, "created_at": "2026-07-28T10:02:00Z", "body": "No findings"},
        ]
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(MODULE, "review_comments", return_value=(review_comments, None)),
            patch.object(MODULE, "issue_comments", return_value=(issue_entries, None)),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "pass")

    def test_reviews_lane_ignores_sha_bound_stale_blocker_review(self) -> None:
        head = "a" * 40
        stale = "b" * 40
        pr = {
            "number": 7,
            "reviewDecision": "",
            "reviews": [
                {"state": "COMMENTED", "commit": {"oid": head}, "author": {"login": "coderabbitai"}, "submittedAt": "2026-07-28T10:00:00Z", "body": f"No findings for {head}"},
                {"state": "COMMENTED", "commit": {"oid": stale}, "author": {"login": "coderabbitai"}, "submittedAt": "2026-07-28T10:02:00Z", "body": f"quota exceeded for {stale}"},
                {"state": "COMMENTED", "commit": {"oid": head}, "author": {"login": "chatgpt-codex-connector"}, "submittedAt": "2026-07-28T10:01:00Z", "body": f"No actionable comments for {head}"},
            ],
        }
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=([], None)),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "pass")

    def test_reviews_lane_blocks_on_issue_comments_error(self) -> None:
        head = "a" * 40
        pr = {"number": 7, "reviewDecision": "", "reviews": []}
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=([], "some error message")),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "blocked")

    def test_issue_comment_cannot_replace_a_nonqualifying_formal_review(self) -> None:
        head = "a" * 40
        pr = {
            "number": 7,
            "reviewDecision": "",
            "reviews": [
                {"state": "COMMENTED", "commit": {"oid": head}, "author": {"login": "coderabbitai"}, "submittedAt": "2026-07-28T10:00:00Z", "body": "Review complete."},
            ],
        }
        issue_entries = [
            {"user": {"login": "coderabbitai[bot]"}, "created_at": "2026-07-28T10:01:00Z", "body": self.coderabbit_clearance(head)},
            {"user": {"login": "chatgpt-codex-connector[bot]"}, "created_at": "2026-07-28T10:02:00Z", "body": f"No actionable comments for {head}"},
        ]
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=(issue_entries, None)),
        ):
            self.assertEqual(MODULE.reviews_lane(Path.cwd(), pr, head)["status"], "fail")
            pr["reviews"].append({"state": "COMMENTED", "commit_id": head,
                                  "user": {"login": "coderabbitai[bot]"}, "body": f"No findings for {head}",
                                  "submitted_at": "2026-07-28T10:03:00Z"})
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["details"]["review_mode"], "bot_quorum")

    def test_reviews_lane_rejects_newer_blocked_issue_comment(self) -> None:
        head = "a" * 40
        pr = {"number": 7, "reviewDecision": "", "reviews": []}
        issue_entries = [
            {"user": {"login": "coderabbitai[bot]"}, "created_at": "2026-07-28T10:00:00Z", "body": f"No findings for {head}"},
            {"user": {"login": "coderabbitai[bot]"}, "created_at": "2026-07-28T10:01:00Z", "body": f"Review error for {head}: quota exceeded"},
            {"user": {"login": "chatgpt-codex-connector[bot]"}, "created_at": "2026-07-28T10:02:00Z", "body": f"No actionable comments for {head}"},
        ]
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=(issue_entries, None)),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "fail")
        self.assertIn("CodeRabbit", result["evidence"])

    def test_reviews_lane_rejects_newer_blocked_review_over_older_comment(self) -> None:
        head = "a" * 40
        pr = {
            "number": 7,
            "reviewDecision": "",
            "reviews": [
                {"state": "COMMENTED", "commit": {"oid": head}, "author": {"login": "coderabbitai"}, "submittedAt": "2026-07-28T10:02:00Z", "body": f"Review error for {head}: quota exceeded"},
            ],
        }
        issue_entries = [
            {"user": {"login": "coderabbitai[bot]"}, "created_at": "2026-07-28T10:01:00Z", "body": f"No findings for {head}"},
            {"user": {"login": "chatgpt-codex-connector[bot]"}, "created_at": "2026-07-28T10:03:00Z", "body": f"No actionable comments for {head}"},
        ]
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=(issue_entries, None)),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "fail")
        self.assertIn("CodeRabbit", result["evidence"])

    def test_reviews_lane_rejects_stale_issue_no_findings_comments(self) -> None:
        head = "a" * 40
        pr = {"number": 7, "reviewDecision": "", "reviews": []}
        comments = [
            {"user": {"login": "coderabbitai[bot]"}, "created_at": "2026-07-28T10:00:00Z", "body": f"No findings for {'b' * 40}"},
            {"user": {"login": "chatgpt-codex-connector[bot]"}, "created_at": "2026-07-28T10:01:00Z", "body": f"No findings for {head}"},
        ]
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=(comments, None)),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "fail")
        self.assertIn("CodeRabbit", result["evidence"])

    def test_reviews_lane_rejects_quota_issue_comment(self) -> None:
        head = "a" * 40
        pr = {"number": 7, "reviewDecision": "", "reviews": []}
        comments = [
            {"user": {"login": "coderabbitai[bot]"}, "created_at": "2026-07-28T10:00:00Z", "body": f"No findings for {head}"},
            {"user": {"login": "chatgpt-codex-connector[bot]"}, "created_at": "2026-07-28T10:01:00Z", "body": "You have reached your Codex usage limits for code reviews."},
        ]
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=(comments, None)),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "fail")
        self.assertIn("Codex", result["evidence"])

    def test_reviews_lane_rejects_incidental_request_id_as_stale_sha(self) -> None:
        head = "a" * 40
        pr = {"number": 7, "reviewDecision": "", "reviews": []}
        comments = [
            {"user": {"login": "coderabbitai[bot]"}, "created_at": "2026-07-28T10:00:00Z", "body": f"No findings for {head}"},
            {"user": {"login": "chatgpt-codex-connector[bot]"}, "created_at": "2026-07-28T10:01:00Z", "body": "review failed; request deadbeef"},
        ]
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=(comments, None)),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "fail")
        self.assertIn("Codex", result["evidence"])

    def test_reviews_lane_recognizes_multiword_auth_expiry(self) -> None:
        head = "a" * 40
        pr = {"number": 7, "reviewDecision": "", "reviews": []}
        comments = [
            {"user": {"login": "coderabbitai[bot]"}, "created_at": "2026-07-28T10:00:00Z", "body": f"No findings for {head}"},
            {"user": {"login": "coderabbitai[bot]"}, "created_at": "2026-07-28T10:01:00Z", "body": "authentication token expired"},
            {"user": {"login": "chatgpt-codex-connector[bot]"}, "created_at": "2026-07-28T10:00:00Z", "body": f"No actionable comments for {head}"},
        ]
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=(comments, None)),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "fail")
        self.assertIn("CodeRabbit", result["evidence"])

    def test_reviews_lane_rejects_decorated_401_response(self) -> None:
        head = "a" * 40
        pr = {"number": 7, "reviewDecision": "", "reviews": []}
        comments = [
            {"user": {"login": "coderabbitai[bot]"}, "created_at": "2026-07-28T10:00:00Z", "body": f"No findings for {head}"},
            {"user": {"login": "coderabbitai[bot]"}, "created_at": "2026-07-28T10:01:00Z", "body": "HTTP 401: Bad credentials (request 1234)"},
            {"user": {"login": "chatgpt-codex-connector[bot]"}, "created_at": "2026-07-28T10:00:00Z", "body": f"No actionable comments for {head}"},
        ]
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=(comments, None)),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "fail")
        self.assertIn("CodeRabbit", result["evidence"])

    def test_reviews_lane_rejects_common_403_permission_responses(self) -> None:
        head = "a" * 40
        for response in ("HTTP 403 Forbidden", "403 Forbidden", "Resource not accessible by integration"):
            pr = {"number": 7, "reviewDecision": "", "reviews": []}
            comments = [
                {
                    "user": {"login": "coderabbitai[bot]"},
                    "created_at": "2026-07-28T10:00:00Z",
                    "body": f"No findings for {head}",
                },
                {"user": {"login": "coderabbitai[bot]"}, "created_at": "2026-07-28T10:01:00Z", "body": response},
                {
                    "user": {"login": "chatgpt-codex-connector[bot]"},
                    "created_at": "2026-07-28T10:00:00Z",
                    "body": f"No actionable comments for {head}",
                },
            ]
            with (
                patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
                patch.object(MODULE, "review_comments", return_value=([], None)),
                patch.object(MODULE, "issue_comments", return_value=(comments, None)),
            ):
                result = MODULE.reviews_lane(Path.cwd(), pr, head)
            self.assertEqual(result["status"], "fail", response)
            self.assertIn("CodeRabbit", result["evidence"], response)

    def test_reviews_lane_ignores_unbound_blocker_explicitly_bound_to_stale_sha(self) -> None:
        head = "a" * 40
        stale = "b" * 40
        pr = {"number": 7, "reviewDecision": "", "reviews": [
            {"state": "COMMENTED", "commit": {"oid": head}, "author": {"login": "coderabbitai"}, "submittedAt": "2026-07-28T10:00:00Z", "body": f"No findings for {head}"},
            {"state": "COMMENTED", "author": {"login": "coderabbitai"}, "submittedAt": "2026-07-28T10:01:00Z", "body": f"quota exceeded for {stale}"},
            {"state": "COMMENTED", "commit": {"oid": head}, "author": {"login": "chatgpt-codex-connector"}, "submittedAt": "2026-07-28T10:00:00Z", "body": f"No actionable comments for {head}"},
        ]}
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=([], None)),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "pass")

    def test_reviews_lane_rejects_unbound_blocker_bound_to_long_current_sha_prefix(self) -> None:
        head = "a" * 40
        pr = {"number": 7, "reviewDecision": "", "reviews": []}
        comments = [
            {"user": {"login": "coderabbitai[bot]"}, "created_at": "2026-07-28T10:00:00Z", "body": f"No findings for {head}"},
            {"user": {"login": "coderabbitai[bot]"}, "created_at": "2026-07-28T10:01:00Z", "body": f"quota exceeded for {head[:12]}"},
            {"user": {"login": "chatgpt-codex-connector[bot]"}, "created_at": "2026-07-28T10:00:00Z", "body": f"No actionable comments for {head}"},
        ]
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=(comments, None)),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "fail")
        self.assertIn("CodeRabbit", result["evidence"])

    def test_reviews_lane_rejects_unbound_blocker_after_current_head_no_findings(self) -> None:
        head = "a" * 40
        for login, label in (("coderabbitai[bot]", "CodeRabbit"), ("chatgpt-codex-connector[bot]", "Codex")):
            for blocker in ("quota exceeded", "rate limited", "authentication failed"):
                pr = {"number": 7, "reviewDecision": "", "reviews": [{"state": "COMMENTED",
                      "commit_id": head, "user": {"login": "coderabbitai[bot]"},
                      "body": f"No findings for {head}", "submitted_at": "2026-07-28T09:00:00Z"}]}
                comments = [
                    {"user": {"login": login}, "created_at": "2026-07-28T10:00:00Z", "body": f"No findings for {head}"},
                    {"user": {"login": login}, "created_at": "2026-07-28T10:01:00Z", "body": blocker},
                    {
                        "user": {"login": "chatgpt-codex-connector[bot]" if login.startswith("coderabbit") else "coderabbitai[bot]"},
                        "created_at": "2026-07-28T10:02:00Z",
                        "body": f"No actionable comments for {head}" if login.startswith("coderabbit") else self.coderabbit_clearance(head),
                    },
                ]
                with (
                    patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
                    patch.object(MODULE, "review_comments", return_value=([], None)),
                    patch.object(MODULE, "issue_comments", return_value=(comments, None)),
                ):
                    result = MODULE.reviews_lane(Path.cwd(), pr, head)
                self.assertEqual(result["status"], "fail", f"{label}: {blocker}")
                self.assertIn(label, result["evidence"], f"{label}: {blocker}")

    def test_reviews_lane_uses_updated_issue_comment_timestamp(self) -> None:
        head = "a" * 40
        pr = {
            "number": 7,
            "reviewDecision": "",
            "reviews": [
                {
                    "state": "COMMENTED",
                    "commit": {"oid": head},
                    "author": {"login": "coderabbitai"},
                    "submittedAt": "2026-07-28T10:02:00Z",
                    "body": f"No findings for {head}",
                },
            ],
        }
        comments = [
            {
                "user": {"login": "coderabbitai[bot]"},
                "created_at": "2026-07-28T10:00:00Z",
                "updated_at": "2026-07-28T10:03:00Z",
                "body": "rate limited while refreshing review",
            },
            {
                "user": {"login": "chatgpt-codex-connector[bot]"},
                "created_at": "2026-07-28T10:01:00Z",
                "body": f"No actionable comments for {head}",
            },
        ]
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=(comments, None)),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "fail")
        self.assertIn("CodeRabbit", result["evidence"])

    def test_reviews_lane_prefers_equal_timestamp_blocker(self) -> None:
        head = "a" * 40
        timestamp = "2026-07-28T10:02:00Z"
        pr = {
            "number": 7,
            "reviewDecision": "",
            "reviews": [
                {
                    "state": "COMMENTED",
                    "commit": {"oid": head},
                    "author": {"login": "coderabbitai"},
                    "submittedAt": timestamp,
                    "body": f"No findings for {head}",
                },
            ],
        }
        issue_entries = [
            {"user": {"login": "coderabbitai[bot]"}, "created_at": timestamp, "body": "quota exceeded"},
            {
                "user": {"login": "chatgpt-codex-connector[bot]"},
                "created_at": "2026-07-28T10:03:00Z",
                "body": f"No actionable comments for {head}",
            },
        ]
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=(issue_entries, None)),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "fail")
        self.assertIn("CodeRabbit", result["evidence"])

    def test_reviews_lane_preserves_equal_timestamp_blocker_within_hosted_reviews(self) -> None:
        head = "a" * 40
        timestamp = "2026-07-28T10:02:00Z"
        pr = {
            "number": 7,
            "reviewDecision": "",
            "reviews": [
                {"state": "COMMENTED", "commit": {"oid": head}, "author": {"login": "coderabbitai"}, "submittedAt": timestamp, "body": f"No findings for {head}"},
                {"state": "COMMENTED", "commit": {"oid": head}, "author": {"login": "coderabbitai"}, "submittedAt": timestamp, "body": "quota exceeded"},
                {"state": "COMMENTED", "commit": {"oid": head}, "author": {"login": "chatgpt-codex-connector"}, "submittedAt": timestamp, "body": f"No actionable comments for {head}"},
            ],
        }
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=([], None)),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "fail")
        self.assertIn("CodeRabbit", result["evidence"])

    def test_reviews_lane_preserves_equal_timestamp_blocker_within_issue_comments(self) -> None:
        head = "a" * 40
        timestamp = "2026-07-28T10:02:00Z"
        issue_entries = [
            {"user": {"login": "coderabbitai[bot]"}, "created_at": timestamp, "body": "quota exceeded"},
            {"user": {"login": "coderabbitai[bot]"}, "created_at": timestamp, "body": f"No findings for {head}"},
            {"user": {"login": "chatgpt-codex-connector[bot]"}, "created_at": timestamp, "body": f"No actionable comments for {head}"},
        ]
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=(issue_entries, None)),
        ):
            result = MODULE.reviews_lane(Path.cwd(), {"number": 7, "reviewDecision": "", "reviews": []}, head)
        self.assertEqual(result["status"], "fail")
        self.assertIn("CodeRabbit", result["evidence"])

    def test_reviews_lane_prefers_equal_timestamp_inline_blocker_over_positive_hosted_review(self) -> None:
        head = "a" * 40
        timestamp = "2026-07-28T10:02:00Z"
        pr = {
            "number": 7,
            "reviewDecision": "",
            "reviews": [
                {
                    "state": "COMMENTED",
                    "commit": {"oid": head},
                    "author": {"login": "chatgpt-codex-connector"},
                    "submittedAt": timestamp,
                    "body": f"No actionable comments for {head}",
                },
            ],
        }
        inline_comments = [
            {
                "user": {"login": "coderabbitai[bot]"},
                "commit_id": head,
                "created_at": timestamp,
                "body": f"No findings for {head}",
            },
        ]
        issue_entries = [
            {
                "user": {"login": "coderabbitai[bot]"},
                "created_at": timestamp,
                "body": "quota exceeded",
            },
        ]
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(MODULE, "review_comments", return_value=(inline_comments, None)),
            patch.object(MODULE, "issue_comments", return_value=(issue_entries, None)),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "fail")
        self.assertIn("CodeRabbit", result["evidence"])

    def test_issue_positive_cannot_erase_same_timestamp_review_concerns(self) -> None:
        head = "a" * 40
        timestamp = "2026-07-28T10:02:00Z"
        issue_entries = [
            {"user": {"login": "coderabbitai[bot]"}, "created_at": timestamp, "body": f"Review complete for {head}"},
            {"user": {"login": "coderabbitai[bot]"}, "created_at": timestamp, "body": self.coderabbit_clearance(head)},
            {
                "user": {"login": "chatgpt-codex-connector[bot]"},
                "created_at": timestamp,
                "body": f"No actionable comments for {head}",
            },
        ]
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=(issue_entries, None)),
        ):
            result = MODULE.reviews_lane(Path.cwd(), {"number": 7, "reviewDecision": "", "reviews": []}, head)
        self.assertEqual(result["status"], "fail")

    def test_reviews_lane_preserves_same_timestamp_api_order_for_positive_hosted_reviews(self) -> None:
        head = "a" * 40
        timestamp = "2026-07-28T10:02:00Z"
        pr = {
            "number": 7,
            "reviewDecision": "",
            "reviews": [
                {
                    "state": "COMMENTED",
                    "commit": {"oid": head},
                    "author": {"login": "coderabbitai"},
                    "submittedAt": timestamp,
                    "body": f"Review complete for {head}",
                },
                {
                    "state": "COMMENTED",
                    "commit": {"oid": head},
                    "author": {"login": "coderabbitai"},
                    "submittedAt": timestamp,
                    "body": f"No findings for {head}",
                },
                {
                    "state": "COMMENTED",
                    "commit": {"oid": head},
                    "author": {"login": "chatgpt-codex-connector"},
                    "submittedAt": timestamp,
                    "body": f"No actionable comments for {head}",
                },
            ],
        }
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=([], None)),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "pass")

    def test_reviews_lane_rejects_unbound_blocked_review_submission(self) -> None:
        head = "a" * 40
        pr = {
            "number": 7,
            "reviewDecision": "",
            "reviews": [
                {
                    "state": "COMMENTED",
                    "commit": {"oid": head},
                    "author": {"login": "coderabbitai"},
                    "submittedAt": "2026-07-28T10:00:00Z",
                    "body": f"No findings for {head}",
                },
                {
                    "state": "COMMENTED",
                    "author": {"login": "coderabbitai"},
                    "submittedAt": "2026-07-28T10:01:00Z",
                    "body": "authentication failed while reviewing",
                },
                {
                    "state": "COMMENTED",
                    "commit": {"oid": head},
                    "author": {"login": "chatgpt-codex-connector"},
                    "submittedAt": "2026-07-28T10:02:00Z",
                    "body": f"No actionable comments for {head}",
                },
            ],
        }
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=([], None)),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "fail")
        self.assertIn("CodeRabbit", result["evidence"])

    def test_reviews_lane_rejects_quota_or_error_in_no_findings_comments(self) -> None:
        head = "a" * 40
        pr = {"number": 7, "reviewDecision": "", "reviews": []}
        for blocker in ("quota exceeded", "error: review unavailable"):
            comments = [
                {
                    "user": {"login": "coderabbitai[bot]"},
                    "created_at": "2026-07-28T10:00:00Z",
                    "body": f"No findings for {head}; {blocker}",
                },
                {
                    "user": {"login": "chatgpt-codex-connector[bot]"},
                    "created_at": "2026-07-28T10:01:00Z",
                    "body": f"No actionable comments for {head}",
                },
            ]
            with (
                patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
                patch.object(MODULE, "review_comments", return_value=([], None)),
                patch.object(MODULE, "issue_comments", return_value=(comments, None)),
            ):
                result = MODULE.reviews_lane(Path.cwd(), pr, head)
            self.assertEqual(result["status"], "fail", blocker)
            self.assertIn("CodeRabbit", result["evidence"], blocker)

    def test_reviews_lane_rejects_missing_bot_quorum_member(self) -> None:
        head = "a" * 40
        pr = {"number": 7, "reviewDecision": "", "reviews": [{"state": "COMMENTED", "commit": {"oid": head}, "author": {"login": "coderabbitai"}}]}
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=([], None)),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "fail")
        self.assertIn("Codex", result["evidence"])

    def test_reviews_lane_selects_quorum_from_committed_paths(self) -> None:
        head = "a" * 40
        pr = {"number": 7, "baseRefOid": "b" * 40, "reviewDecision": "", "reviews": [
            {"state": "COMMENTED", "commit": {"oid": head}, "author": {"login": "coderabbitai"},
             "body": f"No findings for {head}."}]}
        for path, expected in (("guide.md", "pass"), ("scripts/format.py", "pass"), ("scripts/pr-readiness.py", "fail")):
            with (self.subTest(path=path),
                  patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0}, None)),
                  patch.object(MODULE, "review_comments", return_value=([], None)),
                  patch.object(MODULE, "issue_comments", return_value=([], None)),
                  patch.object(MODULE, "changed_file_records", return_value=[
                      {"path": path, "old_mode": "100644", "new_mode": "100644"}])):
                self.assertEqual(MODULE.reviews_lane(Path.cwd(), pr, head)["status"], expected)

    def test_reviews_lane_rejects_stale_or_unknown_bot_reviews(self) -> None:
        head = "a" * 40
        pr = {
            "number": 7,
            "reviewDecision": "",
            "reviews": [
                {"state": "COMMENTED", "commit": {"oid": "b" * 40}, "author": {"login": "coderabbitai"}},
                {"state": "COMMENTED", "commit": {"oid": head}, "author": {"login": "unknown-bot"}},
                {"state": "COMMENTED", "commit": {"oid": head}, "author": {"login": "chatgpt-codex-connector"}},
            ],
        }
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=([], None)),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "fail")
        self.assertIn("CodeRabbit", result["evidence"])

    def test_reviews_lane_rejects_stale_review_with_current_sha_in_body(self) -> None:
        head = "a" * 40
        pr = {
            "number": 7,
            "reviewDecision": "",
            "reviews": [
                {
                    "state": "COMMENTED",
                    "commit": {"oid": "b" * 40},
                    "author": {"login": "coderabbitai"},
                    "submittedAt": "2026-07-28T10:00:00Z",
                    "body": f"No findings for {head}",
                },
                {
                    "state": "COMMENTED",
                    "commit": {"oid": head},
                    "author": {"login": "chatgpt-codex-connector"},
                    "submittedAt": "2026-07-28T10:01:00Z",
                    "body": f"No actionable comments for {head}",
                },
            ],
        }
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=([], None)),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "fail")
        self.assertIn("CodeRabbit", result["evidence"])

    def test_reviews_lane_rejects_unbound_unauthorized_response_after_no_findings(self) -> None:
        head = "a" * 40
        for blocker in (
            "Unauthorized",
            "401 unauthorized",
            "HTTP 401",
            "401",
            "Unauthorized request",
            "Bad credentials",
            "invalid credentials",
            "credentials expired",
        ):
            pr = {"number": 7, "reviewDecision": "", "reviews": []}
            comments = [
                {
                    "user": {"login": "coderabbitai[bot]"},
                    "created_at": "2026-07-28T10:00:00Z",
                    "body": f"No findings for {head}",
                },
                {"user": {"login": "coderabbitai[bot]"}, "created_at": "2026-07-28T10:01:00Z", "body": blocker},
                {
                    "user": {"login": "chatgpt-codex-connector[bot]"},
                    "created_at": "2026-07-28T10:00:00Z",
                    "body": f"No actionable comments for {head}",
                },
            ]
            with (
                patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
                patch.object(MODULE, "review_comments", return_value=([], None)),
                patch.object(MODULE, "issue_comments", return_value=(comments, None)),
            ):
                result = MODULE.reviews_lane(Path.cwd(), pr, head)
            self.assertEqual(result["status"], "fail")
            self.assertIn("CodeRabbit", result["evidence"])

    def test_reviews_lane_rejects_latest_bot_changes_requested(self) -> None:
        head = "a" * 40
        pr = {
            "number": 7,
            "reviewDecision": "",
            "reviews": [
                {"state": "COMMENTED", "commit": {"oid": head}, "author": {"login": "coderabbitai"}, "submittedAt": "2026-07-28T10:00:00Z"},
                {"state": "CHANGES_REQUESTED", "commit": {"oid": head}, "author": {"login": "coderabbitai"}, "submittedAt": "2026-07-28T10:01:00Z"},
                {"state": "COMMENTED", "commit": {"oid": head}, "author": {"login": "chatgpt-codex-connector"}, "submittedAt": "2026-07-28T10:02:00Z"},
            ],
        }
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=([], None)),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "fail")
        self.assertIn("CHANGES_REQUESTED", result["evidence"])

    def test_reviews_lane_preserves_human_approval_path(self) -> None:
        head = "a" * 40
        pr = {
            "number": 7,
            "reviewDecision": "APPROVED",
            "reviews": [{"state": "APPROVED", "commit": {"oid": head}, "user": {"login": "reviewer", "type": "User"}}],
        }
        with patch.object(MODULE, "review_comments", return_value=([], None)), patch.object(MODULE, "issue_comments", return_value=([], None)), patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["details"]["review_mode"], "human_approval")

        with patch.object(MODULE, "review_comments", return_value=([], None)), patch.object(MODULE, "issue_comments", return_value=([], None)), patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 1, "truncated": False}, None)):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "fail")

    def test_managed_user_approvals_keep_current_head_decision_and_thread_gates(self) -> None:
        """Supported managed logins do not waive approval freshness or thread gates."""
        head = "a" * 40
        for login in ("mona-cat_octo", "octo_admin"):
            for reviewed_head in (head, "b" * 40):
                for decision in ("", "APPROVED"):
                    for unresolved in (0, 1):
                        with self.subTest(login=login, reviewed_head=reviewed_head, decision=decision, unresolved=unresolved):
                            pr = {"number": 7, "reviewDecision": decision, "reviews": [
                                {"state": "APPROVED", "commit_id": reviewed_head,
                                 "user": {"login": login, "type": "User"}},
                            ]}
                            with (
                                patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": unresolved, "truncated": False}, None)),
                                patch.object(MODULE, "review_comments", return_value=([], None)),
                                patch.object(MODULE, "issue_comments", return_value=([], None)),
                            ):
                                result = MODULE.reviews_lane(Path.cwd(), pr, head)
                            expected = reviewed_head == head and decision == "APPROVED" and unresolved == 0
                            self.assertEqual(result["status"] == "pass", expected)
                            if expected:
                                self.assertEqual(result["details"]["review_mode"], "human_approval")

    def test_other_bot_approval_does_not_override_required_bot_quorum(self) -> None:
        head = "a" * 40
        for author in (
            {"login": "tessl-reviewer[bot]", "type": "Bot"},
            {"login": "another-reviewer", "type": "Bot"},
            {"login": "another-reviewer[bot]", "type": "User"},
            {"login": "reviewer"},
            {"login": 12, "type": "User"},
            {"login": "reviewer", "type": "Organization"},
            {"login": "reviewer__octo", "type": "User"},
            {"login": "reviewer_o", "type": "User"},
            {"login": "a" * 40, "type": "User"},
        ):
            for decision in ("", "APPROVED"):
                with self.subTest(author=author, decision=decision):
                    pr = {"number": 7, "reviewDecision": decision, "reviews": [
                        {"state": "APPROVED", "commit_id": head, "user": author},
                    ]}
                    with (
                        patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
                        patch.object(MODULE, "review_comments", return_value=([], None)),
                        patch.object(MODULE, "issue_comments", return_value=([], None)),
                    ):
                        result = MODULE.reviews_lane(Path.cwd(), pr, head)
                    self.assertNotEqual(result["status"], "pass")
                    self.assertEqual(result["details"].get("current_head_approvals"), [])

    def test_tessl_approval_allows_qualified_bot_quorum_evaluation(self) -> None:
        head = "a" * 40
        pr = {"number": 7, "reviewDecision": "", "reviews": [
            {"state": "APPROVED", "commit_id": head, "user": {"login": "tessl-reviewer[bot]", "type": "Bot"}},
            *[{"state": "COMMENTED", "commit_id": head, "user": {"login": login, "type": "Bot"},
               "body": f"No findings for {head}."}
              for login in ("coderabbitai[bot]", "chatgpt-codex-connector[bot]")],
        ]}
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=([], None)),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["details"]["review_mode"], "bot_quorum")

    def test_emitted_result_payload_has_service_identity(self) -> None:
        payload = MODULE.add_service_identity({"schema_version": MODULE.SCHEMA_VERSION, "status": "pass"})

        self.assertEqual(payload["service"], "pr-readiness")
        self.assertEqual(payload["status"], "pass")

    def test_review_reconciliation_admits_only_unresolved_thread_mutations(self) -> None:
        head = "a" * 40
        pr = {"number": 7}
        with patch.object(
            MODULE,
            "review_threads",
            return_value=(
                {
                    "unresolved_threads": 2,
                    "unresolved_thread_ids": ["PRRT_one", "PRRT_two"],
                    "truncated": False,
                },
                None,
            ),
        ):
            result = MODULE.review_reconciliation_lane(Path.cwd(), pr, head)

        self.assertEqual(result["status"], "pass")
        self.assertEqual(
            result["details"]["allowed_mutations"],
            ["review_thread_reply", "review_thread_resolve"],
        )
        self.assertIn("source_update", result["details"]["prohibited_mutations"])
        self.assertEqual(
            result["details"]["unresolved_thread_ids"], ["PRRT_one", "PRRT_two"]
        )
        self.assertFalse(result["details"]["acceptance_claims_proven"])

    def test_command_target_must_match_receipt_repository_pr_and_thread(self) -> None:
        payload = {
            "repo": {"base_branch": "main", "branch": "codex/topic"},
            "lanes": {
                "pull_request": {"details": {"number": 7}},
                "reviews": {
                    "details": {"unresolved_thread_ids": ["PRRT_allowed"]}
                },
            }
        }

        self.assertIsNone(
            MODULE.validate_command_target(
                payload,
                repository="jscraik/configs",
                expected_repo="jscraik/configs",
                expected_pr=7,
                expected_thread_id="PRRT_allowed",
            )
        )
        self.assertIn(
            "repository target",
            MODULE.validate_command_target(
                payload,
                repository="jscraik/configs",
                expected_repo="other/repo",
                expected_pr=7,
                expected_thread_id="PRRT_allowed",
            ),
        )
        self.assertIn(
            "PR target",
            MODULE.validate_command_target(
                payload,
                repository="jscraik/configs",
                expected_repo="jscraik/configs",
                expected_pr=999,
                expected_thread_id="PRRT_allowed",
            ),
        )
        self.assertIn(
            "review-thread target",
            MODULE.validate_command_target(
                payload,
                repository="jscraik/configs",
                expected_repo="jscraik/configs",
                expected_pr=7,
                expected_thread_id="PRRT_other",
            ),
        )
        self.assertIn(
            "base target",
            MODULE.validate_command_target(
                payload,
                repository="jscraik/configs",
                expected_repo="jscraik/configs",
                expected_pr=7,
                expected_thread_id="PRRT_allowed",
                expected_base="release",
            ),
        )
        self.assertIn(
            "head target",
            MODULE.validate_command_target(
                payload,
                repository="jscraik/configs",
                expected_repo="jscraik/configs",
                expected_pr=7,
                expected_thread_id="PRRT_allowed",
                expected_head="owner:other",
            ),
        )

    def test_review_reconciliation_blocks_when_no_threads_remain(self) -> None:
        with patch.object(
            MODULE,
            "review_threads",
            return_value=({"unresolved_threads": 0, "truncated": False}, None),
        ):
            result = MODULE.review_reconciliation_lane(Path.cwd(), {"number": 7}, "a" * 40)

        self.assertEqual(result["status"], "blocked")

    def test_pending_ci_is_observed_without_granting_merge_readiness(self) -> None:
        head = "a" * 40
        pr = required_check_pr(
            [{"name": "test", "status": "IN_PROGRESS", "conclusion": ""}],
            head,
        )
        for phase in ("review_inspection", "review_reconciliation", "update"):
            with self.subTest(phase=phase):
                result = MODULE.phase_checks_lane(pr, head, phase)
                self.assertEqual(result["status"], "pass" if phase != "update" else "blocked")
                if phase != "update":
                    self.assertFalse(result["details"]["acceptance_claims_proven"])
                    self.assertEqual(result["details"]["ci_status"], "blocked")
        for rollup in ([], [{"name": "test", "conclusion": "FAILURE", "status": "COMPLETED"}],
                       [{"name": "test", "status": "MYSTERY"}], [None]):
            inspection = MODULE.phase_checks_lane({**pr, "statusCheckRollup": rollup}, head, "review_inspection")
            self.assertEqual(inspection["status"], "pass")
            self.assertFalse(inspection["details"]["acceptance_claims_proven"])
            snapshot = {**pr, "statusCheckRollup": rollup}
            outcome = MODULE.phase_checks_lane(snapshot, head, "review_reconciliation")
            self.assertEqual(outcome["status"] == "pass", bool(rollup and rollup[0] and rollup[0].get("conclusion") == "FAILURE"))
            self.assertNotEqual(MODULE.phase_checks_lane(snapshot, head, "update")["status"], "pass")
        failed = required_check_pr([{"name": "lint", "state": "FAILURE"}], head)
        result = MODULE.phase_checks_lane(failed, head, "review_reconciliation")
        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["details"]["ci_status"], "fail")
        self.assertTrue(result["details"]["failures"])
        self.assertFalse(result["details"]["acceptance_claims_proven"])
        self.assertEqual(result["details"]["policy_digest"], failed["requiredCheckPolicy"]["digest"])
        self.assertEqual(MODULE.phase_checks_lane(failed, head, "update")["status"], "fail")
        for change in ({"headRefOid": "b" * 40}, {"requiredCheckPolicy": None},
                       {"requiredCheckEvidence": []}, {"statusCheckRollup": []},
                       {"statusCheckRollup": [{"name": "unknown", "state": "UNKNOWN"}]}):
            self.assertNotEqual(MODULE.phase_checks_lane(failed | change, head, "review_reconciliation")["status"], "pass")
        self.assertEqual(MODULE.phase_checks_lane(pr, "b" * 40, "review_inspection")["status"], "blocked")

    def test_non_create_recheck_queries_and_binds_the_explicit_pr(self) -> None:
        head = "a" * 40
        expected_url = "https://github.com/o/r/pull/7"
        substituted_pr = {
            "headRefOid": head,
            "number": 8,
            "url": "https://github.com/o/r/pull/8",
        }
        with (
            patch.object(MODULE, "gh_pr", return_value=(substituted_pr, None)) as hosted_pr,
            patch.object(MODULE, "phase_checks_lane") as checks,
        ):
            error = MODULE.recheck_hosted_state(
                Path.cwd(),
                "update",
                head,
                expected_pr=7,
                expected_repo="o/r",
                expected_pr_url=expected_url,
            )

        self.assertIn("PR number changed", error or "")
        hosted_pr.assert_called_once_with(Path.cwd(), number=7)
        checks.assert_not_called()

    def test_non_create_recheck_requires_complete_target_identity(self) -> None:
        cases = (
            ({}, "explicit PR number"),
            ({"expected_pr": 7}, "explicit repository"),
            (
                {"expected_pr": 7, "expected_repo": "o/r"},
                "recorded PR URL",
            ),
        )
        for identity, expected_error in cases:
            with self.subTest(identity=identity), patch.object(
                MODULE, "gh_pr"
            ) as hosted_pr:
                error = MODULE.recheck_hosted_state(
                    Path.cwd(), "update", "a" * 40, **identity
                )

            self.assertIn(expected_error, error or "")
            hosted_pr.assert_not_called()

    def test_non_create_recheck_rejects_noncanonical_url_identity(self) -> None:
        head = "a" * 40
        for url in (
            "https://github.com/other/repo/pull/7",
            "http://github.com/o/r/pull/7",
            "https://github.com/o/r/pull/7?redirected=true",
        ):
            pr = {"headRefOid": head, "number": 7, "url": url}
            with (
                self.subTest(url=url),
                patch.object(MODULE, "gh_pr", return_value=(pr, None)),
                patch.object(MODULE, "phase_checks_lane") as checks,
            ):
                error = MODULE.recheck_hosted_state(
                    Path.cwd(),
                    "update",
                    head,
                    expected_pr=7,
                    expected_repo="o/r",
                    expected_pr_url=pr["url"],
                )

            self.assertIn("repository identity is invalid", error or "")
            checks.assert_not_called()

    def test_create_recheck_preserves_the_branch_lookup(self) -> None:
        with patch.object(MODULE, "gh_pr", return_value=(None, None)) as hosted_pr:
            error = MODULE.recheck_hosted_state(
                Path.cwd(), "create", "a" * 40
            )

        self.assertIsNone(error)
        hosted_pr.assert_called_once_with(Path.cwd())

    def test_review_receipt_consumption_allows_pending_ci_but_rechecks_identity(self) -> None:
        self.check_read_only_inspection()
        head = "a" * 40
        pr = {**required_check_pr([{"name": "test", "status": "IN_PROGRESS"}], head),
              "number": 7, "state": "OPEN", "url": "https://github.com/o/r/pull/7"}
        identity = {
            "expected_pr": 7,
            "expected_repo": "o/r",
            "expected_pr_url": pr["url"],
        }
        for phase in ("review_inspection", "review_reconciliation"):
            with self.subTest(phase=phase), patch.object(MODULE, "gh_pr", return_value=(pr, None)), patch.object(
                MODULE, "review_reconciliation_lane", return_value={"status": "pass", "details": {"unresolved_thread_ids": ["thread"]}}
            ):
                self.assertIsNone(
                    MODULE.recheck_hosted_state(
                        Path.cwd(), phase, head, **identity
                    )
                )
                original = pr["statusCheckRollup"]
                for changed in ([{"name": "test", "status": "COMPLETED", "conclusion": "FAILURE"}],
                                [{"name": "test", "status": "MYSTERY"}],
                                []):
                    pr["statusCheckRollup"] = changed
                    outcome = MODULE.recheck_hosted_state(
                        Path.cwd(), phase, head, **identity
                    )
                    if phase == "review_inspection" or (changed and changed[0].get("conclusion") == "FAILURE"):
                        self.assertIsNone(outcome)
                    else:
                        self.assertIn("hosted checks changed", outcome)
                pr["statusCheckRollup"] = original
                self.assertIn(
                    "head changed",
                    MODULE.recheck_hosted_state(
                        Path.cwd(), phase, "b" * 40, **identity
                    ),
                )
                self.assertIn(
                    "target review thread",
                    MODULE.recheck_hosted_state(
                        Path.cwd(),
                        "review_reconciliation",
                        head,
                        expected_thread_id="other",
                        **identity,
                    ),
                )

    def check_read_only_inspection(self):
        root, head, base = Path.cwd(), 'a' * 40, 'b' * 40
        args = MODULE.argparse.Namespace(repo_root=root, base='main', remote='origin',
            phase='review_inspection', scope_file=root / 'scope.txt', review_waiver_file=None,
            write_receipt=False, check_receipt=False)
        pr = {'number': 7, 'state': 'OPEN', 'url': 'https://github.com/o/r/pull/7',
              'headRefOid': head, 'baseRefName': 'main', 'baseRefOid': base}
        with self.inspection_checkout(root, head, base), self.inspection_lanes(root, pr) as dirty:
            self.check_inspection_report(args)
            self.check_inspection_receipt(args, dirty)
            self.check_inspection_rejections(args, dirty, pr)

    @contextmanager
    def inspection_checkout(self, root, head, base):
        with (
            patch.object(MODULE, 'resolve_root', return_value=root),
            patch.object(MODULE, 'current_worktree', return_value=('codex/test', head, 'main', '.git', '.git')),
            patch.object(MODULE, 'git', return_value=base),
            patch.object(MODULE, 'remote_sha', side_effect=lambda root, remote, ref: base if ref == 'main' else head),
            patch.object(MODULE, 'run_command', return_value=subprocess.CompletedProcess([], 0, '', '')),
        ):
            yield

    @contextmanager
    def inspection_lanes(self, root, pr):
        with (
            patch.object(MODULE, 'dirty_lane', return_value=MODULE.lane('fail', 'local edits')) as dirty,
            patch.object(MODULE, 'worktree_lane', return_value=MODULE.lane('pass', 'registered')),
            patch.object(MODULE, 'parse_scope', return_value=(['source.py'], 'e' * 64)),
            patch.object(MODULE, 'changed_paths', return_value=['source.py']),
            patch.object(MODULE, 'gh_pr', return_value=(pr, None)),
            patch.object(MODULE, 'phase_checks_lane', return_value=MODULE.lane('pass', 'observed')),
            patch.object(MODULE, 'default_receipt', return_value=root / 'receipt.json'),
        ):
            yield dirty

    def check_inspection_report(self, args):
        report = MODULE.build_result(args)
        self.assertEqual(report['status'], 'pass', report)
        self.assertNotIn('receipt', report)
        self.assertEqual(report['authority']['allowed_mutations'], [])
        self.assertEqual(report['lanes']['reviews']['details']['allowed_mutations'], [])
        self.assertTrue(MODULE.validate_receipt_schema(report))

    def check_inspection_receipt(self, args, dirty):
        args.write_receipt = True
        self.assertEqual(MODULE.build_result(args)['status'], 'fail')
        dirty.return_value = MODULE.lane('pass', 'clean')
        receipt = MODULE.build_result(args)
        self.assertIsNone(MODULE.validate_receipt_schema(receipt))
        self.assertEqual(receipt['authority']['allowed_mutations'], ['review_request_comment'])

    def check_inspection_rejections(self, args, dirty, pr):
        args.write_receipt = False
        dirty.return_value = MODULE.lane('blocked', 'inventory unavailable')
        self.assertEqual(MODULE.build_result(args)['status'], 'blocked')
        dirty.return_value = MODULE.lane('fail', 'local edits')
        pr['headRefOid'] = 'c' * 40
        self.assertNotEqual(MODULE.build_result(args)['status'], 'pass')

    def test_update_receipt_rechecks_current_hosted_checks_and_reviews(self) -> None:
        head = "a" * 40
        pr = {
            "headRefOid": head,
            "number": 7,
            "url": "https://github.com/o/r/pull/7",
        }
        with (
            patch.object(MODULE, "gh_pr", return_value=(pr, None)),
            patch.object(MODULE, "checks_lane", return_value={"status": "pass", "evidence": "checks pass"}),
            patch.object(MODULE, "reviews_lane", return_value={"status": "pass", "evidence": "reviews pass"}),
        ):
            error = MODULE.recheck_hosted_state(
                Path.cwd(),
                "update",
                head,
                expected_pr=7,
                expected_repo="o/r",
                expected_pr_url=pr["url"],
            )

        self.assertIsNone(error)

    def test_receipt_recheck_rejects_changed_required_check_policy(self) -> None:
        head = "a" * 40
        pr = required_check_pr(
            [{"name": "validate", "state": "SUCCESS"}],
            head,
        )
        pr.update(number=7, url="https://github.com/o/r/pull/7")
        with (
            patch.object(MODULE, "gh_pr", return_value=(pr, None)),
            patch.object(MODULE, "reviews_lane", return_value={"status": "pass", "evidence": "reviews pass"}),
        ):
            error = MODULE.recheck_hosted_state(
                Path.cwd(),
                "update",
                head,
                expected_check_policy_digest="c" * 64,
                expected_pr=7,
                expected_repo="o/r",
                expected_pr_url=pr["url"],
            )

        self.assertEqual(error, "required-check policy changed after the receipt was written")

    def test_update_receipt_blocks_when_hosted_base_branch_changes(self) -> None:
        head = "a" * 40
        pr = {"headRefOid": head, "baseRefName": "release", "baseRefOid": "b" * 40,
              "number": 7, "url": "https://github.com/o/r/pull/7"}
        with patch.object(MODULE, "gh_pr", return_value=(pr, None)):
            error = MODULE.recheck_hosted_state(
                Path.cwd(),
                "update",
                head,
                expected_pr=7,
                expected_repo="o/r",
                expected_pr_url=pr["url"],
                base_branch="main",
                base_sha="b" * 40,
            )

        self.assertEqual(
            error, "hosted PR base branch changed after the receipt was written"
        )

    def test_update_receipt_blocks_when_hosted_base_commit_changes(self) -> None:
        head = "a" * 40
        pr = {"headRefOid": head, "baseRefName": "main", "baseRefOid": "c" * 40,
              "number": 7, "url": "https://github.com/o/r/pull/7"}
        with patch.object(MODULE, "gh_pr", return_value=(pr, None)):
            error = MODULE.recheck_hosted_state(
                Path.cwd(),
                "update",
                head,
                expected_pr=7,
                expected_repo="o/r",
                expected_pr_url=pr["url"],
                base_branch="main",
                base_sha="b" * 40,
            )

        self.assertEqual(
            error, "hosted PR base commit changed after the receipt was written"
        )

    def test_update_receipt_blocks_when_hosted_checks_change(self) -> None:
        head = "a" * 40
        pr = {
            "headRefOid": head,
            "number": 7,
            "url": "https://github.com/o/r/pull/7",
        }
        with (
            patch.object(MODULE, "gh_pr", return_value=(pr, None)),
            patch.object(
                MODULE,
                "checks_lane",
                return_value={"status": "blocked", "evidence": "tests are still pending"},
            ),
        ):
            error = MODULE.recheck_hosted_state(
                Path.cwd(),
                "update",
                head,
                expected_pr=7,
                expected_repo="o/r",
                expected_pr_url=pr["url"],
            )

        self.assertIn("hosted checks changed", error or "")

    def test_review_reconciliation_recheck_does_not_require_approval(self) -> None:
        head = "a" * 40
        pr = {"headRefOid": head, "number": 7,
              "url": "https://github.com/o/r/pull/7"}
        with (
            patch.object(MODULE, "gh_pr", return_value=(pr, None)),
            patch.object(MODULE, "checks_lane", return_value={"status": "pass", "evidence": "checks pass"}),
            patch.object(
                MODULE,
                "review_reconciliation_lane",
                return_value={"status": "pass", "evidence": "threads admitted"},
            ),
            patch.object(MODULE, "reviews_lane") as final_reviews,
        ):
            error = MODULE.recheck_hosted_state(
                Path.cwd(),
                "review_reconciliation",
                head,
                expected_pr=7,
                expected_repo="o/r",
                expected_pr_url=pr["url"],
            )

        self.assertIsNone(error)
        final_reviews.assert_not_called()

    def test_human_clearance_modes_reject_later_bot_findings(self) -> None:
        head = "a" * 40
        human_approval = {
            "state": "APPROVED",
            "commit": {"oid": head},
            "user": {"login": "reviewer", "type": "User"},
        }
        bot_user = {"id": 136622811, "login": "coderabbitai[bot]", "type": "Bot"}
        finding_body = f"Finding for {head}: unsafe validation remains."
        for mode in ("human_approval", "solo_review_waiver"):
            for source in ("formal_review", "inline_comment", "issue_comment"):
                with self.subTest(mode=mode, source=source):
                    reviews = [human_approval]
                    inline_comments = []
                    issue_entries = []
                    finding = {
                        "user": bot_user,
                        "body": finding_body,
                        "created_at": "2026-11-22T17:00:00Z",
                    }
                    if source == "formal_review":
                        reviews.append({
                            **finding,
                            "state": "COMMENTED",
                            "commit_id": head,
                            "submitted_at": finding["created_at"],
                        })
                    elif source == "inline_comment":
                        inline_comments.append({**finding, "commit_id": head})
                    else:
                        issue_entries.append(finding)
                    pr = {"number": 7, "reviewDecision": "APPROVED", "reviews": reviews}
                    waiver = {"authorized_by": "reviewer"} if mode == "solo_review_waiver" else None
                    with (
                        patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
                        patch.object(MODULE, "review_comments", return_value=(inline_comments, None)),
                        patch.object(MODULE, "issue_comments", return_value=(issue_entries, None)),
                    ):
                        result = MODULE.reviews_lane(Path.cwd(), pr, head, waiver)
                    self.assertEqual(result["status"], "fail")
                    self.assertEqual(result["details"]["outstanding_bot_concerns"], ["CodeRabbit"])
    def test_human_approval_requires_complete_bot_inventories(self) -> None:
        head = "a" * 40
        pr = {
            "number": 7,
            "reviewDecision": "APPROVED",
            "reviews": [{
                "state": "APPROVED",
                "commit_id": head,
                "user": {"login": "reviewer", "type": "User"},
            }],
        }
        for unavailable in ("inline", "issue"):
            with (
                self.subTest(unavailable=unavailable),
                patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
                patch.object(
                    MODULE,
                    "review_comments",
                    return_value=([], "inline review inventory unavailable") if unavailable == "inline" else ([], None),
                ),
                patch.object(
                    MODULE,
                    "issue_comments",
                    return_value=([], "issue comment inventory unavailable") if unavailable == "issue" else ([], None),
                ),
            ):
                result = MODULE.reviews_lane(Path.cwd(), pr, head)
            self.assertEqual(result["status"], "blocked")
            self.assertIn("inventory unavailable", result["evidence"])
    def test_human_approval_accepts_later_bot_clearance(self) -> None:
        head = "a" * 40
        bot_user = {"id": 136622811, "login": "coderabbitai[bot]", "type": "Bot"}
        pr = {
            "number": 7,
            "reviewDecision": "APPROVED",
            "reviews": [
                {
                    "state": "APPROVED",
                    "commit_id": head,
                    "user": {"login": "reviewer", "type": "User"},
                },
                {
                    "state": "COMMENTED",
                    "commit_id": head,
                    "user": bot_user,
                    "body": f"No findings for {head}.",
                    "submitted_at": "2026-11-22T17:01:00Z",
                },
            ],
        }
        finding = {
            "user": bot_user,
            "body": f"Finding for {head}: unsafe validation remains.",
            "created_at": "2026-11-22T17:00:00Z",
        }
        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=([finding], None)),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["details"]["review_mode"], "human_approval")

        with (
            patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0, "truncated": False}, None)),
            patch.object(MODULE, "review_comments", return_value=([], None)),
            patch.object(MODULE, "issue_comments", return_value=([finding], None)),
            patch.object(MODULE, "_inspection_provenance_matches", return_value=False),
        ):
            result = MODULE.reviews_lane(Path.cwd(), pr, head)
        self.assertEqual(result["status"], "fail")
        self.assertIn("provenance does not match", result["evidence"])

    def test_ready_requires_matching_mutation_response_and_readback(self):
        args, snapshot = self.lifecycle_data()
        args.write_receipt, args.apply_lifecycle = False, True
        receipt = {'schema_version': 'pr-lifecycle/v1', 'status': 'pass', 'operation': 'ready',
                   'checked_at': MODULE.datetime.now(MODULE.UTC).isoformat(),
                   'acceptance_claims_proven': False, 'snapshot': snapshot,
                   'after': {'state': 'open', 'draft': False}}
        ready = snapshot['target'] | receipt['after']
        readback = self.lifecycle_response(ready)
        mutation = self.ready_response(ready)
        cases = {
            'wrong node': (self.ready_response(ready, fields={'id': 'PR_other'}), readback),
            'wrong head': (self.ready_response(ready, fields={'headRefOid': 'f' * 40}), readback),
            'wrong state': (self.ready_response(ready, fields={'state': 'CLOSED'}), readback),
            'still draft': (self.ready_response(ready, fields={'isDraft': True}), readback),
            'non-boolean draft': (self.ready_response(ready, fields={'isDraft': 0}), readback),
            'GraphQL errors': (self.ready_response(ready, errors=[{'message': 'fixture error'}]), readback),
            'missing response fields': (subprocess.CompletedProcess([], 0, '{}', ''), readback),
            'invalid JSON': (subprocess.CompletedProcess([], 0, '{', ''), readback),
            'wrong readback': (mutation, self.lifecycle_response(ready | {'draft': True})),
            'unavailable readback': (mutation, subprocess.CompletedProcess([], 1, '', '')),
        }
        for case, responses in cases.items():
            with (
                self.subTest(case=case),
                patch.object(MODULE, '_lifecycle_snapshot', return_value=snapshot),
                patch.object(MODULE._scope, 'require_policy_repository_path'),
                patch.object(MODULE._scope, 'require_policy_repository_identity'),
                patch.object(MODULE._scope, 'policy_repository_read', return_value=json.dumps(receipt).encode()),
                patch.object(MODULE, 'run_command', side_effect=responses) as hosted,
            ):
                with self.assertRaises(MODULE.LifecycleOutcomeUnverified):
                    MODULE._lifecycle_execute(Path('/fixture'), args, 'identity')
                self.assertEqual(hosted.call_count, 2)


    def test_write_receipt_preserves_scope_mismatch_and_rejects_unparsed_scope(self) -> None:
        root = Path("/fixture")
        head, base = "a" * 40, "b" * 40
        receipt = root / "receipt.json"
        for scope_args, scope_text, expected_exit in (
            (["--scope-file", "scope.txt"], b"declared.py\n", 1),
            (["--scope-file", "scope.txt"], b"/invalid.py\n", 2),
            ([], b"", 2),
        ):
            with (
                self.subTest(scope_args=scope_args, scope_text=scope_text),
                patch("sys.argv", ["pr-readiness", "--phase", "create", "--write-receipt", *scope_args]),
                patch("sys.stdout", new_callable=io.StringIO) as output,
                patch.object(MODULE, "resolve_root", return_value=root),
                patch.object(MODULE, "current_worktree", return_value=("candidate", head, "main", ".git", ".git")),
                patch.object(MODULE, "git", return_value=base),
                patch.object(MODULE, "remote_sha", side_effect=[base, head]),
                patch.object(MODULE, "run_command", return_value=subprocess.CompletedProcess([], 0)),
                patch.object(MODULE, "dirty_lane", return_value=MODULE.lane("pass", "clean")),
                patch.object(MODULE, "worktree_lane", return_value=MODULE.lane("pass", "valid worktree")),
                patch.object(MODULE, "changed_paths", return_value=["extra.py"]),
                patch.object(MODULE, "gh_pr", return_value=(None, None)),
                patch.object(MODULE._scope, "require_policy_repository_path"),
                patch.object(MODULE._scope, "policy_repository_identity"),
                patch.object(MODULE._scope, "require_policy_repository_identity"),
                patch.object(MODULE._scope, "policy_repository_receipt", return_value=receipt),
                patch.object(MODULE._scope, "policy_repository_read", return_value=scope_text) as read,
                patch.object(MODULE._scope, "write_policy_repository_receipt") as write,
            ):
                self.assertEqual(MODULE.main(), expected_exit, output.getvalue())
                if expected_exit == 2:
                    write.assert_not_called()
                    continue
                write.assert_called_once()
                saved = json.loads(write.call_args.args[2])
                self.assertEqual(saved["lanes"]["scope"]["details"]["declared_paths"], ["declared.py"])
                self.assertEqual(saved["lanes"]["scope"]["details"]["undeclared"], ["extra.py"])
                self.assertIn({"code": "scope_mismatch", "reason": "extra.py"}, saved["blockers"])
                read.return_value = write.call_args.args[2]
                _, error = MODULE.validate_receipt(receipt, MODULE.parse_args())
                self.assertEqual(error, "receipt status is 'fail'")


HISTORY_HEAD = "a" * 40
HISTORY_OLD = "b" * 40
HISTORY_RUN = "11111111-2222-4333-8444-555555555555"
HISTORY_NARRATIVE = (
    "The change clarifies authoring entry points and separates mechanical checker results from "
    "missing evidence and human review requirements, with corresponding regression tests. "
    "No actionable concerns were identified within the supplied reconciliation scope."
)


def history_approval():
    return {
        "id": 12, "commit_id": HISTORY_OLD, "state": "DISMISSED",
        "user": {"login": "tessl-reviewer[bot]", "type": "Bot", "id": 325629464},
        "body": MODULE.TESSL_ZERO_FINDING_REVIEW_TEMPLATE.format(run=HISTORY_RUN, narrative=HISTORY_NARRATIVE),
    }


def history_native_check():
    return {
        "id": 22, "name": "Tessl Reviewer", "head_sha": HISTORY_OLD,
        "app": {"id": 4850038, "slug": "tessl-reviewer"},
        "status": "completed", "conclusion": "success",
        "details_url": "https://tessl.io/go/code-review-runs/" + HISTORY_RUN,
        "output": {"title": "Tessl Reviewer approved", "annotations_count": 0, "text": None,
                   "summary": "Review 12 is available on this pull request."},
    }


def history_joined(review, checks):
    history = {"headRefOid": HISTORY_HEAD, "tessl_historical_check_runs": {HISTORY_OLD: checks}}
    return MODULE._join_tessl_review_check(review, history)


SPLIT_HEAD_CASES = (
    (HISTORY_OLD, HISTORY_HEAD, "completed", True),
    (HISTORY_OLD, "c" * 40, "completed", True),
    (HISTORY_OLD, HISTORY_OLD, "completed", False),
    (None, HISTORY_HEAD, "completed", False),
    ("bad", HISTORY_HEAD, "completed", False),
    (HISTORY_HEAD, "bad", "completed", False),
    (HISTORY_OLD, HISTORY_HEAD, "running", False),
)


class ReviewHistoryTests(unittest.TestCase):
    def test_split_heads_requires_two_distinct_valid_completed_revisions(self):
        row = {"status": "completed", "has_any_findings": False, "has_unresolved_findings": False}
        for code, security, status, expected in SPLIT_HEAD_CASES:
            with self.subTest(code=code, security=security, status=status):
                state = {"code_review": dict(row, commit_sha=code, status=status),
                         "security_review": dict(row, commit_sha=security)}
                body = "<!-- codex-pull-request-review-summary -->\n<!-- codex-review-state:v1 " + json.dumps(state) + " -->"
                hints = MODULE._review_blocker_shape_hints("chatgpt-codex-connector", "comment", body, HISTORY_HEAD)
                self.assertEqual("codex_code_and_security_heads_differ" in hints, expected)


    def test_hosted_history_fetches_once_and_checks_output(self):
        hosted = MODULE._hosted_gate
        ctx = hosted.GhPrContext.__new__(hosted.GhPrContext)
        ctx.root, ctx.slug, ctx.hostname = Path.cwd(), "owner/repo", "github.com"
        ctx.pr = {"headRefOid": HISTORY_HEAD}
        ctx.reviews = [history_approval(), history_approval()]
        with patch.object(MODULE, "tessl_check_inventory", side_effect=[([], None), ([history_native_check()], None)]) as fetch:
            ctx.collect_tessl()
        self.assertEqual([call.args[2] for call in fetch.call_args_list], [HISTORY_HEAD, HISTORY_OLD])
        review = MODULE._join_tessl_review_check(ctx.reviews[0], ctx.pr)
        self.assertTrue(MODULE._tessl_historical_clean_review(review))
        self.assertFalse(MODULE._tessl_review_is_acceptable(review, HISTORY_HEAD))

    def test_authenticated_current_approval_cannot_reuse_historical_exception(self):
        current = {"headRefOid": HISTORY_OLD, "tessl_check_runs": [history_native_check()]}
        review = MODULE._join_tessl_review_check(history_approval() | {"state": "APPROVED"}, current)
        self.assertTrue(review["tessl_check_verified"])
        self.assertTrue(review["tessl_check_output_verified"])
        self.assertFalse(MODULE._tessl_review_is_acceptable(review, HISTORY_OLD))

    def test_dismissed_review_is_neutral_only_on_the_previous_revision(self):
        item = history_joined(history_approval(), [history_native_check()])
        self.assertEqual(MODULE.outstanding_bot_concerns([item], [], [], HISTORY_HEAD), [])
        self.assertFalse(MODULE._bot_review_is_acceptable(item, HISTORY_HEAD))
        self.assertFalse(MODULE._tessl_review_is_acceptable(item, HISTORY_OLD))
        self.assertEqual(MODULE.outstanding_bot_concerns([item], [], [], HISTORY_OLD), ["Tessl Reviewer"])
        finding = history_approval() | {"id": 13, "body": "Fix missing input", "state": "CHANGES_REQUESTED"}
        self.assertEqual(MODULE.outstanding_bot_concerns([finding, item], [], [], HISTORY_HEAD), ["Tessl Reviewer"])

    def test_requires_exact_review_and_authorship(self):
        item = history_approval()
        for change in (
            {"id": 13}, {"user": item["user"] | {"id": 1}}, {"state": "CHANGES_REQUESTED"},
            {"body": item["body"] + "\nFinding: fix input"},
            {"body": item["body"].replace("findings-total=0", "findings-total=1")},
            {"body": item["body"].replace("findings-unplaced=0", "findings-unplaced=1")},
            {"body": item["body"].replace("No actionable", "Several actionable")},
        ):
            with self.subTest(change=change):
                self.assertFalse(MODULE._tessl_historical_clean_review(history_joined(item | change, [history_native_check()])))

    def test_requires_one_matching_success_with_no_annotations(self):
        check = history_native_check()
        for checks in (
            [], [check, check], [check | {"head_sha": HISTORY_HEAD}], [check | {"details_url": "wrong"}],
            [check | {"app": check["app"] | {"id": 2}}], [check | {"conclusion": "failure"}],
            [check | {"output": check["output"] | {"annotations_count": 1}}],
            [check | {"output": check["output"] | {"text": "finding"}}],
        ):
            with self.subTest(checks=checks):
                self.assertFalse(MODULE._tessl_historical_clean_review(history_joined(history_approval(), checks)))

    def test_skipped_review_with_retained_summary_is_not_clearance(self):
        body = ("<!-- This is an auto-generated comment: summarize by coderabbit.ai -->\n"
                "<!-- This is an auto-generated comment: skip review by coderabbit.ai -->\n"
                "> ## Review skipped\n<!-- recent_review_status_start -->\n"
                "No actionable comments were generated in the recent review.\n"
                "<!-- recent_review_status_end -->\n<!-- walkthrough_start -->details<!-- walkthrough_end -->")
        item = {"user": {"login": "coderabbitai[bot]"}, "body": body}
        hints = {}
        self.assertEqual(MODULE.outstanding_bot_concerns([], [], [item], HISTORY_HEAD, diagnostics=hints), ["CodeRabbit"])
        self.assertIn("coderabbit_review_skipped", hints["CodeRabbit"])
        self.assertIn("coderabbit_nonempty_review_sections", hints["CodeRabbit"])

    def test_security_from_another_commit_stays_unresolved(self):
        code = {"commit_sha": HISTORY_HEAD, "status": "completed", "has_any_findings": False,
                "has_unresolved_findings": False}
        security = code | {"commit_sha": HISTORY_OLD, "has_any_findings": None, "has_unresolved_findings": None}
        state = json.dumps({"code_review": code, "security_review": security})
        body = "<!-- codex-pull-request-review-summary -->\n<!-- codex-review-state:v1 " + state + " -->"
        hints = {}
        item = {"user": {"login": "chatgpt-codex-connector[bot]"}, "body": body}
        self.assertEqual(MODULE.outstanding_bot_concerns([], [], [item], HISTORY_HEAD, diagnostics=hints), ["Codex"])
        self.assertIn("codex_code_and_security_heads_differ", hints["Codex"])
        self.assertNotIn("codex_code_and_security_heads_differ", MODULE._review_blocker_shape_hints(
            "chatgpt-codex-connector", "comment", body.replace(HISTORY_OLD, HISTORY_HEAD), HISTORY_HEAD))


def load_tests(loader, tests, pattern):
    """Include provider completion regressions in the maintained policy lane."""
    from codex.scripts.tests import (
        test_pr_coderabbit_structured,
        test_pr_codex_completion,
        test_pr_maintainer_acceptance,
    )

    tests.addTests(loader.loadTestsFromModule(test_pr_codex_completion))
    tests.addTests(loader.loadTestsFromModule(test_pr_coderabbit_structured))
    tests.addTests(loader.loadTestsFromModule(test_pr_maintainer_acceptance))
    return tests


class TesslReviewTests(unittest.TestCase):
    def test_project_preflight_approval_requires_the_native_review_id_and_zero_annotations(self):
        head = 'a' * 40
        run = '01a19712-8790-71a8-b1a7-553041dc02cf'
        observed_narrative = (
            "The change adds a read-only preflight that reads tessl.json at the selected Git revision and compares "
            "both live workspace and project identifiers with the loop. Documentation describes the operator check "
            "before labeling, and focused tests cover matching, mismatched, and empty loop identifiers. No actionable "
            "concerns were supplied for reconciliation; no findings are surfaced."
        )
        prior = (Path(__file__).parent / 'fixtures/tessl-missing-description-clean.txt').read_text().rstrip('\n')
        heading, marker, tail = prior.partition("### Changes approved\n\n")
        _, trailer, footer = tail.partition("\n\n<details>")
        body = heading + marker + observed_narrative + trailer + footer
        review = {'id': 123, 'user': {'login': 'tessl-reviewer[bot]', 'type': 'Bot', 'id': 325629464},
                  'state': 'APPROVED', 'commit_id': head, 'submitted_at': '2026-11-01T12:00:00Z', 'body': body}
        output = {'title': 'Tessl Reviewer approved', 'summary': 'Review 123 is available on this pull request.',
                  'annotations_count': 0, 'text': None}
        check = {'id': 42, 'name': 'Tessl Reviewer', 'status': 'completed', 'conclusion': 'success',
                 'head_sha': head, 'app': {'id': 4850038, 'slug': 'tessl-reviewer'}, 'output': output,
                 'details_url': 'https://tessl.io/go/code-review-runs/' + run}

        for candidate, checks, expected in (
            (review, [check], True),
            (review, [], False),
            (review, [check, {**check, 'id': 43}], False),
            (review, [{**check, 'output': None}], False),
            (review, [{**check, 'app': {**check['app'], 'id': 2}}], False),
            ({**review, 'id': 124}, [check], False),
            ({**review, 'body': body.replace('findings-total=0', 'findings-total=1')}, [check], False),
            ({**review, 'body': body.replace(observed_narrative, 'Unknown review narrative.')}, [check], False),
            ({**review, 'body': body + '\nP1: unsafe input remains'}, [check], False),
            (review, [{**check, 'output': {**output, 'annotations_count': 1}}], False),
            (review, [{**check, 'output': {**output, 'annotations_count': False}}], False),
            (review, [{**check, 'output': {**output, 'text': 'P1: unsafe input remains'}}], False),
        ):
            with self.subTest(candidate=candidate.get('id'), checks=checks, expected=expected):
                joined = MODULE._join_tessl_review_check(candidate, {'headRefOid': head, 'tessl_check_runs': checks})
                self.assertEqual(MODULE._bot_review_is_acceptable(joined, head), expected)
                self.assertEqual(MODULE.outstanding_bot_concerns([joined], [], [], head),
                                 [] if expected else ['Tessl Reviewer'])

        next_head = 'b' * 40
        current_pr = {'number': 7, 'url': 'https://github.com/o/r/pull/7', 'headRefOid': next_head,
                      'baseRefName': 'main', 'baseRefOid': 'c' * 40, 'tessl_check_runs': []}
        with (patch.object(MODULE, 'run_command', return_value=subprocess.CompletedProcess(
                  [], 0, json.dumps(current_pr), '')),
              patch.object(MODULE, 'repository_slug', return_value=('o/r', None)),
              patch.object(MODULE, 'required_checks_snapshot', return_value=({}, [], None)),
              patch.object(MODULE, 'review_inventory_collection', return_value=([review, review], None)),
              patch.object(MODULE, 'tessl_check_inventory', side_effect=[([], None), ([check], None)]) as inventory):
            hosted_pr, error = MODULE.gh_pr(Path.cwd(), number=7)
        self.assertIsNone(error)
        self.assertEqual([call.args[2] for call in inventory.call_args_list], [next_head, head])
        historical = MODULE._join_tessl_review_check(review, hosted_pr)
        self.assertFalse(MODULE._bot_review_is_acceptable(historical, next_head))
        self.assertFalse(MODULE._bot_review_is_acceptable(historical, head))
        self.assertEqual(MODULE.outstanding_bot_concerns([historical], [], [], next_head), [])
        finding = {**review, 'id': 122, 'state': 'CHANGES_REQUESTED',
                   'submitted_at': '2026-11-01T11:59:00Z', 'body': 'P1: unsafe input remains'}
        self.assertEqual(MODULE.outstanding_bot_concerns([finding, historical], [], [], next_head),
                         ['Tessl Reviewer'])
        for changes in (
            {'commit_id': 'b'},
            {'body': body + '\nP1: unsafe input remains'},
            {'body': body.replace('findings-total=0', 'findings-total=1')},
            {'user': {**review['user'], 'id': 1}},
            {'user': {**review['user'], 'id': 325629464.0}},
        ):
            with self.subTest(historical_changes=changes):
                candidate = {**historical, **changes}
                self.assertEqual(MODULE.outstanding_bot_concerns([candidate], [], [], next_head),
                                 ['Tessl Reviewer'])

        for checks in (
            [],
            [check, check],
            [check, {**check, 'id': 43, 'conclusion': 'failure',
                     'output': {**output, 'annotations_count': 1}}],
            [check, {**check, 'id': 43, 'status': 'in_progress', 'conclusion': None}],
            [{**check, 'head_sha': next_head}],
            [{**check, 'output': {**output, 'annotations_count': 1}}],
            [{**check, 'output': {**output, 'text': 'P1: unsafe input remains'}}],
        ):
            with self.subTest(historical_checks=checks):
                candidate = MODULE._join_tessl_review_check(
                    review, {**current_pr, 'tessl_historical_check_runs': {head: checks}})
                self.assertEqual(MODULE.outstanding_bot_concerns([candidate], [], [], next_head),
                                 ['Tessl Reviewer'])

    def test_known_historical_dismissed_clean_review_is_neutral_not_clearance(self):
        head, old = 'a' * 40, 'b' * 40
        body = (Path(__file__).parent / 'fixtures/tessl-name-mismatch-clean.txt').read_text().rstrip('\n')
        review = {'id': 123, 'user': {'login': 'tessl-reviewer[bot]', 'type': 'Bot', 'id': 325629464},
                  'state': 'DISMISSED', 'commit_id': old, 'submitted_at': '2026-11-10T14:12:12Z',
                  'body': body}
        self.assertEqual(MODULE.outstanding_bot_concerns([review], [], [], head), [])
        self.assertFalse(MODULE._bot_review_is_acceptable(review, head))
        self.assertFalse(MODULE._bot_review_is_acceptable({**review, 'commit_id': head}, head))
        run = '01a1c5cc-0702-711a-82c1-1a1cde72f069'
        check = {'id': 42, 'name': 'Tessl Reviewer', 'status': 'completed', 'conclusion': 'success',
                 'head_sha': head, 'app': {'id': 4850038, 'slug': 'tessl-reviewer'},
                 'details_url': 'https://tessl.io/go/code-review-runs/' + run}
        pr = {'headRefOid': head, 'tessl_check_runs': [check]}
        eligible = {**review, 'state': 'APPROVED', 'commit_id': head}
        historical = MODULE._join_tessl_review_check(eligible, pr)
        canonical_body = (Path(__file__).parent / 'fixtures/tessl-missing-description-clean.txt').read_text().rstrip('\n')
        canonical_check = {**check, 'details_url': 'https://tessl.io/go/code-review-runs/01a19712-8790-71a8-b1a7-553041dc02cf'}
        canonical = MODULE._join_tessl_review_check(
            {**eligible, 'body': canonical_body}, {**pr, 'tessl_check_runs': [canonical_check]})
        self.assertTrue(historical['tessl_check_verified'])
        self.assertTrue(MODULE._bot_review_is_acceptable(canonical, head))
        self.assertFalse(MODULE._bot_review_is_acceptable(historical, head))
        finding = {**review, 'id': 122, 'body': 'P1: unsafe input remains',
                   'submitted_at': '2026-11-10T14:11:00Z'}
        self.assertIn('Tessl Reviewer', MODULE.outstanding_bot_concerns([finding, review], [], [], head))
        for changes in (
            {'body': body + '\nP1: unsafe input remains'},
            {'body': body.replace('findings-total=0', 'findings-total=1')},
            {'body': body.replace('No actionable concerns were supplied', 'Actionable concerns remain')},
            {'body': body + '\n<!-- tessl-code-review:result:v1 approved=true findings-total=0 findings-unplaced=0 -->'},
            {'body': body.replace('01a1c5cc-0702-711a-82c1-1a1cde72f069', 'invalid-run')},
            {'state': 'CHANGES_REQUESTED'},
            {'user': {'login': 'tessl-reviewer[bot]', 'type': 'Bot', 'id': 1}},
        ):
            with self.subTest(changes=changes):
                self.assertIn('Tessl Reviewer', MODULE.outstanding_bot_concerns([{**review, **changes}], [], [], head))

    def test_native_bot_seat_skip_is_neutral_only_as_complete_known_status(self):
        body = MODULE.CODERABBIT_BOT_SEAT_SKIP_TEMPLATE.format(
            run='39dc3fa1-06a8-4057-8713-5c0281cb4231',
            checkbox='2708ad07-9f24-4260-9c11-7dc76a49f2e3')
        self.assertTrue(MODULE._bot_response_is_only_unavailability(body, login='coderabbitai'))
        changed_ids = MODULE.CODERABBIT_BOT_SEAT_SKIP_TEMPLATE.format(
            run='aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa',
            checkbox='bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb')
        self.assertTrue(MODULE._bot_response_is_only_unavailability(changed_ids, login='coderabbitai'))
        for changed in (body + '\nP1: Fix unsafe input.',
                        body.replace('Review skipped', 'Review skipped; unsafe input remains'),
                        body.replace('- [ ]', '- [x]'),
                        body.replace('<!-- autopilot:end -->', ''),
                        body.replace('**Commit**: Unavailable', '**Commit**: ' + 'a' * 40),
                        body.replace('39dc3fa1-06a8-4057-8713-5c0281cb4231', 'unknown-run')):
            with self.subTest(changed=changed):
                self.assertFalse(MODULE._bot_response_is_only_unavailability(changed, login='coderabbitai'))
        self.assertFalse(MODULE._bot_response_is_only_unavailability(body, login='other'))
        head = 'a' * 40
        skip = {'user': {'login': 'coderabbitai[bot]'}, 'body': body}
        self.assertEqual(MODULE.outstanding_bot_concerns([], [], [skip], head), [])
        self.assertFalse(MODULE._bot_review_is_acceptable({**skip, 'state': 'COMMENTED', 'commit_id': head}, head))
        finding = {**skip, 'body': body + '\nP1: Fix unsafe input.'}
        self.assertIn('CodeRabbit', MODULE.outstanding_bot_concerns([], [], [finding], head))

    def test_current_tessl_incremental_approval_requires_native_output_and_retains_old_concerns(self):
        head = 'a' * 40
        run = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
        reviewer = {'id': 325629464, 'login': 'tessl-reviewer[bot]', 'type': 'Bot'}
        body = MODULE.TESSL_INCREMENTAL_ZERO_FINDING_TEMPLATE.format(run=run, addressed=1)
        review = {'user': reviewer, 'id': 100, 'state': 'APPROVED', 'commit_id': head,
                  'body': body, 'submittedAt': '2026-11-22T17:00:00Z'}
        output = {'title': 'Tessl Reviewer approved', 'summary': 'Review 100 is available on this pull request.',
                  'text': None, 'annotations_count': 0}
        check = {'name': 'Tessl Reviewer', 'id': 42, 'head_sha': head,
                 'app': {'id': 4850038, 'slug': 'tessl-reviewer'}, 'status': 'completed',
                 'conclusion': 'success', 'details_url': 'https://tessl.io/go/code-review-runs/' + run,
                 'output': output}
        pr = {'headRefOid': head, 'tessl_check_runs': [check]}
        joined = MODULE._join_tessl_review_check(review, pr)
        self.assertTrue(MODULE._tessl_review_is_acceptable(joined, head))
        self.assertFalse(MODULE._tessl_review_is_acceptable(review, head))
        next_head = 'c' * 40
        dismissed = review | {'state': 'DISMISSED'}
        history = {'headRefOid': next_head, 'tessl_historical_check_runs': {head: [check]}}
        historical = MODULE._join_tessl_review_check(dismissed, history)
        self.assertEqual(MODULE.outstanding_bot_concerns([historical], [], [], next_head), [])
        self.assertFalse(MODULE._tessl_review_is_acceptable(historical, next_head))
        self.assertEqual(MODULE.outstanding_bot_concerns([dismissed], [], [], next_head), ['Tessl Reviewer'])
        for changed in (body + '\nP1: Fix unsafe input.', body.replace('1 addressed', '1 declined'),
                        body.replace('findings-total=0', 'findings-total=1')):
            self.assertFalse(MODULE._tessl_review_is_acceptable(joined | {'body': changed}, head))
        wrong_output = output | {'summary': 'Review 101 is available on this pull request.'}
        mismatched = MODULE._join_tessl_review_check(review, pr | {'tessl_check_runs': [check | {'output': wrong_output}]})
        self.assertFalse(MODULE._tessl_review_is_acceptable(mismatched, head))
        old = {'user': reviewer, 'body': 'An earlier finding still needs evidence.',
               'commit_id': 'b' * 40, 'state': 'CHANGES_REQUESTED', 'submittedAt': '2026-11-22T16:00:00Z'}
        self.assertEqual(MODULE.outstanding_bot_concerns([old, joined], [], [], head), ['Tessl Reviewer'])

    def test_sdk_pr_195_tessl_approval_requires_exact_native_check(self):
        head = '344afd7d513c8584cd8a8df959891d086ca65b68'
        run = '01a24ce5-5005-71a7-9148-dff77b87031a'
        narrative = (
            'The change publishes PID markers by writing to sibling temporary files and replacing the markers '
            'after the writes close. The diff leaves process deadlines, cancellation ordering, and cleanup '
            'assertions unchanged. No actionable concerns were identified in the supplied review material.'
        )
        body = MODULE.TESSL_ZERO_FINDING_REVIEW_TEMPLATE.format(run=run, narrative=narrative)
        review = {'id': 6212793478, 'state': 'APPROVED', 'commit_id': head, 'body': body,
                  'user': {'id': 325629464, 'login': 'tessl-reviewer[bot]', 'type': 'Bot'}}
        output = {'title': 'Tessl Reviewer approved',
                  'summary': 'Review 6212793478 is available on this pull request.',
                  'text': None, 'annotations_count': 0}
        check = {'name': 'Tessl Reviewer', 'id': 42, 'head_sha': head,
                 'app': {'id': 4850038, 'slug': 'tessl-reviewer'}, 'status': 'completed',
                 'conclusion': 'success', 'details_url': 'https://tessl.io/go/code-review-runs/' + run,
                 'output': output}
        for candidate, expected in ((check, True), (check | {'head_sha': 'a' * 40}, False),
                                    (check | {'output': output | {'annotations_count': 1}}, False)):
            pr = {'headRefOid': head, 'tessl_check_runs': [candidate]}
            joined = MODULE._join_tessl_review_check(review, pr)
            self.assertEqual(MODULE._tessl_review_is_acceptable(joined, head), expected)
            altered = joined | {'body': body.replace('No actionable', 'P1 remains. No actionable')}
            self.assertFalse(MODULE._tessl_review_is_acceptable(altered, head))

    def test_tessl_historical_advisory_requires_exact_native_approval_and_resolved_reply(self):
        head = 'a' * 40
        old = 'b' * 40
        run = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
        reviewer = {'id': 325629464, 'login': 'tessl-reviewer[bot]', 'type': 'Bot'}
        first = '2026-11-22T17:00:00Z'
        approved = '2026-11-22T17:01:00Z'
        resolved = '2026-11-22T17:01:03Z'
        title = 'Clean up temporary registration'
        finding = 'crf-aaaaaaaaaaaaaaaa'
        notice = MODULE.TESSL_AI_NOTICE
        narrative = ('1 optional suggestion. Nothing blocking.\n\n'
                     'The temporary registration can outlive preparation.\n\n'
                     '| Severity | Requires changes | Advisory |\n'
                     '| --- | ---: | ---: |\n'
                     '| Minor | 0 | 1 |\n\n'
                     '#### Advisory (1)\n\n'
                     f'- **Minor · Advisory in Standard mode** · {title}\n  `script.sh:3`')
        historical_body = MODULE.TESSL_ZERO_FINDING_REVIEW_TEMPLATE.format(run=run, narrative=narrative)
        earlier = {'id': 1, 'user': reviewer, 'state': 'DISMISSED', 'commit_id': old, 'submitted_at': first,
                   'body': historical_body.replace('findings-total=0', 'findings-total=1'),
                   'tessl_check_output_verified': True}
        approval = {'id': 2, 'user': reviewer, 'state': 'APPROVED', 'commit_id': head, 'submitted_at': approved,
                    'body': MODULE.TESSL_INCREMENTAL_ZERO_FINDING_TEMPLATE.format(run=run, addressed=1),
                    'tessl_check_output_verified': True, 'tessl_check_verified': True}
        reply_review = {'id': 3, 'user': reviewer, 'state': 'COMMENTED', 'commit_id': head,
                        'submitted_at': resolved, 'body': ''}
        review_comments = {'user': reviewer, 'commit_id': head, 'original_commit_id': old}
        original = review_comments | {
            'id': 4, 'pull_request_review_id': 1, 'path': 'script.sh', 'original_line': 3,
            'created_at': first, 'updated_at': first,
            'body': f'**Minor · Advisory in Standard mode · {title}**\n\n'
                    'Remove registration on cleanup.\n\n<sub>Correctness</sub>\n\n'
                    '<!-- tessl-code-review:lenses:v1 refs=review-correctness -->\n'
                    f'<!-- tessl-code-review:finding:v1 id={finding} -->\n\n{notice}',
        }
        reply = review_comments | {
            'id': 5, 'node_id': 'reply-node', 'pull_request_review_id': 3, 'in_reply_to_id': 4,
            'created_at': resolved, 'updated_at': resolved,
            'body': 'Addressed in the current revision. Cleanup removes the temporary registration.\n\n'
                    f'<!-- tessl-code-review:reconciliation:v1 id={finding} category=addressed -->\n\n{notice}',
        }
        pr = {'headRefOid': head, 'review_inventory_hostname': 'github.com'}
        threads = {'resolved_thread_reply_nodes': ['reply-node']}
        reviews = [earlier, approval, reply_review]
        comments = [original, reply]
        self.assertEqual(MODULE._reconciled_tessl_advisory(pr, reviews, comments, threads, head), ({1, 3}, {4, 5}))
        self.assertEqual(MODULE._reconciled_tessl_advisory(
            pr | {'review_inventory_hostname': 'github.example.test'}, reviews, comments, threads, head,
        ), (set(), set()))
        for name, changed_reviews, changed_comments, changed_threads in (
            ('unresolved thread', reviews, comments, {}),
            ('missing historical check', [earlier | {'tessl_check_output_verified': False}, *reviews[1:]], comments, threads),
            ('missing historical timestamp', [earlier | {'submitted_at': None}, *reviews[1:]], comments, threads),
            ('malformed approval timestamp', [earlier, approval | {'submitted_at': 'invalid'}, reply_review], comments, threads),
            ('extra advisory paragraph', reviews, [
                original | {'body': original['body'].replace('<sub>', 'P1: Separate concern.\n\n<sub>')}, reply,
            ], threads),
            ('missing current check', [earlier, approval | {'tessl_check_verified': False}, reply_review], comments, threads),
            ('unplaced advisory', [earlier | {'body': earlier['body'].replace('unplaced=0', 'unplaced=1')}, *reviews[1:]],
             comments, threads),
            ('another historical comment', reviews, [*comments, original | {'id': 6}], threads),
            ('mismatched anchor', reviews, [original | {'original_line': 40}, reply], threads),
            ('edited original concern', reviews, [original | {
                'updated_at': '2026-11-22T18:00:00Z',
                'body': original['body'].replace('Remove registration on cleanup.', 'A different regression remains.'),
            }, reply], threads),
            ('malformed original timestamp', reviews, [original | {'created_at': 'invalid'}, reply], threads),
            ('forged reply', reviews, [original, reply | {'user': reviewer | {'id': 1}}], threads),
            ('unrelated reply', reviews, [original, reply | {'in_reply_to_id': 50}], threads),
            ('stale reply', reviews, [original, reply | {'commit_id': old}], threads),
            ('edited reply', reviews, [original, reply | {'updated_at': '2026-11-22T18:00:00Z'}], threads),
            ('extra reply text', reviews, [original, reply | {'body': reply['body'] + '\nNew concern.'}], threads),
        ):
            with self.subTest(name=name):
                self.assertEqual(MODULE._reconciled_tessl_advisory(
                    pr, changed_reviews, changed_comments, changed_threads, head,
                ), (set(), set()))

    def test_review_lane_accepts_tessl_without_waiving_quorum_or_later_findings(self):
        head = 'a' * 40
        run = '01a19712-8790-71a8-b1a7-553041dc02cf'
        review = {'id': 123, 'user': {'login': 'tessl-reviewer[bot]', 'type': 'Bot', 'id': 325629464},
                  'state': 'APPROVED', 'commit_id': head, 'submitted_at': '2026-11-01T12:00:00Z',
                  'body': (Path(__file__).parent / 'fixtures/tessl-missing-description-clean.txt').read_text().rstrip('\n')}
        check = {'id': 42, 'name': 'Tessl Reviewer', 'status': 'completed', 'conclusion': 'success',
                 'head_sha': head, 'app': {'id': 4850038, 'slug': 'tessl-reviewer'},
                 'details_url': 'https://tessl.io/go/code-review-runs/' + run}
        pr = {'number': 114, 'headRefOid': head, 'baseRefOid': 'b' * 40,
              'reviewDecision': '', 'reviews': [review], 'tessl_check_runs': [check]}
        with (patch.object(MODULE, 'review_threads', return_value=({'unresolved_threads': 0}, None)),
              patch.object(MODULE, 'review_comments', return_value=([], None)),
              patch.object(MODULE, 'issue_comments', return_value=([], None)),
              patch.object(MODULE, 'codex_completion_review', return_value=(None, None)),
              patch.object(MODULE, 'coderabbit_completion_review', return_value=(None, None)),
              patch.object(MODULE, 'review_requirement', return_value={'required_bot_review_count': 1})):
            with self.subTest(tessl_only=True):
                self.assertNotEqual(MODULE.reviews_lane(Path.cwd(), pr, head)['status'], 'pass')
            with patch.object(MODULE, 'review_requirement', return_value={'required_bot_review_count': 2}):
                self.assertNotEqual(MODULE.reviews_lane(Path.cwd(), pr, head)['status'], 'pass')
            later = {**review, 'id': 124, 'state': 'CHANGES_REQUESTED',
                     'submitted_at': '2026-11-01T12:01:00Z', 'body': 'P1: missing input validation'}
            self.assertNotEqual(MODULE.reviews_lane(Path.cwd(), {**pr, 'reviews': [review, later]}, head)['status'], 'pass')
            self.assertNotEqual(MODULE.reviews_lane(Path.cwd(), {**pr, 'tessl_check_runs': []}, head)['status'], 'pass')
            old = {**review, 'commit_id': 'c' * 40}
            peers = [{'state': 'COMMENTED', 'commit_id': head, 'user': {'login': login},
                      'body': f'No findings for {head}.', 'submitted_at': '2026-11-01T12:01:00Z'}
                     for login in ('coderabbitai', 'chatgpt-codex-connector')]
            with patch.object(MODULE, 'review_requirement', return_value={'required_bot_review_count': 2}):
                for peer in peers:
                    with self.subTest(missing_required_peer=peer['user']['login']):
                        self.assertNotEqual(MODULE.reviews_lane(Path.cwd(), {**pr, 'reviews': [review, peer]}, head)['status'], 'pass')
                earlier = {**review, 'id': 122, 'state': 'CHANGES_REQUESTED',
                           'submitted_at': '2026-11-01T11:59:00Z', 'body': 'P1: unsafe input remains'}
                self.assertNotEqual(MODULE.reviews_lane(Path.cwd(), {**pr, 'reviews': [earlier, review, *peers]}, head)['status'], 'pass')
                self.assertEqual(MODULE.reviews_lane(Path.cwd(), {**pr, 'reviews': [review, *peers]}, head)['status'], 'pass')
                no_check = MODULE.reviews_lane(
                    Path.cwd(), {**pr, 'reviews': [review, *peers], 'tessl_check_runs': []}, head)
                self.assertNotEqual(no_check['status'], 'pass')
                self.assertIn('Tessl Reviewer', no_check['details']['outstanding_bot_concerns'])
                self.assertEqual(MODULE.reviews_lane(Path.cwd(), {**pr, 'reviews': [old, *peers]}, head)['status'], 'pass')
                dirty_old = {**old, 'body': old['body'] + '\nP1: Fix unsafe input validation.'}
                self.assertNotEqual(MODULE.reviews_lane(Path.cwd(), {**pr, 'reviews': [dirty_old, *peers]}, head)['status'], 'pass')
                history_run = '01a1c5cc-0702-711a-82c1-1a1cde72f069'
                history_body = (Path(__file__).parent / 'fixtures/tessl-name-mismatch-clean.txt').read_text().rstrip('\n')
                history = {**review, 'body': history_body}
                history_check = {**check, 'details_url': 'https://tessl.io/go/code-review-runs/' + history_run}
                history_pr = {**pr, 'tessl_check_runs': [history_check]}
                self.assertTrue(MODULE._join_tessl_review_check(history, history_pr)['tessl_check_verified'])
                cases = (('current historical', history, history_pr, 'fail'),
                         ('current canonical', review, pr, 'pass'),
                         ('old historical', {**history, 'commit_id': 'c' * 40}, history_pr, 'pass'),
                         ('dismissed old historical', {**history, 'state': 'DISMISSED', 'commit_id': 'c' * 40}, history_pr, 'pass'))
                for label, candidate, candidate_pr, expected in cases:
                    with self.subTest(tessl_review=label):
                        lane = MODULE.reviews_lane(Path.cwd(), {**candidate_pr, 'reviews': [candidate, *peers]}, head)
                        self.assertEqual(lane['status'], expected, lane)
                        if label == 'current historical':
                            self.assertIn('Tessl Reviewer', lane['details']['outstanding_bot_concerns'])

    def test_tessl_check_retrieval_rejects_unavailable_or_malformed_pages(self):
        head = "a" * 40
        with patch.object(MODULE, "run_command") as run:
            for invalid in (None, "a" * 12, "not-a-head"):
                self.assertIsNotNone(MODULE.tessl_check_inventory(Path.cwd(), "o/r", invalid)[1])
            run.assert_not_called()
        for status, payload in ((1, "{}"), (0, "invalid"), (0, "[]"), (0, "[null]"),
                                (0, '[{"check_runs": null}]'), (0, '[{"check_runs": [null]}]')):
            with self.subTest(status=status, payload=payload), patch.object(MODULE, "run_command", return_value=subprocess.CompletedProcess([], status, payload, "")):
                checks, error = MODULE.tessl_check_inventory(Path.cwd(), "o/r", head)
                self.assertEqual(checks, [])
                self.assertIsNotNone(error)
        pages = [{"check_runs": [{"id": 1}]}, {"check_runs": [{"id": 2}]}]
        with patch.object(MODULE, "run_command", return_value=subprocess.CompletedProcess([], 0, json.dumps(pages), "")) as run:
            self.assertEqual(MODULE.tessl_check_inventory(Path.cwd(), "o/r", head, "github.example"), ([{"id": 1}, {"id": 2}], None))
            self.assertIn("--paginate", run.call_args.args[0])
            self.assertIn("--slurp", run.call_args.args[0])
            self.assertIn("github.example", run.call_args.args[0])

    def test_gh_pr_propagates_tessl_check_retrieval_failure(self):
        head = "a" * 40
        pr = {"number": 7, "url": "https://github.com/o/r/pull/7", "headRefOid": head,
              "baseRefName": "main", "baseRefOid": "b" * 40}
        with (patch.object(MODULE, "run_command", return_value=subprocess.CompletedProcess([], 0, json.dumps(pr), "")),
              patch.object(MODULE, "repository_slug", return_value=("o/r", None)),
              patch.object(MODULE, "required_checks_snapshot", return_value=({"digest": "d" * 64}, [], None)),
              patch.object(MODULE, "review_inventory_collection", return_value=([{"user": {"login": "tessl-reviewer[bot]"}}], None)),
              patch.object(MODULE, "tessl_check_inventory", return_value=([], "check retrieval failed"))):
            self.assertEqual(MODULE.gh_pr(Path.cwd(), number=7), (None, "check retrieval failed"))

    def test_optional_tessl_cannot_supply_completed_repair_review_coverage(self):
        from types import SimpleNamespace
        from unittest.mock import Mock

        from codex.scripts import pr_review_clearance, pr_review_risk
        endorsement = SimpleNamespace(MARKER="pr-repair-endorsement/v1\n",
            parse_endorsement=Mock(side_effect=AssertionError("unexpected endorsement parser")),
            verify_endorsements=Mock(side_effect=RuntimeError("required reviewers reached endorsement verification")))
        head = "a" * 40
        pr = {"number": 7, "url": "https://github.com/o/r/pull/7", "author": {"login": "author"},
              "baseRefOid": "b" * 40, "reviewDecision": ""}
        reviews = [{"user": {"login": login}, "state": "APPROVED", "commit_id": head,
                    "html_url": "https://github.com/o/r/pull/7#pullrequestreview-" + str(index),
                    "body": "Inspected current tree."}
                   for index, login in enumerate(("chatgpt-codex-connector[bot]", "tessl-reviewer[bot]"), 1)]
        with (patch.dict(sys.modules, {"pr_repair_endorsement": endorsement, "pr_review_risk": pr_review_risk,
                                            "pr_review_clearance": pr_review_clearance}),
              patch.object(MODULE, "repository_slug", return_value=("o/r", None)),
              patch.object(MODULE, "changed_file_records", return_value=[{"path": "scripts/pr-readiness.py", "old_mode": "100644", "new_mode": "100644"}]),
              patch.object(MODULE, "git", side_effect=lambda root, *args: head if args[-1].endswith("^{commit}") else "c" * 40)):
            result = MODULE.repair_endorsement_lane(Path.cwd(), pr, head, reviews, [], [], require_protected_run=False)
            endorsement.verify_endorsements.assert_not_called()
            peers = [reviews[0], {**reviews[1], "user": {"login": "coderabbitai[bot]"}}]
            try:
                positive = MODULE.repair_endorsement_lane(Path.cwd(), pr, head, peers, [], [], require_protected_run=False)
            except RuntimeError as error:
                self.assertIn("required reviewers reached", str(error))
            else:
                self.fail(str(positive))
        self.assertEqual(result["evidence"], "completed independent review coverage is missing", result)
        self.assertEqual(result["details"]["completed_reviewers"], ["chatgpt-codex-connector"])

    def test_docs_only_keeps_verified_repair_with_codex_coverage_and_all_findings(self):
        from types import SimpleNamespace
        from unittest.mock import Mock

        verification = Mock(side_effect=RuntimeError("verified repair route reached"))
        endorsement = SimpleNamespace(MARKER="pr-repair-endorsement/v1\n",
                                      parse_endorsement=Mock(), verify_endorsements=verification)
        head = "a" * 40
        pr = {"number": 7, "url": "https://github.com/jscraik/dots/pull/7", "author": {"login": "author"},
              "baseRefOid": "b" * 40, "reviewDecision": ""}
        reviews = [{"user": {"login": login + "[bot]"}, "state": "COMMENTED", "commit_id": head,
                    "html_url": pr["url"] + "#pullrequestreview-" + str(index),
                    "body": "Finding requires verified repair."}
                   for index, login in enumerate(("chatgpt-codex-connector", "coderabbitai"), 1)]
        marker = {"user": {"login": "chatgpt-codex-connector[bot]"},
                  "html_url": pr["url"] + "#issuecomment-17", "body": endorsement.MARKER}
        requirement = {"documentation_only": True, "documentary_paths": ["README.md"],
                       "required_bot_review_count": 1}
        with (patch.dict(sys.modules, {"pr_repair_endorsement": endorsement}),
              patch.object(MODULE, "repository_slug", return_value=("jscraik/dots", None)),
              patch.object(MODULE, "review_requirement", return_value=requirement),
              patch.object(MODULE, "review_threads", return_value=({"unresolved_threads": 0}, None)),
              patch.object(MODULE, "review_comments", return_value=([], None)),
              patch.object(MODULE, "issue_comments", return_value=([marker], None)),
              patch.object(MODULE, "codex_completion_review", return_value=(None, None)),
              patch.object(MODULE, "coderabbit_completion_review", return_value=(None, None)),
              patch.object(MODULE, "git", side_effect=lambda root, *args: head
                           if args[-1].endswith("^{commit}") else "c" * 40)):
            with self.assertRaisesRegex(RuntimeError, "verified repair route reached"):
                MODULE.reviews_lane(Path.cwd(), {**pr, "reviews": reviews}, head)
            call = verification.call_args.kwargs
            self.assertEqual([item["author"] for item in call["review_sources"]], ["chatgpt-codex-connector"])
            self.assertEqual({item["author"] for item in call["sources"]},
                             {"chatgpt-codex-connector", "coderabbitai"})
            result = MODULE.reviews_lane(Path.cwd(), {**pr, "reviews": reviews[1:]}, head)
            self.assertEqual(result["status"], "fail", result)
            self.assertEqual(result["details"]["completed_reviewers"], [])

    def test_native_review_requires_identity_head_zero_findings_and_completed_check(self):
        head = 'a' * 40
        run = '01a19712-8790-71a8-b1a7-553041dc02cf'
        body = (Path(__file__).parent / 'fixtures/tessl-missing-description-clean.txt').read_text().rstrip('\n')
        review = {'id': 123, 'user': {'login': 'tessl-reviewer[bot]', 'type': 'Bot', 'id': 325629464},
                  'state': 'APPROVED', 'commit_id': head, 'body': body}
        check = {'id': 42, 'name': 'Tessl Reviewer', 'status': 'completed', 'conclusion': 'success',
                 'head_sha': head, 'app': {'id': 4850038, 'slug': 'tessl-reviewer'},
                 'details_url': 'https://tessl.io/go/code-review-runs/' + run}
        joined = MODULE._join_tessl_review_check(review, {'headRefOid': head, 'tessl_check_runs': [check]})
        self.assertTrue(MODULE._bot_review_is_acceptable(joined, head))
        for changes in ({'commit_id': 'b' * 40}, {'state': 'COMMENTED'}, {'state': 'CHANGES_REQUESTED'},
                        {'body': body.replace('findings-total=0', 'findings-total=1')},
                        {'body': body.replace('findings-unplaced=0', 'findings-unplaced=1')},
                        {'body': body + '\n<!-- tessl-code-review:result:v1 approved=true findings-total=0 findings-unplaced=0 -->'},
                        {'body': 'No findings for ' + head + '.'},
                        {'body': body + '\nP1: Fix unsafe input validation.'},
                        {'user': {'login': 'tessl-reviewer[bot]', 'type': 'User', 'id': 325629464}},
                        {'user': {'login': 'tessl-reviewer[bot]', 'type': 'Bot', 'id': 1}}):
            with self.subTest(changes=changes):
                self.assertFalse(MODULE._bot_review_is_acceptable({**joined, **changes}, head))
        for changes in ({'conclusion': 'failure'}, {'status': 'in_progress'}, {'conclusion': 'skipped'},
                        {'head_sha': 'b' * 40}, {'app': {'id': 1, 'slug': 'tessl-reviewer'}},
                        {'app': {'id': 4850038, 'slug': 'other'}}, {'id': True},
                        {'details_url': check['details_url'] + '-other'}):
            candidate = MODULE._join_tessl_review_check(review, {'headRefOid': head, 'tessl_check_runs': [{**check, **changes}]})
            self.assertFalse(MODULE._bot_review_is_acceptable(candidate, head))
        for checks in ([], [check, check]):
            candidate = MODULE._join_tessl_review_check(review, {'headRefOid': head, 'tessl_check_runs': checks})
            self.assertFalse(MODULE._bot_review_is_acceptable(candidate, head))
        self.assertFalse(MODULE._bot_review_is_acceptable(review, head))

    def test_known_skip_is_neutral_but_added_findings_are_not(self):
        body = ('<!-- coderabbit-ai-generated:v1 -->\n\n'
                '<!-- This is an auto-generated reply by CodeRabbit -->\n'
                '<!-- CodeRabbit review command invocation: v2:' + 'a' * 64 + ' -->\n'
                '<details>\n<summary>Action not completed</summary>\n<dl>\n<dd>\n\n'
                'Review skipped.\n\n</dd>\n</dl>\n</details>\n')
        self.assertTrue(MODULE._bot_response_is_only_unavailability(body, login='coderabbitai'))
        self.assertFalse(MODULE._bot_response_is_only_unavailability(body + 'P1: unsafe input', login='coderabbitai'))
        self.assertFalse(MODULE._bot_response_is_only_unavailability(body, login='other'))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
