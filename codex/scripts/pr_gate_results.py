"""PR readiness results."""

from __future__ import annotations

import argparse
from datetime import UTC
from pathlib import Path
from typing import Any

# The entry point supplies the authenticated sibling bindings under isolated Python.
api: Any = globals()["api"]


def review_inspection_authority() -> dict[str, Any]:
    return {
        "allowed_mutations": ["review_request_comment"],
        "prohibited_mutations": ["source_update", "pr_body_update", "review_submission",
                                 "review_thread_reply", "review_thread_resolve", "approval", "merge"],
        "acceptance_claims_proven": False,
    }


def review_inspection_lane(root: Path, pr: dict[str, Any], head_sha: str) -> dict[str, Any]:
    """Request independent inspection without pretending it already cleared."""
    fresh, error = api.gh_pr(root, number=int(pr["number"]), for_export=True)
    if error or not fresh or fresh.get("state") != "OPEN" or fresh.get("headRefOid") != head_sha or fresh.get("url") != pr.get("url"):
        return api.lane("blocked", error or "inspection requires an open PR with matching identity and head")
    return api.lane("pass", "inspection-only request admitted; review readiness is not proven",
                head_sha=head_sha, **api.review_inspection_authority())


def review_reconciliation_lane(root: Path, pr: dict[str, Any], head_sha: str) -> dict[str, Any]:
    """Admit thread-only reconciliation without asserting final review readiness."""
    threads, error = api.review_threads(root, int(pr['number']), head_sha)
    if error:
        return api.lane('blocked', error, head_sha=head_sha)
    if threads.get('truncated'):
        return api.lane('blocked', 'review-thread query exceeded its first page', head_sha=head_sha)
    unresolved = int(threads.get('unresolved_threads', 0))
    if unresolved <= 0:
        return api.lane('blocked', 'review reconciliation requires at least one unresolved thread', head_sha=head_sha, unresolved_threads=0)
    return api.lane('pass', f'{unresolved} unresolved review thread(s) admitted for evidence-backed reconciliation only', head_sha=head_sha, unresolved_threads=unresolved, unresolved_thread_ids=threads.get('unresolved_thread_ids', []), allowed_mutations=['review_thread_reply', 'review_thread_resolve'], prohibited_mutations=['source_update', 'pr_body_update', 'review_submission', 'approval', 'merge'], acceptance_claims_proven=False)


def default_receipt(root: Path, git_dir: str) -> Path:
    path = Path(git_dir)
    if not path.is_absolute():
        path = (root / path).resolve()
    return api._scope.policy_repository_receipt(root, path / "pr-readiness.v1.json")


def worker_update_matches(pr: dict[str, Any], number: int, branch: str) -> bool:
    return (pr.get("state") == "OPEN" and pr.get("number") == number
            and pr.get("headRefName") == branch and pr.get("isCrossRepository") is False)


def _reconciliation_pull_request(root: Path, number: int) -> tuple[dict[str, Any] | None, str | None]:
    if type(number) is not int or number <= 0:
        return None, "review reconciliation requires a positive pull request number"
    pr, error = api.gh_pr(root, number=number)
    if error or pr is None:
        return pr, error
    if pr.get("number") != number or pr.get("state") != "OPEN" or pr.get("isCrossRepository") is not False:
        return None, "review reconciliation requires the exact open pull request"
    return pr, None


def readiness_pull_request(root: Path, args: api.argparse.Namespace) -> tuple[dict[str, Any] | None, str | None]:
    if args.phase == "review_reconciliation" and (number := getattr(args, "expected_pr", None)) is not None:
        return _reconciliation_pull_request(root, number)
    if args.phase != "update" or not api._scope.readiness_repository():
        return api.gh_pr(root)
    pr, error = api.gh_pr(root, number=args.expected_pr)
    if error or pr is None:
        return pr, error
    if not api.worker_update_matches(pr, args.expected_pr, args.expected_head):
        return None, "worker update readiness requires the exact open pull request"
    return pr, None


def build_result(args: argparse.Namespace) -> dict[str, Any]:
    return BuildResultContext(args).evaluate()


class BuildResultContext:
    def __init__(self, args):
        self.args = args
        self.report_only = (
            args.phase == 'review_inspection'
            and not getattr(args, 'write_receipt', True)
            and not getattr(args, 'check_receipt', True)
        )

    def evaluate(self):
        self.initialize_result()
        self.check_remote()
        self.check_workspace()
        self.check_pull()
        return self.check_reviews()

    def record_missing_scope(self):
        self.result["lanes"]["scope"] = api.lane(
            "blocked", "an explicit --scope-file is required", changed_paths=[]
        )
        self.result["blockers"].append(
            api.blocker("scope_required", "declare the intended PR paths in a repository-relative scope file")
        )

    def compare_scope(self):
        self.scope, self.digest_or_error = api.parse_scope(self.args.scope_file.expanduser().resolve(), self.root)
        if api.is_scope_digest(self.digest_or_error):
            self.read_changed_paths()
        else:
            self.result["lanes"]["scope"] = api.lane("blocked", self.digest_or_error)
            self.result["blockers"].append(api.blocker("scope_invalid", self.digest_or_error))

    def read_changed_paths(self):
        changed = api.changed_paths(self.root, self.base_sha, self.head_sha)
        undeclared = sorted(set(changed) - set(self.scope))
        worker = api._scope.readiness_repository()
        exact_update = self.args.phase == 'update' and (worker or api._scope.hosted_readiness_repository(self.root))
        exact_stack = self.args.phase == 'create' and worker and (self.base_branch != 'main')
        if undeclared:
            self.result['lanes']['scope'] = api.lane('fail', 'changed paths are outside the declared PR scope', changed_paths=changed, declared_paths=self.scope, undeclared=undeclared, scope_digest=self.digest_or_error)
            self.result['blockers'].append(api.blocker('scope_mismatch', ', '.join(undeclared)))
        elif (exact_update or exact_stack) and set(self.scope) != set(changed):
            self.result['lanes']['scope'] = api.lane('fail', 'declared scope contains paths outside the PR diff', changed_paths=changed, declared_paths=self.scope, scope_digest=self.digest_or_error)
            self.result['blockers'].append(api.blocker('scope_mismatch', 'declare exactly the changed PR paths'))
        else:
            self.result['lanes']['scope'] = api.lane('pass', 'all committed PR paths are declared in the scope file', changed_paths=changed, declared_paths=self.scope, scope_digest=self.digest_or_error)

    def report_pr_error(self):
        self.result["lanes"]["pull_request"] = api.lane("blocked", self.pr_error)
        self.result["blockers"].append(api.blocker("hosted_pr_unavailable", self.pr_error))

    def select_create_phase(self):
        if self.args.phase == "create" and self.pr is not None:
            self.record_create()
        else:
            self.select_update_phase()

    def record_create(self):
        self.result["lanes"]["pull_request"] = api.lane(
            "fail",
            "a pull request already exists for the current branch",
            number=self.pr.get("number"),
            url=self.pr.get("url"),
        )
        self.result["blockers"].append(
            api.blocker("pr_already_exists", str(self.pr.get("url") or self.pr.get("number")))
        )

    def select_update_phase(self):
        if self.args.phase == "create":
            self.record_update()
        else:
            self.require_pull()

    def record_update(self):
        self.result["lanes"]["pull_request"] = api.lane(
            "pass", "no existing pull request found for the current branch"
        )

    def require_pull(self):
        if self.pr is None:
            self.record_missing_pull()
        else:
            self.check_base()

    def record_missing_pull(self):
        self.result["lanes"]["pull_request"] = api.lane("fail", "update phase requires an existing pull request")
        self.result["blockers"].append(
            api.blocker("pr_missing", "create the PR only after the create phase passes")
        )

    def check_base(self):
        if self.pr.get('baseRefName') != self.base_branch:
            self.result['lanes']['pull_request'] = api.lane('fail', 'hosted PR base branch does not match the receipt base', number=self.pr.get('number'), pr_base_branch=self.pr.get('baseRefName'), base_branch=self.base_branch)
            self.result['blockers'].append(api.blocker('pr_base_mismatch', 'change the PR base to the receipt base branch'))
        elif self.pr.get('baseRefOid') != self.remote_base:
            self.result['lanes']['pull_request'] = api.lane('fail', 'hosted PR base commit does not match the current remote base', number=self.pr.get('number'), pr_base_sha=self.pr.get('baseRefOid'), remote_base_sha=self.remote_base)
            self.result['blockers'].append(api.blocker('pr_base_stale', 'refresh the PR after the remote base changes'))
        elif self.pr.get('headRefOid') != self.head_sha:
            self.result['lanes']['pull_request'] = api.lane('fail', 'hosted PR head is stale', pr_head_sha=self.pr.get('headRefOid'), head_sha=self.head_sha, number=self.pr.get('number'))
            self.result['blockers'].append(api.blocker('pr_head_stale', 'push the current HEAD and refresh hosted review/check state'))
        else:
            self.result['lanes']['pull_request'] = api.lane('pass', 'hosted PR head and base match the current checkout', number=self.pr.get('number'), url=self.pr.get('url'), head_sha=self.head_sha)

    def record_create_review(self):
        self.result["lanes"]["reviews"] = api.lane("not_applicable", "reviews are evaluated after a PR exists")

    def select_review_lane(self):
        if self.args.phase == "review_reconciliation":
            self.result["lanes"]["reviews"] = api.review_reconciliation_lane(self.root, self.pr, self.head_sha)
        elif self.args.phase == "review_inspection" and (not self.review_waiver_error):
            self.result["lanes"]["reviews"] = api.review_inspection_lane(self.root, self.pr, self.head_sha)
        elif self.review_waiver_error:
            self.result["lanes"]["reviews"] = api.lane("blocked", self.review_waiver_error, head_sha=self.head_sha)
        else:
            self.result["lanes"]["reviews"] = api.reviews_lane(
                self.root, self.pr, self.head_sha, self.review_waiver
            )

    def initialize_result(self):
        self.root = api.resolve_root(self.args.repo_root)
        branch, self.head_sha, inferred_base, self.git_dir, _common_dir = api.current_worktree(self.root)
        self.base_branch = self.args.base or inferred_base
        self.base_sha = api.git(self.root, 'rev-parse', f'refs/remotes/{self.args.remote}/{self.base_branch}', check=False) or api.git(self.root, 'rev-parse', self.base_branch, check=False)
        if not api.SHA_RE.fullmatch(self.base_sha):
            raise api.CommandFailure(['git', 'rev-parse', self.base_branch], f'base branch could not be resolved: {self.base_branch}')
        self.result: dict[str, Any] = {'schema_version': api.SCHEMA_VERSION, 'status': 'blocked', 'phase': self.args.phase, 'checked_at': api.datetime.now(UTC).replace(microsecond=0).isoformat().replace('+00:00', 'Z'), 'repo': {'root': str(self.root), 'branch': branch, 'head_sha': self.head_sha, 'base_branch': self.base_branch, 'base_sha': self.base_sha, 'remote': self.args.remote}, 'lanes': {}, 'blockers': [], 'evidence_refs': [f'git:{self.root}', f'head:{self.head_sha}']}
        if self.args.phase == 'review_reconciliation':
            self.result['authority'] = {'allowed_mutations': ['review_thread_reply', 'review_thread_resolve'], 'prohibited_mutations': ['source_update', 'pr_body_update', 'review_submission', 'approval', 'merge'], 'acceptance_claims_proven': False}
        elif self.args.phase == 'review_inspection':
            self.result['authority'] = api.review_inspection_authority()
        self.remote_base = api.remote_sha(self.root, self.args.remote, self.base_branch)
        self.remote_head = api.remote_sha(self.root, self.args.remote, branch) if branch != '(detached)' else None

    def check_remote(self):
        self.result['repo']['remote_base_sha'] = self.remote_base
        self.result['repo']['remote_head_sha'] = self.remote_head
        if self.remote_base is None:
            self.result['lanes']['remote_ancestry'] = api.lane('blocked', f'remote base {self.args.remote}/{self.base_branch} could not be read')
            self.result['blockers'].append(api.blocker('remote_base_unavailable', 'the hosted repository did not return the current remote base'))
        elif self.remote_head != self.head_sha:
            self.result['lanes']['remote_ancestry'] = api.lane('fail', 'remote branch does not point at the current local HEAD', remote_base_sha=self.remote_base, remote_head_sha=self.remote_head, head_sha=self.head_sha)
            self.result['blockers'].append(api.blocker('remote_head_drift', 'push the current commit before creating or updating the PR'))
        elif api.run_command(['git', 'merge-base', '--is-ancestor', self.remote_base, self.head_sha], self.root, check=False).returncode != 0:
            self.result['lanes']['remote_ancestry'] = api.lane('fail', 'current HEAD is not descended from the remote base', remote_base_sha=self.remote_base, head_sha=self.head_sha)
            self.result['blockers'].append(api.blocker('remote_base_drift', 'rebase or merge the current remote base in a separate clean lane'))
        else:
            self.result['lanes']['remote_ancestry'] = api.lane('pass', 'remote base and branch ancestry match current HEAD', remote_base_sha=self.remote_base, remote_head_sha=self.remote_head, head_sha=self.head_sha)

    def workspace_status(self):
        dirty = api.dirty_lane(self.root)
        if self.report_only and dirty['status'] == 'fail':
            return api.lane('not_applicable', 'Local edits excluded from published-head inspection',
                            observed=dirty)
        return dirty

    def check_workspace(self):
        dirty = self.workspace_status()
        self.result["lanes"]["dirty_worktree"] = dirty
        if dirty["status"] not in {"pass", "not_applicable"}:
            self.result["blockers"].append(api.blocker("dirty_worktree", dirty["evidence"]))
        boundary = api.worktree_lane(self.root)
        self.result["lanes"]["worktree_boundary"] = boundary
        if boundary["status"] != "pass":
            self.result["blockers"].append(api.blocker("worktree_boundary", boundary["evidence"]))
        if not self.args.scope_file:
            self.record_missing_scope()
        else:
            self.compare_scope()
        self.pr, self.pr_error = api.readiness_pull_request(self.root, self.args)

    def check_pull(self):
        if self.pr_error:
            self.report_pr_error()
        else:
            self.select_create_phase()
        self.result['lanes']['required_checks'] = api.lane('not_applicable', 'checks are evaluated after a PR exists') if self.args.phase == 'create' or self.pr is None else api.phase_checks_lane(self.pr, self.head_sha, self.args.phase, root=self.root)
        self.review_waiver = None
        self.review_waiver_error = None
        if self.args.review_waiver_file and self.args.phase != 'update':
            self.review_waiver_error = 'a review waiver applies only to the update phase'
        elif self.args.phase == 'update' and self.pr is not None and self.args.review_waiver_file:
            self.review_waiver, self.review_waiver_error = api.load_review_waiver(self.args.review_waiver_file.expanduser().absolute(), int(self.pr['number']), self.head_sha, self.root)

    def check_reviews(self):
        if self.args.phase == 'create' or self.pr is None:
            self.record_create_review()
        else:
            self.select_review_lane()
        for name, value in self.result['lanes'].items():
            if value['status'] in {'fail', 'blocked'} and (not any((item['reason'] == value['evidence'] for item in self.result['blockers']))):
                self.result['blockers'].append(api.blocker(name, value['evidence']))
        statuses = [value['status'] for value in self.result['lanes'].values()]
        self.result['status'] = 'fail' if 'fail' in statuses else 'blocked' if 'blocked' in statuses else 'pass'
        if self.report_only:
            return self.inspection_report()
        digest = self.result['lanes'].get('scope', {}).get('details', {}).get('scope_digest', '')
        self.result['receipt'] = {'path': str(api.default_receipt(self.root, self.git_dir)), 'scope_digest': digest}
        return self.result

    def inspection_report(self):
        self.result['schema_version'] = 'pr-inspection/v1'
        authority = self.result['authority']
        authority['prohibited_mutations'].extend(authority['allowed_mutations'])
        authority['allowed_mutations'] = []
        reviews = self.result['lanes']['reviews']
        if reviews['status'] == 'pass':
            reviews['evidence'] = 'Published PR identity verified for read-only inspection'
            reviews['details'].update(authority)
        return self.result
