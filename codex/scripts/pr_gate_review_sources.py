"""PR readiness review sources."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

# The entry point supplies the authenticated sibling bindings under isolated Python.
api: Any = globals()["api"]

_NEXT = object()

_SKIP = object()


def _bot_review_is_acceptable(review: dict[str, Any], head_sha: str) -> bool:
    return BotReviewIsAcceptableContext(review, head_sha).evaluate()


class BotReviewIsAcceptableContext:
    def __init__(self, review, head_sha):
        self.review = review
        self.head_sha = head_sha

    def evaluate(self):
        if (decision := self.check_record()) is not _NEXT:
            return decision
        return self.classify_bot()

    def check_record(self):
        if self.review.get('record_only_reply'):
            return False
        state = str(self.review.get('state') or '').upper()
        if state not in {'APPROVED', 'COMMENTED'}:
            return False
        self.body = api._review_body(self.review)
        receipt_markers = re.findall('<!-- codex-review-receipt:[^>]* -->', self.body)
        if receipt_markers and (receipt_markers != ['<!-- codex-review-receipt:v1 -->'] or not self.body.startswith('<!-- codex-review-receipt:v1 -->\n\n')):
            return False
        self.login = api._review_login(self.review)
        if self.login not in api.BOT_REVIEWERS:
            return False
        return _NEXT

    def classify_bot(self):
        if self.login == "tessl-reviewer":
            return api._tessl_review_is_acceptable(self.review, self.head_sha)
        if api._bot_review_has_explicit_no_findings(self.body, self.head_sha):
            return self.login != "coderabbitai" or api._review_sha(self.review) == self.head_sha
        if self.login == "chatgpt-codex-connector" and api._codex_positive_clearance(self.body, self.head_sha):
            return True
        return self.login == "coderabbitai" and api._bot_review_has_explicit_no_findings(
            api._coderabbit_reply_statement(self.body), self.head_sha
        )


def _bot_review_has_blocked_response(body: str, *, parsed_reply: bool=False, login: str='') -> bool:
    if parsed_reply:
        return bool(api.BOT_REPLY_BLOCKED_RE.search(body))
    if login == 'coderabbitai' and api._coderabbit_reply_body(body):
        body = api._coderabbit_reply_statement(body)
        if not body:
            return True
    if api.BOT_REVIEW_BLOCKED_RE.search(body) or api.UNAUTHORIZED_RESPONSE_RE.search(body) or api.STANDALONE_AUTH_RESPONSE_RE.search(body) or api.AUTH_STATUS_RESPONSE_RE.search(body) or api.PERMISSION_DENIED_RESPONSE_RE.search(body) or api.AUTH_ERROR_RESPONSE_RE.search(body) or api.CREDENTIAL_FAILURE_RESPONSE_RE.search(body):
        return True
    return bool(api.AUTH_FAILURE_SEQUENCE_RE.search(body))


def _coderabbit_unbound_positive(body: str, head_sha: str) -> bool:
    """Treat a valid outer no-findings reply as neutral when only decoration names the head."""
    statement = api._coderabbit_reply_statement(body)
    return bool(re.fullmatch(r"No (?:actionable )?(?:comments?|findings?)[.!]?", statement, re.IGNORECASE)
                and not api._body_has_current_head(statement, head_sha)
                and not api._bot_review_has_blocked_response(body, login="coderabbitai"))


def _should_replace_timestamped_candidate(previous: dict[str, Any] | None, timestamp: str, previous_timestamp: str) -> bool:
    """Select the later candidate while preserving blockers on timestamp ties.

    GitHub timestamps are second-granular. When two responses share a timestamp,
    the API order remains meaningful for positive evidence, but a blocker must
    never be overwritten by a later-arriving positive response.
    """
    if previous is None or timestamp > previous_timestamp:
        return True
    if timestamp < previous_timestamp:
        return False
    previous_is_blocked = api._bot_review_has_blocked_response(api._review_body(previous), login=api._review_login(previous))
    return not previous_is_blocked


def current_head_bot_reviews(reviews: list[Any], head_sha: str) -> dict[str, dict[str, Any]]:
    """Return the latest relevant review response for each required bot."""
    return CurrentHeadBotReviewsContext(reviews, head_sha).evaluate()


class CurrentHeadBotReviewsContext:
    def __init__(self, reviews, head_sha):
        self.reviews = reviews
        self.head_sha = head_sha

    def evaluate(self):
        self.latest: dict[str, dict[str, Any]] = {}
        for self.review in self.reviews:
            self.consider_review()
        return self.latest

    def consider_review(self):
        if (decision := self.check_identity()) is not _NEXT:
            return decision
        self.select_latest()

    def check_identity(self):
        if not isinstance(self.review, dict):
            return _SKIP
        self.login = api._review_login(self.review)
        if self.login not in api.BOT_REVIEWERS:
            return _SKIP
        body = api._review_body(self.review)
        review_sha = api._review_sha(self.review)
        is_current_head = review_sha == self.head_sha
        is_blocked = api._bot_review_has_blocked_response(body, login=self.login)
        is_bound_to_other_head = api._body_has_other_head(body, self.head_sha)
        is_unbound_blocker = is_blocked and (not review_sha) and (not is_bound_to_other_head)
        if not (is_current_head or is_unbound_blocker):
            return _SKIP
        return _NEXT

    def select_latest(self):
        previous = self.latest.get(self.login)
        review_timestamp = api._review_timestamp(self.review)
        previous_timestamp = api._review_timestamp(previous) if previous else ""
        if api._should_replace_timestamped_candidate(previous, review_timestamp, previous_timestamp):
            self.latest[self.login] = self.review


def review_comments(
    root: Path, number: int, *, hostname: str | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    return api._paginated_comments(root, f"pulls/{number}/comments", "review-comment", hostname=hostname)


def _paginated_comments(
    root: Path, path: str, label: str, *, hostname: str | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    slug, error = api.repository_slug(root)
    if error or not slug:
        return [], error or f"repository slug unavailable for {label} query"
    return api.review_inventory_collection(root, f"repos/{slug}/{path}", hostname)


def review_repository_host(pr: dict[str, Any], slug: str) -> tuple[str | None, str | None]:
    """Bind API routing to the validated HTTPS pull-request identity."""
    value = pr.get("url")
    if not isinstance(value, str):
        return None, "PR URL is missing or malformed"
    try:
        parsed = urlsplit(value)
        if parsed.scheme != "https" or not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", parsed.netloc) or parsed.path != f"/{slug}/pull/{pr['number']}" or parsed.query or parsed.fragment:
            return None, "PR URL must identify the matching HTTPS repository and pull request"
        return parsed.netloc, None
    except ValueError:
        return None, "PR URL has an invalid host or port"


def review_inventory_collection(root: Path, path: str, hostname: str | None=None) -> tuple[list[dict[str, Any]], str | None]:
    """Decode all REST pages; unavailable or malformed sources never mean empty."""
    return ReviewInventoryCollectionContext(root, path, hostname).evaluate()


class ReviewInventoryCollectionContext:
    def __init__(self, root, path, hostname):
        self.root = root
        self.path = path
        self.hostname = hostname

    def evaluate(self):
        host_args = ["--hostname", self.hostname] if self.hostname is not None else []
        self.result = api.run_command(
            ["gh", "api", self.path, *host_args, "--paginate", "--slurp"], self.root, check=False
        )
        if self.result.returncode:
            detail = (self.result.stderr.strip() or self.result.stdout.strip() or "command failed").splitlines()[0]
            return ([], f"review inventory unavailable: {self.path}: {detail}")
        try:
            if (decision := self.collect_pages()) is not _NEXT:
                return decision
        except (ValueError, TypeError) as exc:
            return ([], f"invalid review inventory: {self.path}: {exc}")

    def collect_pages(self):
        self.decode_pages()
        return (self.entries, None)

    def decode_pages(self):
        pages = json.loads(self.result.stdout)
        if not isinstance(pages, list) or not pages or any((not isinstance(page, list) or any((not isinstance(entry, dict) for entry in page)) for page in pages)):
            raise ValueError('expected paginated arrays of objects')
        self.entries = [entry for page in pages for entry in page]
        for entry in self.entries:
            user = entry.get('user')
            if not isinstance(user, dict) or not isinstance(user.get('login'), str) or (not user['login']) or ('body' not in entry) or (entry['body'] is not None and (not isinstance(entry['body'], str))):
                raise ValueError('source author or body unavailable')
            commit_id = entry.get('commit_id')
            if commit_id is not None and (not isinstance(commit_id, str) or not api.SHA_RE.fullmatch(commit_id)):
                raise ValueError('source commit_id must be a full SHA or null')
            if self.path.endswith('/reviews') and (not isinstance(entry.get('state'), str) or entry['state'] not in {'APPROVED', 'COMMENTED', 'CHANGES_REQUESTED', 'DISMISSED', 'PENDING'}):
                raise ValueError('formal review state is missing or invalid')


def clearance_sources(reviews: list[dict[str, Any]], inline: list[dict[str, Any]], comments: list[dict[str, Any]], *, resolve_review_tree: Callable[[str], str] | None=None, qualify_review: Callable[[dict[str, Any]], bool] | None=None) -> list[dict[str, str]]:
    """Fingerprint all authors' review sources, not just bots or open threads."""
    return ClearanceSourcesContext(reviews, inline, comments, resolve_review_tree, qualify_review).evaluate()


class ClearanceSourcesContext:
    def __init__(self, reviews, inline, comments, resolve_review_tree, qualify_review):
        self.reviews = reviews
        self.inline = inline
        self.comments = comments
        self.resolve_review_tree = resolve_review_tree
        self.qualify_review = qualify_review

    def evaluate(self):
        from pr_review_clearance import _absolute_http_url

        self._absolute_http_url = _absolute_http_url
        self.sources: dict[str, dict[str, str]] = {}
        for self.kind, self.entries in (
            ("review", self.reviews),
            ("inline", self.inline),
            ("comment", self.comments),
        ):
            self.collect_entries()
        return sorted(self.sources.values(), key=lambda source: source["url"])

    def collect_entries(self):
        for self.entry in self.entries:
            self.consider_entry()

    def consider_entry(self):
        self.read_identity()
        self.record_source()

    def read_identity(self):
        user = self.entry.get('user')
        self.login = user.get('login') if isinstance(user, dict) else None
        self.url = self.entry.get('html_url')
        body = self.entry.get('body')
        if not isinstance(self.login, str) or not self.login or (not isinstance(self.url, str)) or (not self.url) or ('body' not in self.entry) or (body is not None and (not isinstance(body, str))):
            raise ValueError('review source is missing its author, URL or body')
        if not self._absolute_http_url(self.url):
            raise ValueError('review source URL must be an absolute HTTP or HTTPS URI')
        self.login = self.login.removesuffix('[bot]')
        if not self.login:
            raise ValueError('review source author is empty after normalization')
        self.digest = hashlib.sha256(json.dumps({'kind': self.kind, 'author': self.login, 'body': body, 'commit': self.entry.get('commit_id'), 'state': self.entry.get('state'), 'updated_at': self.entry.get('updated_at'), 'submitted_at': self.entry.get('submitted_at')}, sort_keys=True, separators=(',', ':')).encode()).hexdigest()

    def record_source(self):
        if self.url in self.sources:
            raise ValueError('duplicate review source URL')
        source = {'url': self.url, 'sha256': self.digest, 'kind': self.kind, 'author': self.login}
        if self.kind == 'review' and self.resolve_review_tree is not None and (self.qualify_review is None or self.qualify_review(self.entry)):
            validated_sha = api._review_sha(self.entry)
            if validated_sha is not None:
                if not api.SHA_RE.fullmatch(validated_sha):
                    raise ValueError('formal review commit must be a full SHA')
                tree_sha = self.resolve_review_tree(validated_sha)
                if not api.SHA_RE.fullmatch(tree_sha):
                    raise ValueError('formal review commit tree must be a full SHA')
                source.update(validated_sha=validated_sha, tree_sha=tree_sha)
        self.sources[self.url] = source


def collect_clearance_sources(root: Path, number: int, slug: str, hostname: str) -> tuple[list[dict[str, str]], str | None]:
    """Collect the full review, inline-comment and issue-comment inventories."""
    collections: list[list[dict[str, Any]]] = []
    for path in (f"pulls/{number}/reviews", f"pulls/{number}/comments", f"issues/{number}/comments"):
        entries, error = api.review_inventory_collection(root, f"repos/{slug}/{path}", hostname)
        if error:
            return [], error
        collections.append(entries)
    try:
        return api.clearance_sources(*collections), None
    except ValueError as exc:
        return [], str(exc)


def inspection_request_body(reviewer: str, head: str, clarify: bool, source: str | None=None, retry_source: str | None=None) -> str:
    """Build a bounded inspection or recorded-review clarification request."""
    return InspectionRequestBodyContext(reviewer, head, clarify, source, retry_source).evaluate()


class InspectionRequestBodyContext:
    def __init__(self, reviewer, head, clarify, source, retry_source):
        self.reviewer = reviewer
        self.head = head
        self.clarify = clarify
        self.source = source
        self.retry_source = retry_source

    def evaluate(self):
        if (decision := self.select_reviewer()) is not _NEXT:
            return decision
        return self.request_text()

    def select_reviewer(self):
        if self.reviewer not in {"codex", "coderabbitai"} or not api.SHA_RE.fullmatch(self.head):
            raise ValueError("unsupported reviewer or non-full head")
        if self.clarify and (self.reviewer != "coderabbitai" or not self.source):
            raise ValueError("clarification requires CodeRabbit's current-head source URL")
        if self.retry_source and (self.reviewer != "coderabbitai" or self.clarify or self.source):
            raise ValueError("retry requires CodeRabbit's unavailable-review source URL")
        if self.clarify:
            return f"@coderabbitai Report the outcome of the automated CodeRabbit code review recorded at {self.source} for {self.head}. Determine whether that recorded code review completed; if it did not, identify the gap. Refresh that exact linked GitHub comment once through authenticated read-only access; use its current body and update time rather than a cached earlier version. If the source cannot be refreshed or is no longer bound to this head, report that evidence gap. Report recorded findings and evidence limits. Do not repeat inspection. Only if the recorded review completed and has no actionable comments, reply with exactly `Recorded review status for {self.head}: completed; no actionable comments recorded.` Otherwise report the recorded findings or evidence limits instead of that sentence. This response is informational only. Do not issue a clearance verdict or an approval. Do not hide findings or a failed or incomplete review. This requests recorded status only, not approval, merge or thread resolution. Do not enable paid services or change source."
        return _NEXT

    def request_text(self):
        if self.retry_source:
            action = f'Retry the full review for {self.head} after the unavailable response at {self.retry_source}. Independently inspect the current PR diff'
            mention = '@coderabbitai full review'
        else:
            action = f'Independently inspect the current PR diff for {self.head}'
            mention = '@codex review' if self.reviewer == 'codex' else '@coderabbitai full review'
        separator = '\n\n' if self.reviewer == 'coderabbitai' and (not self.clarify) else ' '
        formal = 'Publish the normal automatic review completion or a formal review on this exact head; a conversational reply alone cannot provide CodeRabbit clearance. ' if self.reviewer == 'coderabbitai' else ''
        return f'{mention}{separator}{action}. Only if inspection completed and there are no remaining findings, state `No findings for {self.head}.`; otherwise list actionable findings. For a completed no-findings inspection, use that standalone statement as the only prose outside the standard provider wrapper. Only provider tool traces or fixed benign status explanations may appear in analysis; report substantive limitations or findings instead of a no-findings verdict. Do not hide findings or a failed or incomplete inspection to fit this format. This requests inspection evidence only, not approval, merge or thread resolution. ' + formal + 'Do not enable paid services or change source.'


def issue_comments(root: Path, number: int) -> tuple[list[dict[str, Any]], str | None]:
    return api._paginated_comments(root, f"issues/{number}/comments", "issue-comment")


def authenticated_review_actor(root: Path) -> dict:
    """Look up and validate the actor used to authenticate request comments."""
    actor = json.loads(api.run_command(["gh", "api", "user"], root).stdout)
    if (not isinstance(actor, dict) or type(actor.get("id")) is not int or actor["id"] <= 0
        or not isinstance(actor.get("login"), str) or not actor["login"]):
        raise ValueError("authenticated request actor is unavailable")
    return actor


def reinspection_request_body(head: str, source: str) -> str:
    """Share the exact source-bound full-inspection request identity."""
    return (api.inspection_request_body("coderabbitai", head, False)
            + f" Reinspection follows the later outstanding concern at {source}. "
            "Address that concern and the current PR metadata explicitly.")
