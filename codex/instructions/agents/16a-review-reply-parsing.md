# CodeRabbit Review-Reply Parsing

Read only when PR readiness evaluates an authenticated CodeRabbit chat reply
for a current-head no-findings verdict. Ordinary Git mutations do not need
this parser contract.

CodeRabbit's authenticated chat-reply layout may wrap a standalone current-head
no-findings verdict in its fixed reply marker, optional standard tip and
analysis disclosure, one optional plain or inline-code user mention, and standard AI footer.
The installed-wheel verification disclosure must preserve provenance: its link must identify one authenticated CodeRabbit discussion in the active PR at the current head; missing, foreign, duplicate or stale evidence fails closed.
Require the linked source to contain the complete observed verification envelope, reply to the authenticated current-head metadata finding, and precede the clarification. An original finding, unrelated note or remaining-finding report is not verification.
State full head and base identifiers in the envelope and compare both with the active PR; unnamed identifiers cannot clear a changed base or replace missing provenance.
The complete fixed tip may precede the reply marker or follow it; permit one
tip only, and reject arbitrary prefixes or altered tip text in either order.
The mention may precede the verdict or occupy its own paragraph before or after
the analysis disclosure. An optional fixed `Learnings added` appendix after
the AI footer is decoration: require its complete disclosure, metadata fence
and standard note, and never use its payload as verdict evidence.
A fixed `Learnings used` disclosure may follow that appendix or appear alone
after the footer. Require its complete disclosure and metadata fence, admit
each appendix at most once in this order, and never read its payload as a verdict.
The fixed `Learnings used` disclosure may also appear immediately before the
standard AI footer; apply the same metadata and boundary checks in that order.
Parse those Markdown boundaries;
do not search arbitrary report text for a positive phrase. The verdict must be
outside quotes, code, and the analysis disclosure. Unknown HTML layouts, extra
verdict prose, service-error responses, and unavailable parsing dependencies
fail closed. Two complete static-inspection disclosure layouts also qualify:
the independent inspection report and its linked clarification. Require their
outer standalone full-head verdict, complete provenance, successful diff-check
statement, explicit non-execution/evidence limits, read-only authority limits,
and AI footer. Admit only the supported paragraph envelopes, not arbitrary
inspection prose or a verdict inside a provenance link. These disclosures
describe review evidence; they do not prove CI, runtime or merge readiness.
The fixed installed-wheel metadata-verification clarification qualifies only with its outer verdict, exact verification paragraph and GitHub PR discussion link, exact no-approval/no-merge disclaimer, and AI footer.
This clarification retains the required supported analysis disclosure; its verification link does not exempt it from that requirement.
The link explains the repair but supplies no clearance; unknown or additional paragraphs remain blocked.
The complete observed two-file memory/launcher source-inspection report and its
linked clarification also qualify. Require their exact paragraph/list envelopes,
standalone full-head verdict, base revision, explicit non-execution limits and
authority limits, and standard AI footer. Their fixed “both changed files” claim
must match `codex/config.toml` and `codex/scripts/validate-codex-hooks.sh` in the
committed diff. A clarification must link to an authenticated
complete source-inspection report in the same PR, never another clarification.
The report's hosted-result prose is not CI proof; live required checks remain
independently mandatory. Unknown sections, extra findings or altered limits fail
closed; this is not a general positive-phrase extractor.
When an analysis disclosure is present, validate it as a supported provider
tool trace or fixed benign status explanation. Free-form review narrative,
including findings, cannot be hidden behind a positive outer verdict; an unknown
disclosure requires inspection rather than automatic clearance. The observed
plain-mention reply may omit analysis only when that mention is its own complete
paragraph before the standalone verdict. Otherwise the wrapped chat-reply
requires an analysis disclosure containing at least one exact permitted
explanation or recognized command trace. Reject an empty, marker-only, or
output-metadata-only disclosure. The
two complete static-inspection report layouts are separate evidence forms and
may omit the chat analysis wrapper.
The `Script executed` label and shell fence language are not enough to make
fenced content a known trace. Admit only the observed single-command forms:
`git diff <full base> <full head> --stat`, a GitHub issue-comment API read, or
the fixed closing-tag `printf` fixture. Reject empty traces, narrative,
additional lines and unknown commands. This classifies returned evidence;
it neither executes the trace nor grants permission to execute it.
Bind a diff trace's revisions to the report's declared base and head; reject
the trace when that provenance is absent or different.
A fixed completed-source verdict may clarify that a limit affected only a
separate automatic action. Require the complete known six-paragraph envelope,
matching full heads, declared base/count and explicit execution/authority limits.
Bind its one-to-fifteen word count to the actual diff. This direct verdict cannot
serve as the full-inspection source of another clarification. An attached failed
action, actual quota failure, extra finding or unknown prose still fails closed.
The fixed inspection-request producer asks for the supported standalone verdict
outside the standard wrapper; only known traces or fixed status explanations qualify in analysis.
It explicitly forbids hiding findings or failed/incomplete inspection to fit a
format. This formatting request is not clearance; only authenticated returned
evidence and the unchanged readiness gates can supply it.
Before quorum, compare the disclosed file count with the complete committed
diff inventory, bind the disclosed base to this PR's expected base, require the
prior revision to be an ancestor of the full current head, and bind a
clarification link to this PR's authenticated full-inspection comment in the
complete inventory. Missing, stale, unrelated or unauthenticated provenance
fails closed even when another reviewer supplies ordinary clearance.

Parse replies in a disposable working directory using isolated Python and the
verified pinned distribution, never repository-local imports. Reuse a bounded
process-local cache of reply bodies across gate evaluations, including failed
parses. Timeout cleanup terminates the owned parser process group, including
wrapper descendants. Authenticate the CodeRabbit author before launching its
parser.

Unknown analysis blocks qualification even when its prose is not an execution
failure. Keep service-status detection separate from that boundary. Inspect
standalone service statuses and identified tool-output fences (an output label,
output length, or output/stdout/stderr fence tag), including known service-error
prefixes. Reviewed code and explanatory prose are not output. Preserve Markdown
line breaks and match complete prose responses, including recognized retry
instructions, rather than isolated explanatory lines. In identified tool
output, a known failure status followed by a colon and diagnostic detail
remains a failure; do not extend that rule to prose.

This adapter does not admit generic review summaries, another author, stale
verdicts, unresolved threads, or missing independent reviewers, and does not
grant deployment or merge authority.

The exact leading `<!-- codex-review-receipt:v1 -->` marker followed by a
blank line may decorate one supported Codex report or standalone verdict.
Remove that single prefix only inside the authenticated Codex adapters; retain
the complete report, head binding and footer checks. Duplicate, altered or
embedded markers and added findings remain unsupported. The receipt marker alone
cannot establish the trigger or supply code-review clearance.

The authenticated Codex connector's fixed code-review no-issues report may
also qualify when its reviewed commit matches the current head and its complete
standard footer is intact. Extra findings, errors or unknown layout fail closed.
The parser accepts the optional `codex-review-receipt:v1` header and fixed endings
such as `Another round soon, please!`, `Bravo.` and `What shall we delve into next?`.
It rejects duplicate or unknown receipt headers and unknown endings.

An exact security-only no-findings report labelled `Automatically triggered`
is informational. A completed `Manual request` row and both authenticated
native receipts can validate an unlabelled report for the current head. The
security row's commit token must match the current head.
Validation establishes the report's provenance. Clearing it requires a
verified combined code and security review for the current head that
completed after the manual report.

Recognise only the fixed report endings, including the observed `Breezy!`, `Swish!`,
`:rocket:` and `:+1:` variants; these endings do not replace the reviewed-commit
field, authenticated author or intact footer.
An exact historical no-issues report is not an unresolved finding, but cannot
grant current-head clearance or erase an earlier genuine finding.
Its exact current-head clearance statement `No findings for <full head sha>.`
may also qualify when any trailing text is only its known auto-appended footer
(a `View task` link and/or the About Codex in GitHub details block). Short
SHAs, other heads, extra prose, and other authors fail closed.
Its legacy activity-only summary is informational.
Security-only reports follow the trigger and pairing rules above. Explicit versioned code completion follows the native route below.
An exact informational report stays neutral after the PR head advances; its
recorded commit must remain well-formed and internally consistent, but is not
clearance for either the old or current head.
Unknown, failed or incomplete reports retain ordinary blocking classification.

The authenticated Codex connector's two fixed usage-limit notices (the credits
settings notice and usage-dashboard notice) are unavailable evidence, not
findings or clearance. Require the complete fixed text and provider links.
They never fill reviewer quorum or erase earlier substantive concerns;
appended findings and unknown variants retain blocking classification.

For legacy activity-only layouts without a `codex-review-state:v1` header,
the supported code-only or combined code/security completion summary can qualify
when the live GitHub PR-issue-body reactions API reports a thumbs-up from the exact Codex bot
identity. Bind the summary's unique commit abbreviation to current HEAD and
require its update time from one second before to three seconds after completion.
Join only a reaction created within five minutes after completion. Collect all
pages, verify repository and author identity, then re-read the head and source
inventories to reject drift. Record the summary URL, full reviewed HEAD,
completion time and reaction identity in the receipt. Neither a copied summary,
another user's thumb, a historical thumb nor a security-only result qualifies.
Later findings and all other readiness requirements remain blocking; a later
quota-only response does not cancel this independently completed code review.
In the combined layout, validate the security metadata against its security row
and repository/PR identity; only the code row supplies code-review evidence.

The `codex-review-state:v1` header may supply explicit native code completion.
Require unique JSON keys, the exact full current code head, completed status,
literal false finding flags, and the complete supported matching code row/footer.
The observed collapsed `Codex Review Summary` details wrapper is presentation
only: its exact completed label and matching closing tag may surround the same
validated content. Extra prose, malformed nesting and unknown labels still fail.
The security state may be the exact all-null shape only when no security row or
security metadata exists. A completed row with both finding flags null
cannot establish a clean result for that row. Mixed null/false, true
flags, incomplete state, enabled merge gates and conflicting identities fail.
Only explicit false flags or the complete correlated native report join can
establish no findings; null alone never does.
Absent and legacy activity-only security results limit the completion
to `clearance_scope: code_only`. It may supply code-review quorum but cannot erase
any earlier untyped Codex concern, including a security finding. Required security
checks and all other gates remain independent. The receipt records code and
security evidence separately, including when another provider blocks readiness.
For [#144](https://github.com/jscraik/dots/pull/144), the policy owner explicitly
approved counting clean code without paired receipts under these conditions.
An authenticated App summary can supply code-only quorum when the completed
code row explicitly reports both flags false, the completed security row
reports both flags null and its merge gate is disabled. Require both rows
on the current head, consistent App and PR identity, distinct completion times,
valid publication timing and no other comments created or updated within
three seconds of either completion. Record security as unknown. Preserve prior
concerns and independent security requirements.
Verify authenticated service identity, same-PR URL, timestamps and an unchanged
live inventory snapshot. Later security or metadata updates do not move the code
completion time; later findings still block. No optional reaction is required
for this explicit state.
A combined summary with both finding fields null in either completed row may
qualify for combined clearance only when two exact, unedited native reports independently corroborate
the code and security results. Any other completed row must have both flags
explicitly false or both null. A code-only summary needs explicit false flags.
Require one report of each kind from the same authenticated Codex GitHub App and
bot, on the exact PR, with unambiguous reviewed commits resolving to the current
full head. Bind each report's creation time within three seconds of its matching
completed row. Code and security may finish in either order with distinct
timestamps. Require the summary to exist by the earlier completion and to
update from one second before to three seconds after the later completion.
Re-read the complete hosted inventory before accepting the join.
Count every other comment whose creation or update falls in either completion
window before filtering identity, receipt content or edit status. Exclude only
the authenticated summary itself, whose update is expected in the later completion
window. Unknown or inconsistent timestamps and ambiguous windows fail closed.
An unrelated coincident comment can therefore prevent the join. Verify GitHub's GraphQL
edit history for both exact receipt nodes and re-read it after the REST inventory
snapshot: their bodies, URLs and timestamps must match, `lastEditedAt` must be
null, `includesCreatedEdit` false and the edit count zero. The joined code receipt
is retained as source evidence. The receipt records the code and security
completion times and uses the earlier time to evaluate later and same-second
findings for the combined result.
Missing, edited, duplicated, stale, inconsistent or finding-bearing reports
remain blocking; null fields alone never establish a clean result.
Security-only evidence cannot independently fill the code-review quorum.
A standalone code receipt cannot resolve an unknown security result in a
combined summary. Keep the original concern until combined evidence qualifies.
When the code row names the current commit and the completed security row
names another commit, report the mismatch and any unset flags together.
Request current security evidence through an authorised route. Neither the
diagnostic nor a repeated code-only review changes the security decision.
A later qualifying combined review with current security evidence can clear the hold.

For a CodeRabbit summary that retains its separate review status, accept a
single compact or full checks refresh only when the authenticated original passes,
existing rows and explanations remain intact, and new rows are literal passes.
Keep the original review time. A new warning in an older comment can support
reinspection only when the bot edit history and one matching native check
bind the warning to the requested review. The request must precede the run.
Neither an edit timestamp nor a removed warning can establish that sequence.

A verified CodeRabbit automatic summary is also eligible under the native
completion contract in Git/release governance. Generic chat remains informational.
Neither provider completion skips later-finding, thread, CI or quorum guards.

The exact native separate recent-status wrapper, 12px/16px review icons and
Organization UI configuration without repository YAML are supported metadata
variants. CHILL/Essentials labels describe configuration, not clearance.
Repository UI inheriting Organization UI is also supported. Exact automatic
approval-policy metadata is informational, never approval-origin evidence or a
clearance verdict. A contiguous immutable-history refresh can change only that
validated block; all review-business text remains byte-identical and the
original completion time remains the clearance boundary. Unknown additional
comments, changed risk/context/check explanations and partial histories still
block. A pending UI record with an unavailable commit requires the independently
authenticated official App check's exact PR/head/base binding.
The provider's exact approval-policy slot may insert one blank line on each side
after `review_info_content`. Remove only that complete validated slot and restore
its single separator newline; do not normalise whitespace elsewhere. Unknown
padding, placement or surrounding prose remains blocked. Publication may join a
successful native check within five seconds of any contiguous, authenticated
terminal revision whose review-business bytes remain identical after that exact
metadata removal. Count all candidate checks across all such windows before
filtering state, App identity or URL; one record in overlapping windows counts
once, but two records remain ambiguous. Preserve the original terminal completion
as the finding-clearance boundary even when a later metadata edit corroborates
publication. Record that publication edit and timestamp separately in the evidence.
Same-second and intervening findings therefore remain outstanding. This does not
widen the five-second window or admit changed review content or incomplete runs.
Scope-less Explain Change navigation is presentation only: derive its scoped
destination from the sole temporal official App check and require that check's
output link to agree. Count temporal candidates before URL filtering; duplicate,
unknown or malformed URL parameters remain blocking. A declared navigation scope
must still match exactly. A context-timeout section may list one to 100 unique
plain-text GitHub Check names, with an exact matching count and no added prose,
markup or duplicate section. Retain the raw section as unavailable supplemental
CI context; it proves neither inspection of that context nor successful CI.
Completion still requires the independently authenticated successful CodeRabbit
check and every completed inspection phase. The separate current-head CI gate
still rejects failed, pending or missing check evidence. A review can finish
before CI context becomes available; do not mistake that for a failed code
inspection or use it to waive CI. See the provider's
[GitHub Checks contract](https://docs.coderabbit.ai/tools/github-checks).
When that App check has an explicitly empty PR association list, read all
pages of GitHub's [pull requests associated with the exact commit](https://docs.github.com/en/rest/commits/commits#list-pull-requests-associated-with-a-commit).
Require exactly one entry with this PR's URLs and number, exact head and base
SHAs, and the same repository on both sides. The reviewed range must start
at this PR's base commit and the App check's scoped URL must still identify
this PR. Record which source supplied the association and re-read the
inventory with the check and immutable history before accepting it. Missing,
conflicting, ambiguous or changed evidence fails closed.
Repository identity still comes from the authenticated same-PR source and all
range, coverage, run identity, status and snapshot checks remain required.
CodeRabbit can compact its comment after posting a full review, dropping the
trailing run metadata and briefly displaying the exact one-thread approval
notice. Recover coverage only from an authenticated complete earlier revision.
The compact revisions must preserve the full review's visible content and
top-level verdict byte for byte, apart from LF/CRLF differences, trailing
whitespace and the exact same-PR, same-head notice. Count the first compact
publication in the native check join only when it follows the full review within
five seconds. Later display edits cannot move the completion boundary or hide
changed content.
For a full review without a separate top-level verdict, allow one later
authenticated CodeRabbit edit that removes the recent review block and
adds passing pre-merge checks to a single original review. Require all
original rows, unchanged details, identical surrounding text after LF/CRLF
normalisation and successful parsing with both tables. Only `Passed.` and
`Validation passed.` qualify as explanations for added rows. Other prose needs
separate evidence.
Reject unclassified findings. Only the full review supplies the verdict and
native check timing. Retain both source bodies. The Dots #67 dependency note
qualifies as informational only for its inspected head, selected file, and exact
text digest. GitHub's formal decision and unresolved threads remain independent
requirements.
For the linked Minimal risk badge, require matching repository, PR, full head,
run and navigation scope in the badge and target. Default-branch configuration
must identify the PR base on main, with the complete reviewed range and
matching pending configuration. Preserve the original bodies for comparison.
The inspected Dots #139 comment refuting the quoted-warning allegation is
informational only for its exact digest, selected file, PR and reviewed head.
The exact automatic-review scheduling notice may remain after a completed manual
review. Its complete fixed text must name this full head and contain two distinct,
unchecked UUID controls. Retain it in the raw evidence; it supplies no completion
or verdict. Pending, failed or missing native full-run evidence still blocks.
The exact unchecked `harness docs parity` custom finishing-touch control is also
presentation only. Unknown controls, checked controls and additional prose block.
The exact `utg-output-choice-group-unknown_comment_id` placeholder is accepted
only on the same unchecked UUID-bound unit-test options as a numeric group ID.
It supplies no review coverage or execution authority. A finite LanguageTool
context variant is also supported: only `jscraik/rSearch` head
`4d940dd7d9d74459cbea0da683814fe218330e21`, `docs/robin-review.md`, range `~20-~20`,
the `THE_CC` missing-noun note and its intact environment-variable excerpt.
Source inspection identifies that note as a false positive: the inline variable
identifiers precede the noun phrase `Actions secrets`. Require the file in the
complete selected-file inventory and retain the full raw note. Changed text,
paths, ranges, extra notes or unknown diagnostics remain blocking. This exception
grants no completion, timestamp or current-head coverage. It is an immutable
source-specific disposition, not permission to ignore the same text on later
heads or in another repository.
One inspected affirmative Additional comment is supported as a finite literal
layout, not a free-form sentiment classifier: `tests/ci-policy.test.ts: 1`, range
`88-89`, the Data Integrity & Integration heading, and the complete paragraph
confirming the GitHub Actions identity assertion while correcting the claim that
the validator rejects CircleCI or Semgrep Cloud. Require its intact provider
comment marker, count of one, and this file in the full selected-file inventory.
Any changed paragraph, extra comment, different path or unknown content blocks.
This paragraph is retained informational evidence; it cannot supply a verdict,
erase another finding, replace current-head coverage, or alter completion time.
Authenticated App identity, successful inspection phases, immutable history and
all existing CI, thread and reviewer-quorum requirements remain mandatory.
Unknown walkthrough, pre-merge, context and merge-risk prose remains blocking.

<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:a494ec262a13d508d4dffb2b4fa7564a810c7c727cdebfc0db5b030f4ca7ec3a -->

For reinspection only, a compact CodeRabbit edit that changes a passing check
explanation can identify an outstanding concern. Use the nearest preceding
full report in strictly ordered edit history, without crossing a pending run.
Any intervening edits must be unchanged compact publications of that report.
Require the same check names, PR, scope and head, authenticated editor history,
the bound pending run and the original successful check. Use the original run
start for request ordering. The latest bot edit may precede the matching REST
and GraphQL update by one second. This exception supplies no clearance.
Changed explanations still require independent review.

<!-- /coderabbit-ai-generated:v1 -->

For reinspection, the native check may also match the first authenticated,
unchanged compact publication when it follows the full report within five
seconds. Both publication windows count when rejecting competing checks.
An authenticated unchanged compact summary follows ordinary request chronology
and still requires evidence that the selected concern remains outstanding.

An earlier draft or on-demand review checkbox click carries no review authority.
Require the PR author, a single unchecked-to-checked request transition between
bot revisions and identical surrounding text after CRLF normalisation. Require
the on-demand control to name the current head. Only bot revisions can supply
the pending run, completion or subsequent refresh. A standalone Verify invitation
immediately before the recent review is display text only.

One quoted governance/review rate-limit diagnostic may remain in a completed
review. Require the exact annotations link for this repository and the same
check ID, publisher, name and head in the current inventory with a completed
success. Missing or duplicate records, other failures and extra text block.
The inspected receipt-policy explanation is informational only for the exact
repository, PR, head, selected configuration file and full note pinned by the
parser. Preserve the original report and enforce every native evidence check.

A second finite assertion group is bound only to `jscraik/dots` head
`0246dcea7306d2fc88e064a6131edce786370353`: exactly three Additional comments,
the two literal LGTM records for `tests/policy_fixture.py` and
`tests/test_governance_port.py`, and the intact `tests/test_policy_projection.py`
explanation of the notifier runtime-validator stub. Require every selected file,
range, heading and provider marker. Changed text, duplicates, unknown comments
or another head remain blocking. This informational group supplies no clearance
without the existing authenticated completion, history, CI and quorum joins.
Diagnostics identify source URLs, body digests and unclassified sections without
qualifying them. Adjudication uses qualifying formal evidence, or the existing
authenticated `pr-repair-endorsement/v1` contract only where the owning repository
supports its protected CI route. Configs-only CI support does not authorise use in
SDK repositories. A local note,
digest or repeated status request cannot substitute for independent endorsement.

The observed Tessl project-preflight approval can qualify on the current head
when its complete review envelope matches and the same authenticated successful
Tessl check names the exact formal review ID, reports approval and includes
zero annotations and no additional check text. The approved narrative is
specific to this observed variant. Other narratives remain unclassified.
An incremental approval cannot clear earlier findings or replace a required
independent bot reviewer.

An approved or dismissed Tessl review from a previous full commit SHA is
neutral when its authenticated author and complete known zero-finding envelope
match. A historical project-preflight review also requires its exact successful
native check on the recorded commit, including the review ID, zero annotations
and no additional check text. Missing or contradictory check evidence blocks.
The known name-mismatch recovery narrative is supported for historical
classification only.
Unknown narrative, contradictory counters, malformed run
identity and findings remain blocking. Neither dismissal nor zero counters alone
prove a clean review. Historical neutrality never provides current-head review
coverage, quorum or clearance of an earlier finding.

### Two-stage defaults publication

For the default configuration, CodeRabbit can publish the file review first and
add its minimal-risk panel within five seconds. Require a single authenticated
pending run followed immediately by these two distinct revisions. Reconstruct
the original byte for byte by removing only the validated panel and its link.
Require matching run configuration, scope, PR, base, head and all changed paths.
The observed dependency schedule and whitespace walkthrough is informational.
Accept only its complete recognised wording and unchecked controls. Reject
additional prose, changed coverage and missing or duplicate fields.

Match exactly one native check across the two publication windows. Keep the
first verdict time for subsequent findings. The risk addition can corroborate
publication but cannot move the clearance boundary. Keep the full report,
history identifiers and existing independent review and check requirements.

## Optional Cubic notices and partial CodeRabbit coverage

A single optional Cubic check that explicitly skipped review after a branch
rewrite earns no review credit. Only separate the exact neutral notice when
GitHub confirms the app, repository, PR, base, head, times, empty annotations
and matching rollup. Required checks, ambiguous attempts and other results
keep their existing gates.

CodeRabbit's path filter exclusion flag identifies partial coverage. Check
excluded files and obtain full independent review on the same head. A clean
summary about selected files cannot clear the full dependency change.
