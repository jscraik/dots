"""PR readiness command."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

# The entry point supplies the authenticated sibling bindings under isolated Python.
api: Any = globals()["api"]

_NEXT = object()


def apply_draft_create(root, args, receipt, identity, granted_repository):
    return ApplyDraftCreateContext(root, args, receipt, identity, granted_repository).evaluate()


class ApplyDraftCreateContext:
    def __init__(self, root, args, receipt, identity, granted_repository):
        self.root = root
        self.args = args
        self.receipt = receipt
        self.identity = identity
        self.granted_repository = granted_repository

    def evaluate(self):
        self.check_repository()
        return self.check_identity()

    def create_pull(self):
        if (decision := self.send_request()) is not _NEXT:
            return decision
        if (decision := self.verify_created_pull()) is not _NEXT:
            return decision
        return _NEXT

    def send_request(self):
        response = api.run_command(self.command, self.root, check=False)
        if response.returncode:
            return self.uncertain
        created = json.loads(response.stdout)
        number = created["number"]
        if type(number) is not int or number < 1:
            return self.uncertain
        self.applied = api._lifecycle_target(created, self.granted_repository, number)
        if not api._draft_refs_match(created, self.applied, self.granted_repository, self.args):
            return self.uncertain
        self.uncertain |= {"observed_pr": number}
        self.actual, self.raw = api._lifecycle_request(self.root, self.granted_repository, number)
        return _NEXT

    # Only the identified draft can be closed if its branch moved during creation.
    def verify_created_pull(self):
        if not api._draft_refs_match(self.raw, self.actual, self.granted_repository, self.args):
            return self.uncertain
        if self.actual['head'] != self.args.draft_head_sha and self.actual['node_id'] == self.applied['node_id'] and all((pr['state'] == 'open' and pr['draft'] and (pr['merged_at'] is None) for pr in (self.applied, self.actual))):
            if api._close_unexpected_draft(self.root, self.granted_repository, self.actual, self.identity):
                return self.uncertain | {'mutation_outcome': 'rolled_back', 'error': 'Draft was created on an unexpected head and closed. Verify the branch and prepare a fresh receipt before retrying.'}
            return self.uncertain
        if self.actual != self.applied or self.actual['state'] != 'open' or self.actual['draft'] is not True or (self.actual['head'] != self.args.draft_head_sha) or (self.actual['base_sha'] != self.repo['remote_base_sha']) or (self.raw['title'] != self.title) or (self.raw['body'] != self.body):
            return self.uncertain
        return _NEXT

    def check_repository(self):
        self.repo = self.receipt['repo']
        if not self.granted_repository or not api._github_repository_matches(self.args.expected_repo, self.granted_repository) or self.args.expected_base != self.repo['base_branch'] or (self.args.expected_head != self.repo['branch']) or (self.args.draft_head_sha != self.repo['head_sha']):
            raise ValueError('Draft create requires the exact approved repository, refs and head SHA')
        self.body = api._scope.policy_repository_read(self.root, self.args.draft_body_file).decode('utf-8')
        self.title = self.args.draft_title
        if not self.body.strip() or not self.title.strip() or '\n' in self.title or ('\r' in self.title):
            raise ValueError('Draft create requires a nonempty title and body')
        api._scope.require_policy_repository_identity(self.root, self.identity)
        if not api._lifecycle_origin_matches(self.root, self.granted_repository) or api.hosted_remote_sha(self.root, self.granted_repository, self.args.expected_base) != self.repo['remote_base_sha'] or api.hosted_remote_sha(self.root, self.granted_repository, self.args.expected_head) != self.args.draft_head_sha:
            raise ValueError('Draft target changed before creation')
        branch, head_sha, _, _, _ = api.current_worktree(self.root)
        if branch != self.args.expected_head or head_sha != self.args.draft_head_sha or api.dirty_lane(self.root)['status'] != 'pass':
            raise ValueError('Draft checkout changed before creation')

    def check_identity(self):
        api._scope.require_policy_repository_identity(self.root, self.identity)
        if not api._github_repository_matches(api._scope.create_readiness_repository(self.root), self.granted_repository):
            raise ValueError('Sealed draft repository grant changed before creation')
        self.command = ['gh', 'api', '--hostname', 'github.com', '--method', 'POST', f'repos/{self.granted_repository}/pulls', '-f', 'title=' + self.title, '-f', 'body=' + self.body, '-f', 'base=' + self.args.expected_base, '-f', 'head=' + self.args.expected_head, '-F', 'draft=true']
        self.uncertain = {'status': 'blocked', 'phase': 'create', 'mutation_outcome': 'unverified', 'error': 'Draft creation outcome is unverified. Inspect GitHub before retrying.'}
        try:
            if (decision := self.create_pull()) is not _NEXT:
                return decision
        except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError):
            return self.uncertain
        return {'status': 'pass', 'phase': 'create', 'mutation_outcome': 'verified', 'target': self.actual}


def parse_args() -> argparse.Namespace:
    return ParseArgsContext().evaluate()


class ParseArgsContext:
    def __init__(self):
        pass

    def evaluate(self):
        self.add_target_options()
        self.add_receipt_options()
        return self.parse_options()

    def add_target_options(self):
        self.parser = api.argparse.ArgumentParser(description=api.__doc__)
        modes = self.parser.add_mutually_exclusive_group(required=True)
        modes.add_argument('--phase', choices=api.PHASES)
        modes.add_argument('--lifecycle', choices=('close', 'ready', 'reopen'))
        self.parser.add_argument('--lifecycle-head')
        self.parser.add_argument('--replacement-pr', type=int)
        self.parser.add_argument('--apply-lifecycle', action='store_true')
        self.parser.add_argument('--repo-root', type=Path)
        self.parser.add_argument('--base')
        self.parser.add_argument('--remote', choices=(api.TRUSTED_REMOTE,), default=api.TRUSTED_REMOTE)
        self.parser.add_argument('--scope-file', type=Path)
        self.parser.add_argument('--review-waiver-file', type=Path)
        self.parser.add_argument('--export-review-clearance', action='store_true', help='Print an incomplete disposition template without writing a receipt')

    def add_receipt_options(self):
        self.parser.add_argument("--write-receipt", action="store_true")
        self.parser.add_argument("--receipt", type=Path)
        self.parser.add_argument("--check-receipt", action="store_true")
        self.parser.add_argument("--max-receipt-age", type=int, default=900)
        self.parser.add_argument("--expected-repo")
        self.parser.add_argument("--expected-pr", type=int)
        self.parser.add_argument("--expected-thread-id")
        self.parser.add_argument("--expected-base")
        self.parser.add_argument("--expected-head")
        self.parser.add_argument("--apply-draft-create", action="store_true")
        self.parser.add_argument("--draft-head-sha")
        self.parser.add_argument("--draft-title")
        self.parser.add_argument("--draft-body-file", type=Path)

    def parse_options(self):
        self.parser.add_argument("--json", action="store_true")
        return self.parser.parse_args()


def main() -> int:
    args = api.parse_args()
    with api._scope.readiness_resources(args.lifecycle or args.phase):
        return api.run_readiness(args)


def require_hosted_repository(root, args, repository):
    if (not api._lifecycle_origin_matches(root, repository) or args.remote != api.TRUSTED_REMOTE
            or api.os.environ.get('GH_REPO') or api.os.environ.get('GH_HOST')
            or (args.expected_repo is not None and args.expected_repo != repository)):
        raise ValueError('GitHub repository differs from the sealed hosted readiness grant')


def run_readiness(args: argparse.Namespace) -> int:
    return RunReadinessContext(args).evaluate()


class RunReadinessContext:
    def __init__(self, args):
        self.args = args

    def evaluate(self):
        if (decision := self.admit_repository()) is not _NEXT:
            return decision
        return self.execute_request()

    def prepare_target(self):
        self.require_mode()
        self.check_draft()

    def require_mode(self):
        api._scope.require_readiness_mode(self.args)
        self.repository = api.resolve_root(self.repository)
        api._scope.require_policy_repository_path(self.repository, self.repository)
        self.repository_identity = api._scope.policy_repository_identity(self.repository)
        self.granted_repository = api._scope.create_readiness_repository(self.repository)
        if self.granted_repository and (not api._lifecycle_origin_matches(self.repository, self.granted_repository)):
            raise ValueError('GitHub origin differs from the sealed create grant')
        hosted_repository = api._scope.hosted_readiness_repository(self.repository)
        if hosted_repository:
            api.require_hosted_repository(self.repository, self.args, hosted_repository)
        self.apply_draft = getattr(self.args, 'apply_draft_create', False)
        self.draft_fields = tuple((getattr(self.args, name, None) for name in ('draft_head_sha', 'draft_title', 'draft_body_file')))

    def check_draft(self):
        if self.apply_draft and (self.args.phase != 'create' or not self.args.check_receipt or self.args.write_receipt or (not self.granted_repository) or (not all(self.draft_fields))):
            raise ValueError('Draft creation requires a sealed create grant and receipt check')
        if not self.apply_draft and any((value is not None for value in self.draft_fields)):
            raise ValueError('Draft arguments require explicit draft creation mode')
        for candidate in (self.args.scope_file, self.args.review_waiver_file, self.args.receipt, self.draft_fields[2]):
            if candidate is not None:
                api._scope.require_policy_repository_path(self.repository, candidate)

    def run_phase(self):
        if (decision := self.select_root()) is not _NEXT:
            return decision
        if (decision := self.run_operation()) is not _NEXT:
            return decision
        if (decision := self.persist_receipt()) is not _NEXT:
            return decision
        return _NEXT

    def export_clearance(self):
        self.check_export_target()
        self.read_inventory()
        if (decision := self.check_inventory()) is not _NEXT:
            return decision
        return _NEXT

    def check_export_target(self):
        if self.args.phase != 'update' or self.args.write_receipt or self.args.check_receipt or self.args.review_waiver_file:
            raise api.CommandFailure(['--export-review-clearance'], 'template export is update-only and cannot consume evidence or write a receipt')
        self._branch, self.head, self._base, _git_dir, self._common = api.current_worktree(self.root)
        self.pr, self.error = api.gh_pr(self.root, for_export=True)
        if self.error or not isinstance(self.pr, dict) or (not api.SHA_RE.fullmatch(self.head)) or (self.pr.get('headRefOid') != self.head) or (self.pr.get('state') != 'OPEN'):
            raise api.CommandFailure(['gh', 'pr', 'view'], self.error or 'template requires an open PR with matching local and hosted head')
        if type(self.pr.get('number')) is not int or self.pr['number'] < 1:
            raise api.CommandFailure(['gh', 'pr', 'view'], 'invalid PR number')
        self.slug, self.error = api.repository_slug(self.root)
        if self.error or not self.slug:
            raise api.CommandFailure(['gh', 'repo', 'view'], self.error or 'repository unavailable')
        self.hostname, self.error = api.review_repository_host(self.pr, self.slug)

    def read_inventory(self):
        if self.error or not self.hostname:
            raise api.CommandFailure(['gh', 'pr', 'view'], self.error or 'repository host unavailable')
        self.sources, self.error = api.collect_clearance_sources(self.root, self.pr['number'], self.slug, self.hostname)
        if self.error or not self.sources:
            raise api.CommandFailure(['gh', 'api'], self.error or 'review source inventory is required')
        self.final_sources, self.error = api.collect_clearance_sources(self.root, self.pr['number'], self.slug, self.hostname)
        if self.error or self.final_sources != self.sources:
            raise api.CommandFailure(['gh', 'api'], self.error or 'review source inventories changed during collection; retry export')
        self.final_pr, self.error = api.gh_pr(self.root, for_export=True)
        if self.error or not isinstance(self.final_pr, dict) or any((type(self.final_pr.get(key)) is not type(self.pr[key]) or self.final_pr[key] != self.pr[key] for key in ('number', 'headRefOid', 'state', 'url'))):
            raise api.CommandFailure(['gh', 'pr', 'view'], self.error or 'PR identity or head changed during source collection')

    def check_inventory(self):
        try:
            final_reviews = api.clearance_sources(self.final_pr['reviews'], [], [])
        except ValueError as exc:
            raise api.CommandFailure(['gh', 'api'], str(exc)) from exc
        if final_reviews != [source for source in self.final_sources if source['kind'] == 'review']:
            raise api.CommandFailure(['gh', 'api'], 'formal review inventory changed during final PR recheck; retry export')
        final_slug, self.error = api.repository_slug(self.root)
        if self.error or final_slug != self.slug:
            raise api.CommandFailure(['gh', 'repo', 'view'], self.error or 'repository identity changed during source collection')
        if api.git(self.root, 'rev-parse', 'HEAD') != self.head:
            raise api.CommandFailure(['git', 'rev-parse', 'HEAD'], 'local head changed during source collection')
        print(json.dumps(api.add_service_identity({'schema_version': 'pr-review-clearance/v1', 'repository': self.slug, 'repository_host': self.hostname, 'pr_number': self.pr['number'], 'head_sha': self.head, 'sources': [{'url': source['url'], 'sha256': source['sha256'], 'disposition': 'pending', 'reason': '', 'evidence_urls': []} for source in self.sources]}), indent=2, sort_keys=True))
        return 0

    def consume_receipt(self):
        if (decision := self.locate_receipt()) is not _NEXT:
            return decision
        return 0

    def locate_receipt(self):
        self._branch, _head, self._base, git_dir, self._common = api.current_worktree(self.root)
        self.path = self.args.receipt or api.default_receipt(self.root, git_dir)
        payload, self.error = api.validate_receipt(self.path, self.args)
        api._scope.require_policy_repository_identity(self.repository, self.repository_identity)
        if self.error:
            self.result = api.add_service_identity({'schema_version': api.SCHEMA_VERSION, 'status': 'blocked', 'phase': self.args.phase, 'error': self.error, 'receipt': str(self.path)})
            print(json.dumps(self.result, indent=2, sort_keys=True))
            return 2
        if self.apply_draft:
            self.result = api.apply_draft_create(self.root, self.args, payload, self.repository_identity, self.granted_repository)
            print(json.dumps(self.result, indent=2, sort_keys=True))
            return 0 if self.result['status'] == 'pass' else 2
        print(json.dumps(payload, indent=2, sort_keys=True))
        return _NEXT

    def select_root(self):
        self.root = self.repository
        if getattr(self.args, 'lifecycle', None):
            try:
                self.result = api._lifecycle_execute(self.root, self.args, self.repository_identity)
            except api.LifecycleOutcomeUnverified as exc:
                print(json.dumps({'schema_version': 'pr-lifecycle/v1', 'status': 'blocked', 'acceptance_claims_proven': False, 'mutation_outcome': 'unverified', 'operation': exc.operation, 'observed_target': exc.observed, 'error': str(exc)}))
                return 2
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                print(json.dumps({'schema_version': 'pr-lifecycle/v1', 'status': 'blocked', 'acceptance_claims_proven': False, 'error': 'Lifecycle evidence is invalid, stale or changed; a transition may have occurred if apply was requested'}))
                return 2
            print(json.dumps(self.result, sort_keys=True))
            return 0 if self.result['status'] == 'pass' else 2
        return _NEXT

    def run_operation(self):
        if getattr(self.args, 'apply_lifecycle', False) or getattr(self.args, 'lifecycle_head', None) or getattr(self.args, 'replacement_pr', None) is not None:
            raise ValueError('Lifecycle arguments require their explicit mode')
        if self.args.export_review_clearance:
            if (decision := self.export_clearance()) is not _NEXT:
                return decision
        if self.args.check_receipt:
            if (decision := self.consume_receipt()) is not _NEXT:
                return decision
        self.result = api.build_result(self.args)
        api._scope.require_policy_repository_identity(self.repository, self.repository_identity)
        return _NEXT

    def persist_receipt(self):
        if self.args.write_receipt:
            schema_error = api.validate_receipt_schema(self.result)
            if schema_error:
                raise api.CommandFailure(['--write-receipt'], 'Readiness result cannot be persisted as a receipt: ' + schema_error)
            self.path = self.args.receipt or Path(self.result['receipt']['path'])
            api._scope.require_policy_repository_path(self.repository, self.path, output=True)
            api._scope.require_policy_repository_identity(self.repository, self.repository_identity)
            api._scope.write_policy_repository_receipt(self.repository, self.path, (json.dumps(self.result, indent=2, sort_keys=True) + '\n').encode('utf-8'), self.repository_identity)
            self.result['receipt']['path'] = str(self.path)
        self.result = api.add_service_identity(self.result)
        print(json.dumps(self.result, indent=2, sort_keys=True))
        return 0 if self.result['status'] == 'pass' else 1 if self.result['status'] == 'fail' else 2

    def admit_repository(self):
        self.repository = self.args.repo_root or Path.cwd()
        try:
            self.prepare_target()
        except (OSError, ValueError, api.CommandFailure):
            print(json.dumps({'schema_version': api.SCHEMA_VERSION, 'status': 'blocked', 'phase': self.args.phase, 'error': 'Readiness resource admission failed'}))
            return 2
        return _NEXT

    def execute_request(self):
        try:
            if (decision := self.run_phase()) is not _NEXT:
                return decision
        except api.CommandFailure as exc:
            self.result = api.add_service_identity({'schema_version': api.SCHEMA_VERSION, 'status': 'blocked', 'phase': self.args.phase, 'error': exc.reason, 'command': ' '.join(exc.command)})
            print(json.dumps(self.result, indent=2, sort_keys=True))
            return 2
        except (OSError, ValueError):
            print(json.dumps({'schema_version': api.SCHEMA_VERSION, 'status': 'blocked', 'phase': self.args.phase, 'error': 'Readiness resource changed or is unavailable'}))
            return 2
