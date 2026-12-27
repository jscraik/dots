"""Exercise the non-activating machine evidence migration on disposable inputs."""

import importlib.util
import json
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/migrate-machine-review.py"
SPEC = importlib.util.spec_from_file_location("machine_review", SCRIPT)
assert SPEC and SPEC.loader
review = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(review)


class MachineReviewTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.home = Path(root.name).resolve()
        (self.home / ".codex").mkdir()
        (self.home / "project").mkdir()
        self.api = review.installer()
        self.base = {"projects": {}, "hooks": {}, "permissions": {}}
        self.text = self.config()

    def config(self):
        return f"""[hooks]
[permissions]
[projects."{self.home}"]
trust_level = "trusted"
[projects."{self.home}/project"]
trust_level = "trusted"
[desktop]
selected-avatar-id = "test"
"""

    def seal_package(self, state, before, policy):
        payload = state / "payload"
        codex = payload / "codex"
        codex.mkdir(parents=True)
        if policy:
            path = payload / self.api.MACHINE_POLICY
            path.write_text(json.dumps(policy))
            path.chmod(0o444)
        files = self.api.SCOPE.fingerprint(payload)
        digest = self.api.SCOPE.identity(files)
        marker = dict(schema_version=2, mode="machine", home=str(self.home), state_dir=str(state),
                      files=files, package_digest=digest, retained=[], before=before, session_evidence_root=None)
        path = codex / ".deployment.json"
        path.write_text(json.dumps(marker))
        path.chmod(0o444)
        for folder in (codex, payload):
            self.addCleanup(folder.chmod, 0o700)
            folder.chmod(0o555)
        return digest

    def generation(self, state, before, policy=None):
        digest = self.seal_package(state, before, policy)
        ref = json.dumps({"state_dir": str(state)}).encode()
        expected = {
            key: dict(kind="file", sha256=review.sha(raw), size=len(raw))
            for key, raw in ((".dots-package.json", ref), ("config.toml", self.baseline))
        }
        plan = dict(schema_version=1, home=str(self.home), package_digest=digest,
                    before=before, expected=expected)
        raw = json.dumps(plan).encode()
        (state / "plan.json").write_bytes(raw)
        (state / "result.json").write_text(json.dumps(dict(status="applied", after=expected)))
        return ref, review.sha(raw), expected

    def migration_inputs(self, extra=b""):
        self.baseline = b"[projects]\n[permissions]\n[hooks]\n" + extra
        absent = {key: {"kind": "absent"} for key in (".dots-package.json", "config.toml")}
        ref, plan, before = self.generation(self.home / "prior", absent)
        predecessor = dict(reference_sha256=review.sha(ref), plan_sha256=plan)
        proof = dict(**predecessor, studio={}, observed_config_sha256=review.sha(self.baseline),
                     bindings_sha256=review.sha(b"{}"), baseline_config=self.baseline.decode(),
                     additional_projects=[], source_revision="a" * 40)
        (self.home / "bindings").write_bytes(b"{}")
        (self.home / "consent").write_text(json.dumps(proof))
        state = self.home / "current"
        (state / "backups").mkdir(parents=True)
        (state / "backups/.dots-package.json").write_bytes(ref)
        (state / "backups/config.toml").write_bytes(self.baseline)
        (state / "prepared-desktop-config.toml").write_bytes(self.baseline)
        return self.generation(state, before, dict(project_review=proof, predecessor=predecessor))

    def snapshot(self):
        return {path: path.read_bytes() if path.is_file() else None for path in self.home.rglob("*")}

    def test_cli_reviews_valid_lineage_without_writes(self):
        ref, plan, _ = self.migration_inputs()
        (self.home / ".codex/.dots-package.json").write_bytes(ref)
        (self.home / ".codex/config.toml").write_text(self.text)
        before = self.snapshot()
        args = [sys.executable, "-I", "-B", str(SCRIPT), "--home", str(self.home),
                "--bindings", str(self.home / "bindings"), "--consent", str(self.home / "consent"),
                "--marker", review.sha(ref), "--plan", plan, "--observed", review.sha(self.text.encode())]
        result = subprocess.run(args, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["status"], "review_required")
        self.assertIs(report["activation"], False)
        self.assertEqual(report["remaining_project_hashes"], [review.sha(str(self.home / "project").encode())])
        self.assertEqual(self.snapshot(), before)

    def test_missing_hooks_must_match_in_both_configurations(self):
        baseline = {k: v for k, v in self.base.items() if k != "hooks"}
        text = self.text.replace("[hooks]\n", "")
        _, paths = review.proposal(self.api, self.home, baseline, text)
        self.assertEqual(paths, [review.sha(str(self.home / "project").encode())])
        for old, new in ((baseline, self.text), (self.base, text)):
            with self.assertRaises(ValueError):
                review.proposal(self.api, self.home, old, new)

    def test_only_home_omitted(self):
        proposed, paths = review.proposal(self.api, self.home, self.base, self.text)
        self.assertEqual(paths, [review.sha(str(self.home / "project").encode())])
        self.assertEqual(len(proposed), 64)
        self.assertEqual(self.base["projects"], {})

    def runner_fixture(self):
        text = (
            self.text
            + """
[permissions.workspace-net.network.domains]
"existing.test" = "deny"
[mcp_servers.safari-mcp]
command = "/usr/bin/safaridriver"
args = ["--mcp"]
[mcp_servers.tessl-docs]
url = "https://mcp.eu.tessl.io/mcp"
disabled_tools = ["execute_write"]
"""
        )
        self.base["permissions"] = tomllib.loads(text)["permissions"]
        target = text.replace(
            f'[projects."{self.home}"]\ntrust_level = "trusted"\n', ""
        ).replace(
            '"existing.test" = "deny"',
            '''"existing.test" = "deny"
"cloud-images.ubuntu.com" = "allow"
"keyserver.ubuntu.com" = "allow"
"osv-vulnerabilities.storage.googleapis.com" = "allow"
"ports.ubuntu.com" = "allow"
"mcp.eu.tessl.io" = "allow"''',
        )
        target = target.replace(
            'args = ["--mcp"]',
            'args = ["--mcp"]\nrequired = false\nstartup_timeout_sec = 30',
        )
        rendered = review.compatibility(self.api).overlay(target, [])
        return text, review.sha(rendered.encode())

    def test_runner_successor_exact_roundtrip(self):
        text, digest = self.runner_fixture()
        for suffix in ("/other", "/mcp?extra=1", "/mcp#fragment"):
            with self.subTest(suffix=suffix), self.assertRaises(ValueError):
                review.runner_hosts(tomllib.loads(text.replace("io/mcp", "io" + suffix)))
        compat = review.compatibility(self.api)
        actual = self.api._generation.runner_target(text, self.home, compat)
        self.assertEqual(review.sha(actual.encode()), digest)
        self.check_runner_binding(text, digest)
        result, projects = review.proposal(
            self.api, self.home, self.base, text, successor=digest
        )
        self.assertEqual(result, digest)
        self.assertEqual(len(projects), 1)
        self.assertFalse((self.home / ".codex/config.toml").exists())

    def check_runner_binding(self, text, digest):
        marker = self.home / ".codex/.dots-package.json"
        marker.write_bytes(b"{}")
        paths = [self.home / str(index) for index in range(4)]
        for path in paths:
            path.mkdir()
        args = SimpleNamespace(marker=review.sha(marker.read_bytes()), bindings=marker, runner_bindings=None,
                               plan="a" * 64, observed=review.sha(text.encode()),
                               runner_successor=digest, runner_review=self.home / "review.json")
        proof = dict(reference_sha256=args.marker, plan_sha256=args.plan, bindings_sha256=args.marker,
                     observed_config_sha256=args.observed, baseline_config="[projects]\n[hooks]\n[permissions]",
                     source_revision="b" * 40, reviewed_source_tree="c" * 40,
                     additional_projects=list(map(str, paths)), runner_successor=digest,
                     studio=dict(catalogs={}, desktop_paths=[["mcp_servers", "node_repl"]],
                                 retire_legacy_notifier=False))
        baseline = tomllib.loads(proof["baseline_config"])
        args.runner_review.write_text(json.dumps(proof))
        self.assertEqual(review.reviewed_runner(self.api, self.home, baseline, args),
                         sorted(review.sha(str(p).encode()) for p in paths))
        for key in ("runner_successor", "plan_sha256", "observed_config_sha256", "bindings_sha256"):
            args.runner_review.write_text(json.dumps(proof | {key: "0" * 64}))
            with self.subTest(key=key), self.assertRaises(ValueError):
                review.reviewed_runner(self.api, self.home, baseline, args)
        args.runner_review = None
        with self.assertRaises(ValueError):
            review.reviewed_runner(self.api, self.home, baseline, args)

    def runner_cli(self):
        projects = [self.home / "project"]
        for name in ("two", "three", "four"):
            path = self.home / name
            path.mkdir()
            projects.append(path)
            self.text += f'[projects."{path}"]\ntrust_level = "trusted"\n'
        text, digest = self.runner_fixture()
        ref, plan, _ = self.migration_inputs(b'[permissions.workspace-net.network.domains]\n"existing.test" = "deny"\n')
        (self.home / ".codex/.dots-package.json").write_bytes(ref)
        (self.home / ".codex/config.toml").write_text(text)
        return self.runner_arguments(projects, text, digest, ref, plan)

    def runner_arguments(self, projects, text, digest, ref, plan):
        proposed = self.home / "proposed.json"
        live = tomllib.loads(text)
        del live["projects"][str(self.home)]
        policy = {k: live[k] for k in ("projects", "mcp_servers")}
        proposed.write_text(json.dumps({"reviewed_machine_policy": policy}))
        proof = dict(reference_sha256=review.sha(ref), plan_sha256=plan, bindings_sha256=review.sha(proposed.read_bytes()),
                     observed_config_sha256=review.sha(text.encode()), baseline_config=self.baseline.decode(),
                     source_revision="b" * 40, reviewed_source_tree="c" * 40,
                     additional_projects=list(map(str, projects)), runner_successor=digest,
                     studio=dict(catalogs={}, desktop_paths=[["mcp_servers", "node_repl"]],
                                 retire_legacy_notifier=False))
        (self.home / "review.json").write_text(json.dumps(proof))
        return [sys.executable, "-I", "-B", str(SCRIPT), "--home", str(self.home),
                "--bindings", str(self.home / "bindings"), "--consent", str(self.home / "consent"),
                "--marker", review.sha(ref), "--plan", plan, "--observed", proof["observed_config_sha256"],
                "--runner-review", str(self.home / "review.json"), "--runner-successor", digest,
                "--runner-bindings", str(proposed)]

    def test_runner_cli_binds_applied_and_proposed_inputs_separately(self):
        args = self.runner_cli()
        before = self.snapshot()
        result = subprocess.run(args, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(json.loads(result.stdout)["runner_successor_verified"])
        for option, wrong in (("--bindings", "proposed.json"), ("--runner-bindings", "bindings")):
            invalid = args.copy()
            invalid[invalid.index(option) + 1] = str(self.home / wrong)
            self.assert_blocked(invalid)
        proposed = args.index("--runner-bindings")
        self.assert_blocked(args[:proposed])
        self.assert_blocked(args[:args.index("--runner-review")] + args[proposed:])
        self.assertEqual(self.snapshot(), before)

    def assert_blocked(self, args):
        result = subprocess.run(args, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout), {"status": "blocked_validation", "activation": False})

    def test_runner_never_replaces_a_preexisting_rule(self):
        text, digest = self.runner_fixture()
        for host in (*review.RUNNER_HOSTS, review.DOCS_HOST):
            for rule in ("deny", "allow"):
                with self.subTest(host=host, rule=rule):
                    source = text.replace(
                        '"existing.test" = "deny"',
                        f'"existing.test" = "deny"\n"{host}" = "{rule}"',
                    )
                    config = tomllib.loads(source)
                    self.base["permissions"] = config["permissions"]
                    with self.assertRaises(ValueError):
                        review.runner_changes(config)
                    self.assertEqual(config, tomllib.loads(source))
                    with self.assertRaises(ValueError):
                        review.proposal(
                            self.api, self.home, self.base, source, successor=digest
                        )

    def test_runner_refuses_drift(self):
        text, digest = self.runner_fixture()
        for original, replacement in (
            ("mcp.eu.tessl.io", "mcp.eu.tessl.io.invalid"),
            ("https://", "http://"),
            ("execute_write", "different"),
            ("--mcp", "--other"),
            ("selected-avatar-id", "other"),
            ("existing.test", "cloud-images.ubuntu.com"),
            ("deny", "allow"),
        ):
            with self.subTest(original=original), self.assertRaises(ValueError):
                review.proposal(
                    self.api,
                    self.home,
                    self.base,
                    text.replace(original, replacement),
                    successor=digest,
                )

    def test_reject_unsafe_scopes_and_drift(self):
        for altered in (
            self.text.replace("/project", "/.codex"),
            self.text.replace("/project", "/missing"),
            self.text.replace("[hooks]", "[hooks]\nchanged=true"),
            self.text.replace("[permissions]", "[permissions]\nchanged=true"),
            self.text.replace("trusted", "untrusted"),
        ):
            with self.assertRaises((OSError, ValueError)):
                review.proposal(self.api, self.home, self.base, altered)

    def test_refuse_existing_home_trust(self):
        self.base["projects"][str(self.home)] = {"trust_level": "trusted"}
        with self.assertRaises(ValueError):
            review.proposal(self.api, self.home, self.base, self.text)

    def test_changed_type_does_not_preserve_approval(self):
        compat = review.compatibility(self.api)
        with self.assertRaises(ValueError):
            review.project_delta(
                compat, {"old": {"enabled": True}}, {"old": {"enabled": 1}}
            )

    def test_cli_rejects_stale_reference_without_outputting_contents(self):
        ref = self.home / ".codex/.dots-package.json"
        ref.write_text("private sentinel")
        args = [sys.executable, "-I", "-B", str(SCRIPT), "--home", str(self.home)]
        for key in ("bindings", "consent", "marker", "plan", "observed"):
            args.extend(["--" + key, "stale"])
        result = subprocess.run(args, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(
            json.loads(result.stdout),
            {"status": "blocked_validation", "activation": False},
        )
        self.assertEqual(result.stderr, "")
        self.assertEqual(ref.read_text(), "private sentinel")


if __name__ == "__main__":
    unittest.main()
