"""PR readiness hosted."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote

# The entry point supplies the authenticated sibling bindings under isolated Python.
api: Any = globals()["api"]

_NEXT = object()

_STOP = object()

_SKIP = object()


def worker_branch_pr(root: Path, repository: str) -> tuple[dict[str, Any] | None, str | None]:
    return WorkerBranchPrContext(root, repository).evaluate()


class WorkerBranchPrContext:
    def __init__(self, root, repository):
        self.root = root
        self.repository = repository

    def evaluate(self):
        if (decision := self.fetch_pulls()) is not _NEXT:
            return decision
        return self.select_pull()

    def fetch_pulls(self):
        self.branch = api.git(self.root, 'branch', '--show-current')
        if not self.branch:
            return (None, 'worker readiness requires a named branch')
        owner = self.repository.split('/', 1)[0]
        result = api.run_command(['gh', 'api', '--hostname', 'github.com', '--method', 'GET', f'repos/{self.repository}/pulls', '-f', f'head={owner}:{self.branch}', '-f', 'state=all', '-F', 'per_page=1'], self.root, check=False)
        if result.returncode:
            return (None, 'worker readiness could not query the bound GitHub repository')
        try:
            self.pulls = json.loads(result.stdout)
        except json.JSONDecodeError:
            return (None, 'worker readiness received an invalid branch PR response')
        if not isinstance(self.pulls, list) or len(self.pulls) > 1:
            return (None, 'worker readiness received an invalid branch PR response')
        return _NEXT

    def select_pull(self):
        if not self.pulls:
            return (None, None)
        pull = self.pulls[0]
        if not isinstance(pull, dict) or type(pull.get('number')) is not int or pull['number'] < 1:
            return (None, 'worker readiness received an invalid branch PR identity')
        url = f"https://github.com/{self.repository}/pull/{pull['number']}"
        try:
            matches = pull['html_url'].casefold() == url.casefold() and pull['head']['ref'] == self.branch and (pull['head']['repo']['full_name'].casefold() == self.repository.casefold()) and (pull['base']['repo']['full_name'].casefold() == self.repository.casefold())
        except (KeyError, TypeError, AttributeError):
            matches = False
        if not matches:
            return (None, 'worker readiness received a PR outside the bound branch or repository')
        return ({'number': pull['number'], 'url': pull['html_url']}, None)


def gh_pr(root: Path, *, for_export: bool=False, number: int | None=None) -> tuple[dict[str, Any] | None, str | None]:
    return GhPrContext(root, for_export, number).evaluate()


class GhPrContext:
    def __init__(self, root, for_export, number):
        self.root = root
        self.for_export = for_export
        self.number = number

    def evaluate(self):
        self.request_fields()
        if (decision := self.query_pull()) is not _NEXT:
            return decision
        return self.check_response()

    def fetch_hosted_branch(self):
        self.branch = api.git(self.root, 'symbolic-ref', '--short', 'HEAD', check=False)
        if not self.branch:
            return (None, 'hosted readiness requires a local branch')
        self.fields += ',isCrossRepository'
        self.command.extend(['--repo', f'github.com/{self.hosted_repository}', '--json', self.fields, '--', str(self.number or self.branch)])
        return _NEXT

    def populate_pull(self):
        if (decision := self.decode_pull()) is not _NEXT:
            return decision
        if (decision := self.retain_policy_error()) is not _NEXT:
            return decision
        return _NEXT

    def collect_tessl(self):
        tessl_checks, self.error = api.tessl_check_inventory(self.root, self.slug, self.pr.get('headRefOid'), self.hostname)
        if self.error:
            return (None, self.error)
        history = {}
        for review in self.reviews:
            sha = api._review_sha(review)
            if not sha or not api.SHA_RE.fullmatch(sha) or sha == self.pr.get('headRefOid') or (sha in history) or (review.get('state') not in {'APPROVED', 'DISMISSED'}) or (api._tessl_review_narrative({**review, 'state': 'APPROVED'}) not in api.TESSL_CHECKED_NARRATIVES and api._tessl_single_advisory(review) is None and not api._authoring_history_envelope(review)):
                continue
            prior_checks, self.error = api.tessl_check_inventory(self.root, self.slug, sha, self.hostname)
            if self.error:
                return (None, f'{self.error} for historical Tessl review at {sha}')
            history[sha] = prior_checks
        self.pr = {**self.pr, 'tessl_check_runs': tessl_checks, 'tessl_historical_check_runs': history}
        return _NEXT

    # The summary alone cannot establish complete historical review coverage.
    def decode_pull(self):
        self.pr = json.loads(self.result.stdout)
        if not isinstance(self.pr, dict) or type(self.pr.get('number')) is not int or self.pr['number'] <= 0:
            return (None, 'hosted PR identity is malformed')
        if self.hosted_repository and (self.pr.get('isCrossRepository') is not False or self.pr.get('headRefName') != self.branch or (self.number is not None and self.pr.get('number') != self.number)):
            return (None, 'hosted readiness requires the exact same-repository pull request')
        repository = self.hosted_repository or self.bound_repository
        self.slug, self.error = (repository, None) if repository else api.repository_slug(self.root)
        if self.error or not self.slug:
            return (None, self.error or 'repository unavailable for complete review query')
        self.hostname, self.error = api.review_repository_host(self.pr, self.slug)
        if self.error or not self.hostname:
            return (None, self.error or 'repository host unavailable')
        self.policy, self.check_evidence, self.error = api.required_checks_snapshot(self.root, self.slug, self.pr.get('baseRefName'), self.pr.get('baseRefOid'), self.pr.get('headRefOid'), self.hostname, pr_number=self.pr['number'])
        return _NEXT

    def retain_policy_error(self):
        policy_error = self.error
        self.reviews, self.error = api.review_inventory_collection(self.root, f"repos/{self.slug}/pulls/{self.pr['number']}/reviews", self.hostname)
        if self.error:
            return (None, self.error)
        if any((api._review_login(review) == 'tessl-reviewer' for review in self.reviews)):
            if (decision := self.collect_tessl()) is not _NEXT:
                return decision
        return ({**self.pr, 'requiredCheckPolicy': self.policy, 'reviews': self.reviews, 'review_inventory_hostname': self.hostname, 'requiredCheckEvidence': self.check_evidence, 'requiredCheckPolicyError': policy_error}, None)

    def request_fields(self):
        self.fields = "number,url,state,author,headRefName,headRefOid,baseRefName,baseRefOid,isDraft,reviewDecision,reviews,statusCheckRollup"
        self.bound_repository = api._scope.readiness_repository()
        self.command = ["gh", "pr", "view"]
        self.hosted_repository = api._scope.hosted_readiness_repository(self.root)
        if self.number is not None and not (self.hosted_repository or self.bound_repository):
            self.fields += ',isCrossRepository'

    def query_pull(self):
        if self.hosted_repository:
            if (decision := self.fetch_hosted_branch()) is not _NEXT:
                return decision
        elif self.bound_repository:
            if self.number is None:
                return api.worker_branch_pr(self.root, self.bound_repository)
            self.fields += ',isCrossRepository'
            self.command.extend(['--repo', f'github.com/{self.bound_repository}', '--json', self.fields, '--', str(self.number)])
        else:
            if self.number is not None:
                self.command.append(str(self.number))
            self.command.extend(['--json', self.fields])
        self.result = api.run_command(self.command, self.root, check=False)
        return _NEXT

    def check_response(self):
        if self.result.returncode != 0:
            text = (self.result.stderr or self.result.stdout).strip().lower()
            if "no pull requests found" in text or "could not resolve to a pull request" in text:
                return (None, None)
            return (
                None,
                (self.result.stderr or self.result.stdout or "gh pr view failed").strip().splitlines()[0],
            )
        try:
            if (decision := self.populate_pull()) is not _NEXT:
                return decision
        except json.JSONDecodeError as exc:
            return (None, f"gh pr view returned invalid JSON: {exc.msg}")


def repository_slug(root: Path, *, required_host: str | None=None) -> tuple[str | None, str | None]:
    return RepositorySlugContext(root, required_host).evaluate()


class RepositorySlugContext:
    def __init__(self, root, required_host):
        self.root = root
        self.required_host = required_host

    def evaluate(self):
        if (decision := self.fetch_identity()) is not _NEXT:
            return decision
        return self.decode_identity()

    def fetch_identity(self):
        fields = "nameWithOwner,url" if self.required_host else "nameWithOwner"
        command = ["gh", "repo", "view", "--json", fields]
        if repository := api._scope.hosted_readiness_repository(self.root):
            command.append(f"github.com/{repository}")
        self.result = api.run_command(command, self.root, check=False)
        if self.result.returncode != 0:
            return (
                None,
                (self.result.stderr or self.result.stdout or "gh repo view failed").strip().splitlines()[0],
            )
        return _NEXT

    def decode_identity(self):
        try:
            payload = json.loads(self.result.stdout)
            if not isinstance(payload, dict):
                return (None, 'gh repo view returned invalid repository metadata: expected an object')
            value = payload.get('nameWithOwner')
        except json.JSONDecodeError as exc:
            return (None, f'gh repo view returned invalid JSON: {exc.msg}')
        if not isinstance(value, str) or not re.fullmatch('[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', value) or any((segment in {'.', '..'} for segment in value.split('/'))):
            return (None, 'gh repo view returned an invalid repository identity')
        if self.required_host and payload.get('url') != f'https://{self.required_host}/{value}':
            return (None, 'gh repo view returned a repository on an unexpected host')
        return (value, None)


def hosted_remote_sha(root: Path, repository: str, ref: str) -> str | None:
    """Read one exact GitHub branch without consulting workspace Git configuration."""
    return HostedRemoteShaContext(root, repository, ref).evaluate()


class HostedRemoteShaContext:
    def __init__(self, root, repository, ref):
        self.root = root
        self.repository = repository
        self.ref = ref

    def evaluate(self):
        if (decision := self.request_ref()) is not _NEXT:
            return decision
        return self.verify_object()

    def request_ref(self):
        if not re.fullmatch('[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', self.repository) or any((segment in {'.', '..'} for segment in self.repository.split('/'))) or (not isinstance(self.ref, str)) or (not self.ref) or any((character in self.ref for character in '\x00\r\n')):
            return None
        endpoint = f"repos/{self.repository}/git/ref/heads/{quote(self.ref, safe='')}"
        result = api.run_command(['gh', 'api', endpoint, '--hostname', 'github.com'], self.root, check=False)
        if result.returncode != 0:
            return None
        try:
            self.payload = json.loads(result.stdout)
        except json.JSONDecodeError:
            return None
        if not isinstance(self.payload, dict):
            return None
        self.git_object = self.payload.get('object')
        return _NEXT

    def verify_object(self):
        if not isinstance(self.git_object, dict):
            return None
        sha = self.git_object.get("sha")
        if (
            self.payload.get("ref") != f"refs/heads/{self.ref}"
            or self.git_object.get("type") != "commit"
            or (not isinstance(sha, str))
            or (api.SHA_RE.fullmatch(sha) is None)
        ):
            return None
        return sha


def _parse_review_thread_page(raw: str, page_number: int) -> tuple[list[dict[str, Any]], bool, str | None, str | None]:
    return ParseReviewThreadPageContext(raw, page_number).evaluate()


class ParseReviewThreadPageContext:
    def __init__(self, raw, page_number):
        self.raw = raw
        self.page_number = page_number

    def evaluate(self):
        if (decision := self.decode_page()) is not _NEXT:
            return decision
        if (decision := self.validate_data()) is not _NEXT:
            return decision
        if (decision := self.validate_nodes()) is not _NEXT:
            return decision
        return self.read_cursor()

    def decode_page(self):
        try:
            payload = json.loads(self.raw)
        except json.JSONDecodeError as exc:
            return ([], False, None, f'review-thread response page {self.page_number} was invalid: {exc}')
        if not isinstance(payload, dict):
            return ([], False, None, f'review-thread response page {self.page_number} was invalid: response must be an object')
        if 'errors' in payload:
            errors = payload['errors']
            if not isinstance(errors, list):
                return ([], False, None, f'review-thread response page {self.page_number} was invalid: errors must be an array')
            return ([], False, None, f'review-thread response page {self.page_number} contained GraphQL errors')
        self.data = payload.get('data')
        return _NEXT

    def validate_data(self):
        if not isinstance(self.data, dict):
            return ([], False, None, f'review-thread response page {self.page_number} was invalid: data must be an object')
        repository = self.data.get('repository')
        if not isinstance(repository, dict):
            return ([], False, None, f'review-thread response page {self.page_number} was invalid: repository must be an object')
        pull_request = repository.get('pullRequest')
        if not isinstance(pull_request, dict):
            return ([], False, None, f'review-thread response page {self.page_number} was invalid: pullRequest must be an object')
        threads = pull_request.get('reviewThreads')
        if not isinstance(threads, dict):
            return ([], False, None, f'review-thread response page {self.page_number} was invalid: reviewThreads must be an object')
        self.nodes = threads.get('nodes')
        self.page_info = threads.get('pageInfo')
        return _NEXT

    def validate_nodes(self):
        if not isinstance(self.nodes, list) or not all((isinstance(node, dict) for node in self.nodes)):
            return ([], False, None, f'review-thread response page {self.page_number} was invalid: nodes must be objects')
        for index, node in enumerate(self.nodes):
            node_id = node.get('id')
            if not isinstance(node_id, str) or not node_id or len(node_id) > 256:
                return ([], False, None, f'review-thread response page {self.page_number} was invalid: node {index} id must be a nonempty string of at most 256 characters')
            if not isinstance(node.get('isResolved'), bool):
                return ([], False, None, f'review-thread response page {self.page_number} was invalid: node {index} isResolved must be boolean')
        if not isinstance(self.page_info, dict):
            return ([], False, None, f'review-thread response page {self.page_number} was invalid: pageInfo must be an object')
        self.has_next_page = self.page_info.get('hasNextPage')
        if not isinstance(self.has_next_page, bool):
            return ([], False, None, f'review-thread response page {self.page_number} was invalid: hasNextPage must be boolean')
        return _NEXT

    def read_cursor(self):
        end_cursor = self.page_info.get("endCursor")
        if self.has_next_page and (not isinstance(end_cursor, str) or not end_cursor):
            return (
                [],
                False,
                None,
                f"review-thread response page {self.page_number} was invalid: missing endCursor",
            )
        return (self.nodes, self.has_next_page, end_cursor if isinstance(end_cursor, str) else None, None)


def review_threads(root: Path, number: int, head_sha: str, *, hostname: str | None=None) -> tuple[dict[str, Any], str | None]:
    return ReviewThreadsContext(root, number, head_sha, hostname).evaluate()


class ReviewThreadsContext:
    def __init__(self, root, number, head_sha, hostname):
        self.root = root
        self.number = number
        self.head_sha = head_sha
        self.hostname = hostname

    def evaluate(self):
        if (decision := self.prepare_query()) is not _NEXT:
            return decision
        return self.paginate()

    def collect_page(self):
        if (decision := self.request_page()) is not _NEXT:
            return decision
        if (decision := self.count_unresolved()) is not _NEXT:
            return decision
        if (decision := self.advance_cursor()) is not _NEXT:
            return decision
        return _SKIP

    def request_page(self):
        self.pages += 1
        command = ['gh', 'api', 'graphql', *(['--hostname', self.hostname] if self.hostname is not None else []), '-f', f'query={self.query}', '-f', f'owner={self.owner}', '-f', f'name={self.name}', '-F', f'number={self.number}']
        if self.cursor is not None:
            command.extend(['-f', f'cursor={self.cursor}'])
        result = api.run_command(command, self.root, check=False)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or 'review-thread query failed').strip().splitlines()[0]
            return ({}, f'review-thread query page {self.pages} failed: {detail}')
        self.nodes, self.has_next_page, self.end_cursor, self.error = api._parse_review_thread_page(result.stdout, self.pages)
        if self.error:
            return ({}, self.error)
        return _NEXT

    def count_unresolved(self):
        for node in self.nodes:
            comments = node.get('comments')
            tail = comments.get('nodes') if isinstance(comments, dict) else None
            if node['isResolved'] and isinstance(tail, list) and (len(tail) == 1) and isinstance(tail[0], dict):
                commit = tail[0].get('commit')
                reply_node = tail[0].get('id')
                if isinstance(commit, dict) and commit.get('oid') == self.head_sha and isinstance(reply_node, str) and (0 < len(reply_node) <= 256):
                    self.resolved_thread_reply_nodes.append(reply_node)
        self.fetched_threads += len(self.nodes)
        self.unresolved += sum((1 for node in self.nodes if node['isResolved'] is False))
        self.unresolved_thread_ids.extend((node['id'] for node in self.nodes if node['isResolved'] is False))
        if not self.has_next_page:
            return _STOP
        return _NEXT

    def advance_cursor(self):
        if self.end_cursor is None:
            return ({}, f"review-thread response page {self.pages} was invalid: missing endCursor")
        if self.end_cursor in self.seen_cursors:
            return ({}, f"review-thread response page {self.pages} repeated endCursor")
        self.seen_cursors.add(self.end_cursor)
        self.cursor = self.end_cursor
        return _NEXT

    def prepare_query(self):
        slug, self.error = api.repository_slug(self.root)
        if self.error or not slug:
            return ({}, self.error or "repository slug unavailable for review-thread query")
        self.owner, self.name = slug.split("/", 1)
        self.query = "query($owner:String!, $name:String!, $number:Int!, $cursor:String) {\n      repository(owner:$owner, name:$name) {\n        pullRequest(number:$number) {\n          reviewThreads(first:100, after:$cursor) {\n            pageInfo { hasNextPage endCursor }\n            nodes {\n              id isResolved\n              comments(last:1) { nodes { id commit { oid } } }\n            }\n          }\n        }\n      }\n    }"
        self.cursor: str | None = None
        self.seen_cursors: set[str] = set()
        self.pages = 0
        self.fetched_threads = 0
        self.unresolved = 0
        self.unresolved_thread_ids: list[str] = []
        self.resolved_thread_reply_nodes: list[str] = []
        return _NEXT

    def paginate(self):
        while True:
            decision = self.collect_page()
            if decision is _STOP:
                break
            if decision is not _SKIP:
                return decision
        return ({'unresolved_threads': self.unresolved, 'unresolved_thread_ids': sorted(set(self.unresolved_thread_ids)), 'resolved_thread_reply_nodes': sorted(self.resolved_thread_reply_nodes if len(set(self.resolved_thread_reply_nodes)) == len(self.resolved_thread_reply_nodes) else []), 'truncated': False, 'head_sha': self.head_sha, 'pages': self.pages, 'fetched_threads': self.fetched_threads}, None)
