"""PR readiness lifecycle."""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import UTC
from pathlib import Path
from typing import Any

# The entry point supplies the authenticated sibling bindings under isolated Python.
api: Any = globals()["api"]

_NEXT = object()


def _lifecycle_request(root: Path, repo: str, number: int) -> tuple[dict[str, Any], dict[str, Any]]:
    """Read one explicitly addressed GitHub PR, never infer a branch's PR."""
    response = api.run_command(['gh', 'api', '--hostname', 'github.com',
                            f'repos/{repo}/pulls/{number}'], root, check=False)
    if response.returncode:
        raise ValueError('Lifecycle target inventory unavailable')
    value = json.loads(response.stdout)
    return api._lifecycle_target(value, repo, number), value


def _github_repository_matches(value: Any, expected: str) -> bool:
    return isinstance(value, str) and value.isascii() and value.casefold() == expected.casefold()


def _github_pr_url_matches(value: Any, repo: str, number: int) -> bool:
    prefix, suffix = 'https://github.com/', f'/pull/{number}'
    return (isinstance(value, str) and value.startswith(prefix) and value.endswith(suffix)
            and api._github_repository_matches(value[len(prefix):-len(suffix)], repo))


def _lifecycle_target(value: Any, repo: str, number: int) -> dict[str, Any]:
    expected_url = f'https://github.com/{repo}/pull/{number}'
    if not isinstance(value, dict) or type(value.get('number')) is not int or value['number'] != number or (not api._github_pr_url_matches(value.get('html_url'), repo, number)) or (value.get('state') not in {'open', 'closed'}) or (type(value.get('draft')) is not bool) or (not isinstance(value.get('node_id'), str)) or (not value['node_id']) or (len(value['node_id']) > 256):
        raise ValueError('Lifecycle target identity is malformed')
    head, base = (value.get('head'), value.get('base'))
    if not isinstance(head, dict) or not isinstance(base, dict) or (not isinstance(head.get('sha'), str)) or (not api.SHA_RE.fullmatch(head['sha'])) or (not isinstance(base.get('sha'), str)) or (not api.SHA_RE.fullmatch(base['sha'])) or (not isinstance(base.get('ref'), str)) or (not base['ref']) or (not isinstance(base.get('repo'), dict)) or (not api._github_repository_matches(base['repo'].get('full_name'), repo)):
        raise ValueError('Lifecycle head, base or repository is malformed')
    return {'number': number, 'url': expected_url, 'node_id': value['node_id'], 'head': head['sha'], 'base': base['ref'], 'base_sha': base['sha'], 'state': value['state'], 'draft': value['draft'], 'merged_at': value.get('merged_at')}


def _lifecycle_local_context(root: Path, args: api.argparse.Namespace) -> dict[str, Any]:
    branch, head, _base, _git_dir, _common = api.current_worktree(root)
    if api.dirty_lane(root)['status'] != 'pass' or api.worktree_lane(root)['status'] != 'pass':
        raise ValueError('Lifecycle production requires a clean registered checkout')
    if args.scope_file is None:
        raise ValueError('Lifecycle operations require an explicit repository-relative scope')
    scope, digest = api.parse_scope(args.scope_file, root)
    if not api.is_scope_digest(digest):
        raise ValueError('Lifecycle scope is unavailable or malformed')
    return {'root': str(root), 'branch': branch, 'head': head,
            'scope_digest': digest, 'declared_paths': scope}


def _lifecycle_origin_matches(root: Path, repo: str) -> bool:
    return api._github_repository_matches(api.origin_repository_slug(root), repo)


def _lifecycle_snapshot(root: Path, args: argparse.Namespace) -> dict[str, Any]:
    return LifecycleSnapshotContext(root, args).evaluate()


class LifecycleSnapshotContext:
    def __init__(self, root, args):
        self.root = root
        self.args = args

    def evaluate(self):
        self.read_target()
        return self.check_local()

    def verify_replacement(self):
        self.check_replacement_target()
        self.verify_ancestry()

    def check_replacement_target(self):
        if type(self.args.replacement_pr) is not int or self.args.replacement_pr <= 0 or self.args.replacement_pr == self.args.expected_pr:
            raise ValueError('Supersession close requires a distinct verified replacement PR')
        self.replaced_by, self.replacement_raw = api._lifecycle_request(self.root, self.repo, self.args.replacement_pr)
        self.merge = self.replacement_raw.get('merge_commit_sha')
        merged_at = self.replaced_by['merged_at']
        if self.replaced_by['state'] != 'closed' or not isinstance(merged_at, str) or (not isinstance(self.merge, str)) or (not api.SHA_RE.fullmatch(self.merge)) or (self.replaced_by['base'] != self.target['base']) or (not isinstance(self.replacement_raw.get('body'), str)) or (f"| {self.target['url']} | {self.target['head']} |" not in [line.strip() for line in self.replacement_raw['body'].splitlines()]):
            raise ValueError('Replacement must be merged and retain this exact original PR and head')
        merged_time = api.datetime.fromisoformat(merged_at.replace('Z', '+00:00'))
        if merged_time.tzinfo is None or merged_time > api.datetime.now(UTC):
            raise ValueError('Replacement merge evidence has an invalid time')
        self.current_base = api.hosted_remote_sha(self.root, self.repo, self.target['base'])
        if not self.current_base:
            raise ValueError('Replacement ancestry is unavailable')

    def verify_ancestry(self):
        ancestry = api.run_command(['gh', 'api', '--hostname', 'github.com', f'repos/{self.repo}/compare/{self.merge}...{self.current_base}'], self.root, check=False)
        if ancestry.returncode:
            raise ValueError('Replacement merge is not verified in the selected remote base')
        comparison = json.loads(ancestry.stdout)
        if not isinstance(comparison, dict) or comparison.get('base_commit', {}).get('sha') != self.merge or comparison.get('merge_base_commit', {}).get('sha') != self.merge or (comparison.get('status') not in {'ahead', 'identical'}) or (type(comparison.get('behind_by')) is not int) or (comparison['behind_by'] != 0):
            raise ValueError('Replacement merge lacks authenticated remote ancestry')
        self.replacement = {**self.replaced_by, 'merge_commit': self.merge, 'body_sha256': hashlib.sha256(self.replacement_raw['body'].encode()).hexdigest(), 'verified_base': self.current_base}

    def read_target(self):
        if type(self.args.expected_pr) is not int or self.args.expected_pr <= 0 or (not isinstance(self.args.lifecycle_head, str)) or (not api.SHA_RE.fullmatch(self.args.lifecycle_head)) or api.os.environ.get('GH_REPO') or api.os.environ.get('GH_HOST') or (not isinstance(self.args.expected_repo, str)) or (not api._lifecycle_origin_matches(self.root, self.args.expected_repo)):
            raise ValueError('Lifecycle operations need an explicit unchanged repository, PR and head')
        self.repo, error = api.repository_slug(self.root, required_host='github.com')
        if error or not self.repo or self.repo != self.args.expected_repo:
            raise ValueError('Lifecycle operations need an explicit unchanged repository, PR and head')
        self.target, self.raw = api._lifecycle_request(self.root, self.repo, self.args.expected_pr)
        if self.target['head'] != self.args.lifecycle_head or (self.args.base and self.args.base != self.target['base']):
            raise ValueError('Lifecycle target head or base changed')
        self.replacement = None
        if self.args.lifecycle == 'close':
            self.verify_replacement()
        elif self.args.replacement_pr is not None:
            raise ValueError('Replacement evidence applies only to supersession close')

    def check_local(self):
        local = api._lifecycle_local_context(self.root, self.args)
        if (granted_repository := api._scope.hosted_readiness_repository(self.root)):
            if self.args.lifecycle == 'close':
                self.require_duplicate(granted_repository)
            api.require_hosted_lifecycle_scope(self.root, self.raw, self.target, local, granted_repository)
        return {'repository': self.repo, 'host': 'github.com', 'target': self.target, 'replacement': self.replacement, 'local': local, 'observed': {'ci': 'not accepted by lifecycle evidence', 'reviews': 'not accepted by lifecycle evidence', 'mergeable': self.raw.get('mergeable')}}


    def require_duplicate(self, repository):
        if repository != 'brAInwav-io/RockitHub' or self.target['base'] != 'main':
            raise ValueError('Managed duplicate closure requires RockitHub main')
        if self.replacement['head'] != self.target['head']:
            raise ValueError('Managed duplicate closure requires identical PR heads')


def require_hosted_lifecycle_scope(root, raw, target, local, repository):
    head = raw['head']
    origin = head.get('repo')
    if not isinstance(origin, dict) or not api._github_repository_matches(origin.get('full_name'), repository):
        raise ValueError('Scoped lifecycle readiness requires the exact GitHub source repository')
    if target['head'] != local['head'] or head.get('ref') != local['branch']:
        raise ValueError('Scoped lifecycle readiness requires the exact local head and branch')
    if set(api.changed_paths(root, target['base_sha'], target['head'])) != set(local['declared_paths']):
        raise ValueError('Scoped lifecycle readiness requires the exact changed paths')


def _lifecycle_transition(operation: str, target: dict[str, Any]) -> dict[str, Any]:
    if target['merged_at'] is not None:
        raise ValueError('Merged PRs cannot receive this lifecycle transition')
    after = {'state': target['state'], 'draft': target['draft']}
    if operation == 'close' and target['state'] == 'open':
        after['state'] = 'closed'
    elif operation == 'reopen' and target['state'] == 'closed':
        after['state'] = 'open'
    elif operation == 'ready' and target['state'] == 'open' and target['draft']:
        after['draft'] = False
    else:
        raise ValueError('Lifecycle operation does not match the target pre-state')
    return after


def _lifecycle_execute(root: Path, args: argparse.Namespace, identity: Any) -> dict[str, Any]:
    """A metadata transition proves no CI, review, thread or merge clearance."""
    return LifecycleExecuteContext(root, args, identity).evaluate()


class LifecycleExecuteContext:
    def __init__(self, root, args, identity):
        self.root = root
        self.args = args
        self.identity = identity

    def evaluate(self):
        if (decision := self.verify_expected_head()) is not _NEXT:
            return decision
        self.read_receipt()
        if (decision := self.compare_state()) is not _NEXT:
            return decision
        if (decision := self.apply_transition()) is not _NEXT:
            return decision
        return self.read_back()

    def require_fresh(self) -> None:
        age = (api.datetime.now(UTC) - self.checked).total_seconds()
        if not 0 <= age <= 300:
            raise ValueError("Lifecycle receipt is stale")

    def comparable(self, item):
        return {key: value for key, value in item.items() if key != "observed"}

    def unreviewed_close(self, target):
        if self.args.lifecycle == 'close' and target['node_id'] == self.expected['node_id'] and (target['state'] == 'closed') and (target['head'] != self.expected['head']):
            return {'schema_version': 'pr-lifecycle/v1', 'status': 'blocked', 'operation': 'close', 'acceptance_claims_proven': False, 'transition_verified': False, 'mutation_outcome': 'unverified', 'observed_target': {key: target[key] for key in ('number', 'state', 'draft', 'head')}, 'error': 'GitHub reported the PR closed on an unreviewed head', 'expected_head': self.expected['head'], 'target': target}
        return None

    # A later readback can hide a head change in the mutation response.
    def request_transition(self):
        try:
            payload = json.loads(self.response.stdout)
            if self.args.lifecycle == 'ready':
                node = payload['data']['markPullRequestReadyForReview']['pullRequest']
                if 'errors' not in payload and isinstance(node, dict) and (node.get('id') == self.expected['node_id']) and (node.get('headRefOid') == self.expected['head']) and (node.get('state') == self.expected['state'].upper()) and (type(node.get('isDraft')) is bool) and (node['isDraft'] == self.expected['draft']):
                    self.applied = self.expected
            else:
                self.applied = api._lifecycle_target(payload, self.args.expected_repo, self.args.expected_pr)
        except (KeyError, ValueError, TypeError, AttributeError):
            pass
        if self.applied and (report := self.unreviewed_close(self.applied)):
            return report
        return _NEXT

    def verify_expected_head(self):
        if self.args.expected_head or self.args.expected_thread_id or self.args.review_waiver_file or self.args.export_review_clearance or self.args.expected_base or (sum((bool(value) for value in (self.args.write_receipt, self.args.check_receipt, self.args.apply_lifecycle))) != 1):
            raise ValueError('Lifecycle mode admits one explicit operation without unrelated authority')
        self.path = self.args.receipt or self.root / '.tmp/pr-lifecycle.v1.json'
        if api._scope.hosted_readiness_repository(self.root) and api.git(self.root, 'check-ignore', str(self.path), check=False) == '':
            raise ValueError('Scoped lifecycle readiness requires an ignored receipt destination')
        api._scope.require_policy_repository_path(self.root, self.path, output=self.args.write_receipt)
        self.snapshot = api._lifecycle_snapshot(self.root, self.args)
        if self.args.write_receipt:
            transition = api._lifecycle_transition(self.args.lifecycle, self.snapshot['target'])
            result = {'schema_version': 'pr-lifecycle/v1', 'status': 'pass', 'operation': self.args.lifecycle, 'checked_at': api.datetime.now(UTC).isoformat(), 'acceptance_claims_proven': False, 'snapshot': self.snapshot, 'after': transition}
            api._scope.require_policy_repository_identity(self.root, self.identity)
            api._scope.write_policy_repository_receipt(self.root, self.path, (json.dumps(result, sort_keys=True) + '\n').encode(), self.identity)
            return result
        return _NEXT

    def read_receipt(self):
        raw = api._scope.policy_repository_read(self.root, self.path)
        if len(raw) > 64 * 1024:
            raise ValueError('Lifecycle receipt exceeds the bounded format')
        self.receipt = json.loads(raw)
        if not isinstance(self.receipt, dict) or set(self.receipt) != {'schema_version', 'status', 'operation', 'checked_at', 'acceptance_claims_proven', 'snapshot', 'after'} or self.receipt['schema_version'] != 'pr-lifecycle/v1' or (self.receipt['status'] != 'pass') or (self.receipt['operation'] != self.args.lifecycle) or (self.receipt['acceptance_claims_proven'] is not False):
            raise ValueError('Lifecycle receipt is malformed or belongs to another operation')
        self.checked = api.datetime.fromisoformat(self.receipt['checked_at'])
        if self.checked.tzinfo is None:
            raise ValueError('Lifecycle receipt has no timezone')
        self.require_fresh()
        self.recorded = self.receipt['snapshot']
        self.expected_after = api._lifecycle_transition(self.args.lifecycle, self.recorded['target'])

    # CI and review observations may change independently of the requested transition.
    def compare_state(self):
        if self.receipt["after"] != self.expected_after:
            raise ValueError("Lifecycle receipt changed its expected transition")
        if self.comparable(self.snapshot) != self.comparable(self.recorded):
            raise ValueError("Lifecycle target, replacement, scope or local identity changed")
        api._scope.require_policy_repository_identity(self.root, self.identity)
        if self.args.check_receipt:
            return self.receipt
        final = api._lifecycle_snapshot(self.root, self.args)
        if self.comparable(final) != self.comparable(self.recorded):
            raise ValueError("Lifecycle evidence changed before mutation")
        if not 0 <= (api.datetime.now(UTC) - self.checked).total_seconds() <= 300:
            raise ValueError("Lifecycle receipt is stale before mutation")
        return _NEXT

    # Recheck the exact identity immediately before the single authorized mutation.
    def apply_transition(self):
        if self.args.lifecycle == 'ready':
            query = 'mutation($id:ID!){markPullRequestReadyForReview(input:{pullRequestId:$id}){pullRequest{id isDraft state headRefOid}}}'
            command = ['gh', 'api', 'graphql', '--hostname', 'github.com', '-f', 'query=' + query, '-f', 'id=' + self.recorded['target']['node_id']]
        else:
            command = ['gh', 'api', '--hostname', 'github.com', '--method', 'PATCH', f'repos/{self.args.expected_repo}/pulls/{self.args.expected_pr}', '-f', 'state=' + self.expected_after['state']]
        self.require_fresh()
        self.response = api.run_command(command, self.root, check=False)
        self.expected = {**self.recorded['target'], **self.expected_after}
        self.applied = None
        if not self.response.returncode:
            if (decision := self.request_transition()) is not _NEXT:
                return decision
        return _NEXT

    def read_back(self):
        try:
            after, _raw = api._lifecycle_request(self.root, self.args.expected_repo, self.args.expected_pr)
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            if self.args.lifecycle == 'ready':
                raise api.LifecycleOutcomeUnverified(self.args.lifecycle) from exc
            raise
        if (report := self.unreviewed_close(after)):
            return report
        if self.response.returncode or after != self.expected or self.applied != self.expected:
            raise api.LifecycleOutcomeUnverified(self.args.lifecycle, after)
        api._scope.require_policy_repository_identity(self.root, self.identity)
        return {'schema_version': 'pr-lifecycle/v1', 'status': 'pass', 'operation': self.args.lifecycle, 'target': after, 'acceptance_claims_proven': False, 'transition_verified': True}


def _draft_refs_match(raw, target, repository, args):
    head = raw['head']
    return (target['base'] == args.expected_base and head.get('ref') == args.expected_head
            and isinstance(head.get('repo'), dict)
            and api._github_repository_matches(head['repo'].get('full_name'), repository))


def _close_unexpected_draft(root, repository, target, identity):
    """Close only the draft identified by the create response and readback."""
    api._scope.require_policy_repository_identity(root, identity)
    number = target['number']
    api.run_command(['gh', 'api', '--hostname', 'github.com', '--method', 'PATCH',
                 f'repos/{repository}/pulls/{number}', '-f', 'state=closed'], root, check=False)
    after, _ = api._lifecycle_request(root, repository, number)
    return (after['node_id'] == target['node_id'] and after['state'] == 'closed'
            and after['merged_at'] is None)


class LifecycleOutcomeUnverified(ValueError):
    """An observed hosted result does not match the authorised transition."""
    def __init__(self, operation: str, observed: dict[str, Any] | None = None):
        super().__init__('Lifecycle transition may have occurred; hosted evidence did not verify it; explicit recovery inspection is required')
        self.operation = operation
        self.observed = ({key: observed[key] for key in ('number', 'state', 'draft', 'head')}
                         if observed is not None else None)
