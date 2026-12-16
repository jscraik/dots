"""Exercise migrated helpers, missing-input denial and isolation with accepted tests."""

import hashlib
import io
import json
import os
import pwd
import runpy
import shlex
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from helper_fixture import HelperFixture


class HelperDependencyTests(unittest.TestCase):
    def setUp(self):
        self.fixture = HelperFixture(self)

    def test_selected_python_missing_dependencies_never_falls_through_to_path(self):
        fixture = self.fixture
        isolated = fixture.home / 'stdlib-python'
        created = subprocess.run([sys.executable, '-I', '-B', '-m', 'venv', '--without-pip', str(isolated)],
                                 env=fixture.env, cwd=fixture.repo, capture_output=True, text=True, timeout=30)
        self.assertEqual(created.returncode, 0, created.stdout + created.stderr)
        marker = fixture.home / 'fallback-shim-ran'
        for name in ('python3', 'uv'):
            (fixture.bin / name).write_text('#!/bin/sh\n/usr/bin/touch "' + str(marker) + '"\nexit 75\n')
            (fixture.bin / name).chmod(0o700)
        command = ['/bin/bash', '-p', '-c', '. "$1"; codex_select_validation_python',
                   'validation-probe', str(fixture.codex / 'scripts/codex-validation-lib.sh')]
        for selected, expected in ((str(isolated / 'bin/python'), 1), (sys.executable, 0)):
            result = subprocess.run(command, env=fixture.env | {'CODEX_VALIDATION_PYTHON': selected},
                                    cwd=fixture.repo, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
            if expected == 0:
                self.assertEqual(result.stdout.strip(), selected)
            else:
                self.assertIn('PyYAML', result.stderr)
            self.assertFalse(marker.exists())
        fixture.assert_preserved(self)

    def test_git_reported_metadata_cannot_probe_outside_the_fixture(self):
        fixture = self.fixture
        with tempfile.TemporaryDirectory(dir=Path("/tmp").resolve()) as outside:
            repository = Path(outside) / "repository"
            repository.mkdir()
            (repository / "tracked.txt").write_text("synthetic metadata fixture\n")
            for arguments in (
                ["init", "-q", str(repository)],
                ["-C", str(repository), "add", "tracked.txt"],
                [
                    "-C",
                    str(repository),
                    "-c",
                    "user.name=Fixture",
                    "-c",
                    "user.email=fixture@example.invalid",
                    "-c",
                    "commit.gpgsign=false",
                    "commit",
                    "-qm",
                    "synthetic baseline",
                ],
                [
                    "-C",
                    str(repository),
                    "worktree",
                    "add",
                    "--detach",
                    "-q",
                    str(fixture.home / "linked-worktree"),
                    "HEAD",
                ],
            ):
                subprocess.run(
                    ["git", *arguments],
                    env=fixture.env,
                    check=True,
                    text=True,
                    capture_output=True,
                    timeout=20,
                )
            result = fixture.helper(
                "git-metadata-preflight.py",
                "--repo-root",
                str(fixture.home / "linked-worktree"),
                "--json",
            )
            probes = list(Path(outside).rglob(".git-metadata-preflight.*"))
            self.assertEqual(
                probes,
                [],
                "Git-reported paths must be admitted before creating any probe",
            )
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("disposable home", result.stdout + result.stderr)
            self.assertEqual(
                (repository / "tracked.txt").read_text(), "synthetic metadata fixture\n"
            )
        fixture.assert_preserved(self)

    def test_hosted_helpers_reject_inherited_auth_before_calling_the_cli(self):
        fixture = self.fixture
        marker = fixture.home / "gh-called.txt"
        fake_gh = fixture.bin / "gh"
        fake_gh.write_text('#!/bin/sh\nprintf called >> "$DOTS_GH_CALL_LOG"\nexit 1\n')
        fake_gh.chmod(0o755)
        recording = {"DOTS_GH_CALL_LOG": str(marker)}
        result = fixture.helper("check-branch-pr-truth.py", extra_env=recording)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(
            marker.exists(),
            "The recording fixture CLI must be reachable for the valid control",
        )
        scope = fixture.home / "scope.txt"
        scope.write_text("README.md\n")
        with tempfile.TemporaryDirectory(dir=Path("/tmp").resolve()) as outside:
            for script, arguments, extra in (
                ("check-branch-pr-truth.py", [], {"GH_CONFIG_DIR": outside}),
                (
                    "check-branch-pr-truth.py",
                    [],
                    {"GH_ENTERPRISE_TOKEN": "synthetic-denial-probe"},
                ),
                (
                    "check-branch-pr-truth.py",
                    [],
                    {"GITHUB_ENTERPRISE_TOKEN": "synthetic-denial-probe"},
                ),
                (
                    "pr-readiness.py",
                    ["--phase", "create", "--scope-file", str(scope)],
                    {"GH_TOKEN": "synthetic-denial-probe"},
                ),
            ):
                with self.subTest(script=script, extra=tuple(extra)):
                    marker.unlink(missing_ok=True)
                    result = fixture.helper(
                        script, *arguments, extra_env=recording | extra
                    )
                    self.assertFalse(
                        marker.exists(), "Inherited authentication reached a hosted CLI"
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertRegex(
                        result.stdout + result.stderr, "credentials|disposable home"
                    )
        fixture.assert_preserved(self)

    def test_pure_validator_and_report_entrypoints(self):
        fixture = self.fixture
        for name, arguments in (
            ("workflow-closeout.py", ["--validate-sample"]),
            ("check-evidence-freshness.py", ["--self-test"]),
            ("select-validation-for-changes.py", ["--self-test", "--json"]),
            ("validate-agent-governance.py", []),
            ("validate-agent-artifacts.py", []),
            ("validate-auto-review-scope.sh", []),
        ):
            with self.subTest(name=name):
                result = fixture.helper(name, *arguments)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        fixture.assert_preserved(self)

    def test_plan_graph_checks_dependencies_deeper_than_python_recursion(self):
        path = self.fixture.home / "deep-plan.md"
        tasks = [f"  - {{id: T{index:04d}, depends_on: [T{index + 1:04d}]}}"
                 for index in range(1500)]
        start = "```yaml\ntasks:\n" + "\n".join(tasks) + "\n"
        path.write_text(start + "  - {id: T1500, depends_on: []}\n```\n")
        acyclic = self.fixture.helper("plan-graph-lint.py", str(path))
        self.assertEqual(acyclic.returncode, 0, acyclic.stderr)
        path.write_text(start + "  - {id: T1500, depends_on: [T0000]}\n```\n")
        cyclic = self.fixture.helper("plan-graph-lint.py", str(path))
        self.assertEqual(cyclic.returncode, 2, cyclic.stderr)
        self.assertIn("dependency cycle detected: T0000 -> T0001", cyclic.stderr)
        self.assertIn("T1499 -> T1500 -> T0000.", cyclic.stderr)
        self.fixture.assert_preserved(self)

    def test_github_auth_store_symlinks_cannot_reconnect_outside_credentials(self):
        fixture = self.fixture
        marker = fixture.home / "gh-auth-store-called.txt"
        fake_gh = fixture.bin / "gh"
        fake_gh.write_text('#!/bin/sh\nprintf called >> "$DOTS_GH_CALL_LOG"\nexit 1\n')
        fake_gh.chmod(0o755)
        inside = fixture.home / "synthetic-gh-config"
        inside.mkdir()
        default = fixture.home / ".config/gh"
        default.parent.mkdir(exist_ok=True)
        recording = {"DOTS_GH_CALL_LOG": str(marker)}
        result = fixture.helper(
            "check-branch-pr-truth.py",
            extra_env=recording | {"GH_CONFIG_DIR": str(inside)},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(marker.exists())
        with tempfile.TemporaryDirectory(dir=Path("/tmp").resolve()) as outside:
            store = Path(outside)
            secret = store / "hosts.yml"
            secret.write_text("synthetic outside auth-store sentinel\n")
            (inside / "hosts.yml").symlink_to(secret)
            default.symlink_to(store, target_is_directory=True)
            alias = fixture.home / "internal-gh-alias"
            alias.symlink_to(inside, target_is_directory=True)
            for extra in (
                {"GH_CONFIG_DIR": str(inside)},
                {"GH_CONFIG_DIR": "", "XDG_CONFIG_HOME": ""},
                {"GH_CONFIG_DIR": str(alias)},
            ):
                with self.subTest(extra=extra):
                    marker.unlink(missing_ok=True)
                    result = fixture.helper(
                        "check-branch-pr-truth.py", extra_env=recording | extra
                    )
                    self.assertFalse(
                        marker.exists(), "Auth-store redirection reached a hosted CLI"
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("disposable home", result.stdout + result.stderr)
                    self.assertEqual(
                        secret.read_text(), "synthetic outside auth-store sentinel\n"
                    )
        fixture.assert_preserved(self)

    def test_auth_provider_paths_are_confined_without_executing_a_provider(self):
        fixture = self.fixture
        provider = fixture.home / "synthetic-provider"
        provider.write_text("synthetic provider; never executed\n")
        result = fixture.helper(
            "admit-hook-fixture.py", "--provider-path", str(provider)
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        with tempfile.TemporaryDirectory(dir=Path("/tmp").resolve()) as outside:
            other = Path(outside) / "synthetic-provider"
            other.write_text("outside synthetic provider; never executed\n")
            result = fixture.helper(
                "admit-hook-fixture.py", "--provider-path", str(other)
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("disposable home", result.stderr)
            self.assertEqual(
                other.read_text(), "outside synthetic provider; never executed\n"
            )
        fixture.assert_preserved(self)

    def test_resource_escape_and_missing_dependencies_never_clear(self):
        fixture = self.fixture
        with tempfile.TemporaryDirectory(dir=Path("/tmp").resolve()) as other:
            sentinel = Path(other) / "outside.json"
            sentinel.write_text('{"synthetic":true}')
            result = fixture.helper("check-evidence-freshness.py", str(sentinel))
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(sentinel.read_text(), '{"synthetic":true}')
        result = fixture.helper(
            "validate-agent-governance.py", "--root", str(fixture.home / "missing")
        )
        self.assertNotEqual(result.returncode, 0)
        fixture.assert_preserved(self)

    def test_typed_receipt_paths_are_confined_without_a_field_name_allowlist(self):
        fixture = self.fixture
        with tempfile.TemporaryDirectory(dir=Path("/tmp").resolve()) as outside:
            receipt = Path(outside) / "receipt.json"
            receipt.write_text('{"synthetic":true}')
            result = fixture.helper(
                "pr-review-request.py",
                "--repo",
                "fixture/project",
                "--pr",
                "7",
                "--reviewer",
                "codex",
                "--receipt",
                str(receipt),
                "--dry-run",
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Path must remain within the disposable home", result.stderr)
            self.assertEqual(receipt.read_text(), '{"synthetic":true}')
            code = (
                "import argparse,sys; from pathlib import Path; "
                "from helper_fixture_scope import admit_file; "
                "admit_file(sys.argv[1], argparse.Namespace(future_path=Path(sys.argv[2]))); "
                'print("admitted")'
            )
            for path, accepted in (
                (fixture.home / "local.json", True),
                (receipt, False),
            ):
                result = subprocess.run(
                    [
                        fixture.env["CODEX_VALIDATION_PYTHON"],
                        "-B",
                        "-c",
                        code,
                        str(fixture.codex / "scripts/pr-review-request.py"),
                        str(path),
                    ],
                    cwd=fixture.repo,
                    env=fixture.env,
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                self.assertEqual(
                    result.returncode == 0, accepted, result.stdout + result.stderr
                )
                self.assertEqual("admitted" in result.stdout, accepted)
        fixture.assert_preserved(self)

    def test_local_git_metadata_core_preserves_locks_and_ignores_external_adapters(
        self,
    ):
        fixture = self.fixture
        result = fixture.helper(
            "git-metadata-preflight.py",
            "--repo-root",
            str(fixture.repo),
            "--json",
            extra_env={"GIT_METADATA_PREFLIGHT_SHARED": "/outside/never-selected.py"},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        lock = fixture.repo / ".git/index.lock"
        lock.write_bytes(b"synthetic caller-owned lock")
        result = fixture.helper(
            "git-metadata-preflight.py", "--repo-root", str(fixture.repo), "--json"
        )
        self.assertEqual(result.returncode, 78, result.stdout + result.stderr)
        self.assertEqual(lock.read_bytes(), b"synthetic caller-owned lock")
        fixture.assert_preserved(self)

    def test_nested_homes_require_an_owned_root_and_confined_overrides(self):
        fixture = self.fixture
        child = fixture.home / "nested-home"
        child.mkdir()
        result = fixture.helper(
            "check-evidence-freshness.py", "--self-test", extra_env={"HOME": str(child)}
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        alias = fixture.home / "root-alias"
        alias.symlink_to(fixture.home, target_is_directory=True)
        invalid = (
            {
                "HOME": str(Path("/tmp").resolve()),
                "DOTS_TEST_HOME": str(Path("/tmp").resolve()),
                "DOTS_FIXTURE_ROOT": str(Path("/tmp").resolve()),
            },
            {"HOME": pwd.getpwuid(os.getuid()).pw_dir},
            {"DOTS_TEST_HOME": str(alias), "DOTS_FIXTURE_ROOT": str(alias)},
            {"CODEX_SOURCE_SCHEMA_PATH": "/outside/schema.json"},
        )
        try:
            for extra in invalid:
                with self.subTest(extra=extra):
                    result = fixture.helper(
                        "check-evidence-freshness.py", "--self-test", extra_env=extra
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertNotIn('"status": "pass"', result.stdout)
        finally:
            alias.unlink()
        fixture.assert_preserved(self)

    def test_real_credentials_and_remote_telemetry_are_rejected_before_actions(self):
        fixture = self.fixture
        result = fixture.helper(
            "check-evidence-freshness.py",
            "--self-test",
            extra_env={"GH_TOKEN": "synthetic-denial-probe"},
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("credentials", result.stderr)
        for extra, accepted in (
            ({"OTEL_EXPORTER_OTLP_ENDPOINT": "http://127.0.0.1:1"}, False),
            (
                {
                    "DOTS_LEGACY_HOOK_PROBES": "1",
                    "OTEL_EXPORTER_OTLP_ENDPOINT": "http://127.0.0.1:1",
                },
                True,
            ),
            (
                {
                    "DOTS_LEGACY_HOOK_PROBES": "1",
                    "OTEL_EXPORTER_OTLP_ENDPOINT": "https://example.invalid",
                },
                False,
            ),
        ):
            with self.subTest(extra=extra):
                result = fixture.helper("admit-hook-fixture.py", "{}", extra_env=extra)
                self.assertEqual(
                    result.returncode == 0, accepted, result.stdout + result.stderr
                )
        fixture.assert_preserved(self)

    def test_aggregate_rejects_missing_migrated_helpers_before_skipping(self):
        fixture = self.fixture
        result = fixture.helper(
            "helper_fixture_scope.py", "--verify-bundle", str(fixture.codex)
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        (fixture.codex / "scripts/workflow-closeout.py").unlink()
        result = fixture.helper("verify-work.sh", "--fast")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            "Missing migrated helper dependency: codex/scripts/workflow-closeout.py",
            result.stderr,
        )
        self.assertNotIn("passed:", result.stdout)
        fixture.assert_preserved(self)

    def test_pinned_python_route_runs_and_unavailable_bootstrap_never_runs_payload(
        self,
    ):
        fixture = self.fixture
        marker = fixture.home / "python-payload.txt"
        arguments = (
            "-c",
            'from pathlib import Path; import sys; Path(sys.argv[1]).write_text("validated")',
            str(marker),
        )
        result = fixture.helper("codex-validation-python-uv.sh", *arguments)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(marker.read_text(), "validated")
        marker.unlink()
        result = fixture.helper(
            "codex-validation-python-uv.sh",
            *arguments,
            extra_env={
                "CODEX_VALIDATION_PYTHON": "/usr/bin/false",
                "CODEX_VALIDATION_UV_PYTHON": str(fixture.home / "missing-python"),
                "UV_OFFLINE": "1",
                "UV_PYTHON_DOWNLOADS": "never",
            },
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("dependency bootstrap failed", result.stderr)
        self.assertFalse(marker.exists())
        fixture.assert_preserved(self)

    def test_core_view_uses_validated_full_manifest_and_rejects_unknown_commands(self):
        fixture = self.fixture
        source = fixture.codex / "hooks/hooks.json"
        result = fixture.helper("core-hook-fixture-manifest.py", str(source))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        view = json.loads(result.stdout)
        self.assertEqual(len(view["hooks"]), 10)
        self.assertFalse(
            any(
                "braid" in hook["command"]
                for groups in view["hooks"].values()
                for group in groups
                for hook in group["hooks"]
            )
        )
        payload = json.loads(source.read_text())
        payload["hooks"]["Stop"][0]["hooks"][0]["command"] += " --unexpected"
        source.write_text(json.dumps(payload))
        result = fixture.helper("core-hook-fixture-manifest.py", str(source))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Complete hook manifest validation failed", result.stderr)
        fixture.assert_preserved(self)

    def test_core_capture_rejects_invalid_sources_and_bounds_growth(self):
        fixture = self.fixture
        environment = mock.patch.dict(os.environ, fixture.env)
        environment.start()
        self.addCleanup(environment.stop)
        with mock.patch.object(
            sys, "path", [str(fixture.codex / "scripts"), *sys.path]
        ):
            adapter = runpy.run_path(str(fixture.codex / "scripts/core-hook-fixture-manifest.py"))
        capture = adapter["capture_artifact"]
        publisher = adapter["publisher"]
        raw = b"synthetic executable"
        digest = hashlib.sha256(raw).hexdigest()
        artifact = fixture.home / ("braid-" + digest) / "braid"
        artifact.parent.mkdir()
        artifact.write_bytes(raw)
        artifact.chmod(0o500)
        target = fixture.home / "capture" / "braid"
        capture(artifact, target)
        publisher.validate_braid_copy(target, digest)
        target.unlink()
        target.parent.rmdir()
        for kind in ("symlink", "hardlink", "oversize", "growth"):
            with self.subTest(kind=kind):
                if kind == "symlink":
                    saved = artifact.with_name("saved")
                    artifact.rename(saved)
                    artifact.symlink_to(saved)
                    context = mock.patch.object(publisher, "MAX_BRAID_BYTES", 32)
                elif kind == "hardlink":
                    os.link(artifact, artifact.with_name("alias"))
                    context = mock.patch.object(publisher, "MAX_BRAID_BYTES", 32)
                elif kind == "oversize":
                    context = mock.patch.object(publisher, "MAX_BRAID_BYTES", len(raw) - 1)
                else:
                    # Grow only the capture read after source validation succeeds.
                    original_validate = publisher.validate_braid_copy
                    def validate_then_grow(*args, original_validate=original_validate):
                        original_validate(*args)
                        artifact.chmod(0o700)
                        artifact.write_bytes(b"x" * 33)
                        artifact.chmod(0o500)
                    context = mock.patch.object(publisher, "validate_braid_copy", validate_then_grow)
                with context, self.assertRaises((OSError, ValueError)):
                    capture(artifact, target)
                self.assertFalse(target.parent.exists())
                if kind == "symlink":
                    artifact.unlink()
                    saved.rename(artifact)
                elif kind == "hardlink":
                    artifact.with_name("alias").unlink()
        # Simulate a source growing after fstat: the bounded read must fail
        # before creating a destination, even if its metadata appears stable.
        artifact.chmod(0o700)
        artifact.write_bytes(raw)
        artifact.chmod(0o500)
        with mock.patch.object(publisher, "MAX_BRAID_BYTES", 32):
            original_fdopen = os.fdopen
            calls = 0
            def growing_stream(*args, **kwargs):
                nonlocal calls
                calls += 1
                if calls == 1:
                    return original_fdopen(*args, **kwargs)
                return io.BytesIO(b"x" * 33)
            with mock.patch.object(os, "fdopen", growing_stream), self.assertRaises(ValueError):
                capture(artifact, target)
        self.assertFalse(target.parent.exists())
        fixture.assert_preserved(self)

    def test_auth_helpers_work_with_isolated_system_python_without_source_shadowing(
        self,
    ):
        fixture = self.fixture
        # A mutable sibling must never replace the standard-library parser in
        # the auth wrapper's existing system-Python -I -S route.
        (fixture.codex / "scripts/argparse.py").write_text(
            'raise AssertionError("source-directory module must not be imported")\n'
        )
        fifo = fixture.runtime / ".env"
        os.mkfifo(fifo, 0o600)
        config = fixture.home / "auth-routing.toml"
        config.write_text(
            '[shell_environment_policy.set]\nCODEX_AUTH_ENVIRONMENT_ID = "synthetic-environment"\n'
        )
        for name, arguments, output in (
            ("validate-auth-env-mount.py", ["--path", str(fifo)], ""),
            (
                "read-runtime-auth-environment.py",
                ["--config", str(config)],
                "synthetic-environment\n",
            ),
        ):
            with self.subTest(name=name):
                result = subprocess.run(
                    [
                        "/usr/bin/python3",
                        "-I",
                        "-S",
                        str(fixture.codex / "scripts" / name),
                        *arguments,
                    ],
                    cwd=fixture.repo,
                    env=fixture.env,
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(result.stdout, output)
        fixture.assert_preserved(self)

    def test_nested_runtime_snapshot_uses_the_real_generated_policy_projector(self):
        fixture = self.fixture
        fixture.prepare_governance_inputs()
        nested_home = fixture.home / "nested-canonical-home"
        destination = nested_home / "dev/dots"
        code = (
            "from pathlib import Path; import sys; "
            "from codex.scripts.tests.runtime_config_fixture import create_runtime_checkout; "
            "create_runtime_checkout(Path(sys.argv[1]), Path(sys.argv[2]))"
        )
        result = subprocess.run(
            [
                fixture.env["CODEX_VALIDATION_PYTHON"],
                "-B",
                "-c",
                code,
                str(destination),
                str(fixture.repo),
            ],
            cwd=fixture.repo,
            env=fixture.env,
            text=True,
            capture_output=True,
            timeout=75,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        runtime = nested_home / ".codex"
        self.assertEqual(
            (runtime / "config.toml").read_bytes(),
            (destination / "codex/config.toml").read_bytes(),
        )
        projects = tomllib.loads((destination / "codex/config.toml").read_text())[
            "projects"
        ]
        self.assertTrue(projects)
        for project in projects:
            path = Path(project)
            self.assertTrue(path.is_dir(), f"fixture project is missing: {path}")
            self.assertTrue(path.resolve().is_relative_to(nested_home.resolve()))
        self.assertFalse((runtime / "hooks.json").is_symlink())
        self.assertEqual((runtime / "scripts").resolve(), destination / "codex/scripts")
        fixture.assert_preserved(self)

    def test_nested_runtime_snapshot_rejects_project_symlink_escape(self):
        fixture = self.fixture
        fixture.prepare_governance_inputs()
        with tempfile.TemporaryDirectory(dir=Path("/tmp").resolve()) as outside:
            nested_home = fixture.home / "nested-untrusted-home"
            nested_home.mkdir()
            (nested_home / "escape").symlink_to(outside, target_is_directory=True)
            config = fixture.codex / "config.toml"
            injected = fixture.home / "escape" / "must-not-be-created"
            config.write_text(
                config.read_text()
                + "\n[projects."
                + json.dumps(str(injected))
                + ']\ntrust_level = "trusted"\n'
            )
            code = (
                "from pathlib import Path; import sys; "
                "from codex.scripts.tests.runtime_config_fixture import create_runtime_checkout; "
                "create_runtime_checkout(Path(sys.argv[1]), Path(sys.argv[2]))"
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-c",
                    code,
                    str(nested_home / "dev/dots"),
                    str(fixture.repo),
                ],
                cwd=fixture.repo,
                env=fixture.env,
                text=True,
                capture_output=True,
                timeout=75,
                check=False,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(
                "Nested fixture project leaves its disposable HOME", result.stderr
            )
            self.assertFalse((Path(outside) / "must-not-be-created").exists())
        fixture.assert_preserved(self)

    def test_allowed_project_audit_preserves_valid_config_and_import_failures(self):
        fixture = self.fixture
        scan = fixture.home / 'audit-projects'
        project = scan / 'lifeOS'
        project.mkdir(parents=True)
        subprocess.run(['/usr/bin/git', 'init', '-q', str(project)], env=fixture.env,
                       capture_output=True, check=True, timeout=10)
        # Keep discovery deterministic; the behavior under test is the audit's
        # isolated validator and its decision to preserve or remove this file.
        finder = fixture.bin / 'fd'
        finder.write_text('#!/bin/sh\nprintf "%s\\n" ' + shlex.quote(str(project / '.git')) + '\n')
        finder.chmod(0o755)
        config = project / '.codex/config.toml'
        config.parent.mkdir()
        valid = b'model_verbosity = "low"\n'
        config.write_bytes(valid)
        (project / '.gitignore').write_text('.codex/config.toml\n')
        marker = fixture.home / 'workspace-imported'
        (fixture.codex / 'migration_scope.py').write_text(
            'open(' + repr(str(marker)) + ', "w").write("poisoned")\nraise RuntimeError("poison")\n')
        for mode in ('--check', '--repair'):
            result = fixture.helper('audit-project-codex-config-overrides.sh', mode, str(scan))
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertNotIn('SKIP', result.stdout, result.stdout + result.stderr)
            self.assertEqual(config.read_bytes(), valid)
            self.assertFalse(marker.exists())
        neighbour = scan / 'neighbour'
        (neighbour / '.git').mkdir(parents=True)
        (neighbour / '.codex').mkdir()
        neighbour_config = neighbour / '.codex/config.toml'
        neighbour_config.write_text('approval_policy = "never"\n')
        finder.write_text('#!/bin/sh\nprintf "%s\\n" '
                          + shlex.quote(str(project / '.git')) + ' '
                          + shlex.quote(str(neighbour / '.git')) + '\n')
        repaired = fixture.helper('audit-project-codex-config-overrides.sh', '--repair', str(scan))
        self.assertEqual(repaired.returncode, 0, repaired.stdout + repaired.stderr)
        self.assertEqual(config.read_bytes(), valid)
        self.assertFalse(neighbour_config.exists())
        fixture.assert_preserved(self)
        config.write_text('approval_policy = "never"\n')
        invalid = fixture.helper('audit-project-codex-config-overrides.sh', '--check', str(scan))
        self.assertNotEqual(invalid.returncode, 0)
        self.assertTrue(config.exists())
        removed = fixture.helper('audit-project-codex-config-overrides.sh', '--repair', str(scan))
        self.assertEqual(removed.returncode, 0, removed.stdout + removed.stderr)
        self.assertFalse(config.exists())
        config.write_bytes(valid)
        validator = fixture.codex / 'scripts/validate-codex-config.py'
        validator.write_text('raise ImportError("synthetic unavailable validator")\n')
        unavailable = fixture.helper('audit-project-codex-config-overrides.sh', '--repair', str(scan))
        self.assertNotEqual(unavailable.returncode, 0)
        self.assertIn('validator unavailable', unavailable.stderr)
        self.assertEqual(config.read_bytes(), valid)

    def test_nested_hook_home_does_not_reuse_parent_runtime_aliases(self):
        fixture = self.fixture
        projected = fixture.project()
        self.assertEqual(projected.returncode, 0, projected.stdout + projected.stderr)
        child = fixture.home / "optional-runtime-home"
        child.mkdir()
        inherited = fixture.helper(
            "admit-hook-fixture.py", "{}", extra_env={"HOME": str(child)}
        )
        self.assertNotEqual(inherited.returncode, 0)
        self.assertIn("Mutable fixture resource directories", inherited.stderr)
        isolated = fixture.helper(
            "admit-hook-fixture.py", "{}",
            extra_env={"HOME": str(child), "CODEX_HOME": ""},
        )
        self.assertEqual(isolated.returncode, 0, isolated.stdout + isolated.stderr)
        fixture.assert_preserved(self)

    def _prepare_desktop_verification_checkout(self):
        fixture = self.fixture
        # Exercise the shell consumer independently of the deployment trust tests.
        helper = fixture.codex / 'scripts/helper_fixture_scope.py'
        helper.write_text(helper.read_text().replace(
            'print(verification_target(Path(root), deployed))', 'print("desktop")'))
        checkout = fixture.home / 'project'
        (checkout / 'scripts').mkdir(parents=True)
        probe = checkout / 'scripts/validate_plan_graphs.sh'
        probe.write_text('touch validator-ran\n')
        skills = checkout / 'utilities/skill-creator/scripts'
        skills.mkdir(parents=True)
        for name in ('quick_validate.py', 'skill_gate.py'):
            (skills / name).touch()
        return checkout

    def _prepare_recording_git(self):
        git = self.fixture.bin / 'git'
        git.write_text('#!/bin/bash\nif [[ "$1" == diff ]]; then touch diff-ran; fi\n'
                       'exec /usr/bin/git "$@"\n')
        git.chmod(0o755)

    def test_desktop_verification_refuses_checkout_commands(self):
        fixture = self.fixture
        checkout = self._prepare_desktop_verification_checkout()
        self._prepare_recording_git()
        result = fixture.helper('verify-work.sh', '--repo-root', str(checkout))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Desktop trust does not permit executing the checkout validator', result.stderr)
        self.assertFalse((checkout / 'validator-ran').exists())
        self.assertFalse((checkout / 'diff-ran').exists())
        self.assertIn('managed-commit-diff', result.stdout)
        self.assertIn('managed-index-diff', result.stdout)
        self.assertIn('unstaged-diff (Desktop trust', result.stdout)
        self.assertNotIn('managed-worktree-diff', result.stdout)
        fixture.assert_preserved(self)

    def _prepare_git_verification_checkout(self):
        fixture = self.fixture
        checkout = fixture.home / 'project'
        subprocess.run(['/usr/bin/git', 'init', '-q', str(checkout)],
                       env=fixture.env, check=True, timeout=10)
        (checkout / 'scripts').mkdir()
        validator = checkout / 'scripts/validate_plan_graphs.sh'
        validator.write_text('set -e\n[[ "$(git rev-parse --show-toplevel)" == "$(pwd -P)" ]]\n'
                             '[[ "$(git rev-parse --git-path index)" == .git/index ]]\n')
        return checkout

    def test_verification_uses_admitted_git_checkout(self):
        fixture = self.fixture
        checkout = self._prepare_git_verification_checkout()
        result = fixture.helper('verify-work.sh', '--repo-root', str(checkout), extra_env={
            'GIT_DIR': str(fixture.repo / '.git'), 'GIT_WORK_TREE': str(fixture.repo),
            'GIT_INDEX_FILE': str(fixture.home / 'other-index'),
        })
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('  - plan-graph-validation\n', result.stdout)
        fixture.assert_preserved(self)

    def test_full_hook_harness_and_fast_aggregate(self):
        fixture = self.fixture
        fixture.prepare_governance_inputs()
        result = fixture.helper(
            "verify-work.sh",
            "--fast",
            timeout=720,
            extra_env={"CODEX_HOOKS_RUNTIME_CHECK": "skip"},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("failed:  0", result.stdout)
        self.assertIn("execpolicy-rule-validation", result.stdout)
        fixture.assert_preserved(self)

    def test_nested_session_fixture_uses_selected_python(self):
        fixture = self.fixture
        fixture.prepare_governance_inputs()
        # Model a host whose PATH-selected Python cannot import tomllib. The
        # fixture launcher invokes the selected interpreter by absolute path.
        (fixture.codex / "scripts/sitecustomize.py").write_text(
            "import sys\n"
            "from pathlib import Path\n"
            "if (Path(sys.argv[0]).name in "
            "('repair-runtime-config-drift.py', 'scrub-computer-use-config.py') "
            "and sys.orig_argv[0] == 'python3'):\n"
            "    sys.modules['tomllib'] = None\n"
        )
        probe = fixture.home / "repair-runtime-config-drift.py"
        probe.write_text("import tomllib\n")
        fallback = subprocess.run(
            ["python3", str(probe)],
            executable=sys.executable,
            env=fixture.env,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertNotEqual(fallback.returncode, 0, "fallback simulation must fail")
        self.assertIn("tomllib", fallback.stderr)
        selected = subprocess.run(
            [sys.executable, str(probe)],
            env=fixture.env,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(selected.returncode, 0, selected.stderr)
        result = fixture.helper(
            "validate-codex-hooks.sh",
            timeout=720,
            extra_env={"CODEX_HOOKS_RUNTIME_CHECK": "skip"},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        fixture.assert_preserved(self)

    def test_native_hook_probe_checks_trust_in_a_disposable_home(self):
        fixture = self.fixture
        fake_server = fixture.bin / "fixture-codex"
        fake_server.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            "for line in sys.stdin:\n"
            "    message = json.loads(line)\n"
            "    method = message.get('method')\n"
            "    if method == 'initialize':\n"
            "        print(json.dumps({'id': 0, 'result': {}}), flush=True)\n"
            "    elif method == 'hooks/list':\n"
            "        status = os.environ.get('DOTS_FAKE_HOOK_TRUST', 'trusted')\n"
            "        with open(os.environ['DOTS_NATIVE_PROBE_MARKER'], 'a') as marker:\n"
            "            marker.write(os.environ['CODEX_HOME'] + '\\n')\n"
            "        hook = {'enabled': True, 'trustStatus': status, "
            "'eventName': 'PreToolUse'}\n"
            "        print(json.dumps({'id': 1, 'result': {'data': "
            "[{'cwd': os.getcwd(), 'hooks': [hook]}]}}), flush=True)\n"
        )
        fake_server.chmod(0o755)
        source = (fixture.codex / "scripts/validate-codex-hooks.sh").read_text()
        marker = (
            'CODEX_HOOKS_VALIDATION_CWD="$repo_root" '
            'CODEX_HOOKS_VALIDATION_CLI="$validation_codex_bin" '
            '"$python_bin" - <<\'PY\' 2>"$runtime_stderr_file"\n'
        )
        self.assertEqual(source.count(marker), 1)
        program = source.split(marker, 1)[1].split("\nPY\n", 1)[0]
        evidence = fixture.home / "native-probe-homes.txt"
        env = fixture.env | {
            "CODEX_HOOKS_VALIDATION_CWD": str(fixture.codex),
            "CODEX_HOOKS_VALIDATION_CLI": str(fake_server),
            "DOTS_NATIVE_PROBE_MARKER": str(evidence),
        }
        for trust, expected in (("trusted", 0), ("untrusted", 1)):
            with self.subTest(trust=trust):
                result = subprocess.run(
                    [sys.executable, "-B", "-c", program],
                    env=env | {"DOTS_FAKE_HOOK_TRUST": trust},
                    cwd=fixture.codex,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                self.assertEqual(result.returncode, expected, result.stderr)
                if trust == "untrusted":
                    self.assertIn(
                        "enabled runtime hooks are not trusted", result.stderr
                    )
        homes = [Path(path) for path in evidence.read_text().splitlines()]
        self.assertEqual(len(homes), 2)
        self.assertNotEqual(homes[0], homes[1])
        for home in homes:
            self.assertTrue(home.is_relative_to(fixture.home))
            self.assertFalse(
                home.exists(), "disposable runtime home should be cleaned up"
            )
        fixture.assert_preserved(self)

    def test_accepted_governance_regressions(self):
        for pattern in (
            "test_arbitrate_hook_results.py",
            "test_docstring_ratchet.py",
            "test_inventory_repos.py",
            "test_public_api_classification.py",
            "test_rollout_check.py",
            "test_validate_gate_registry.py",
            "test_verify_gate_taxonomy.py",
            "test_conformance_schema.py",
            "test_conformance_freshness.py",
        ):
            with self.subTest(pattern=pattern):
                result = self.fixture.accepted_tests(pattern)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertNotIn("skipped=", result.stderr)
        self.fixture.assert_preserved(self)

    def test_accepted_helper_regressions(self):
        for pattern in (
            "test_validate_agent_governance.py",
            "test_select_validation_for_changes.py",
            "test_duplication_advisory.py",
            "test_pr_body_refresh.py",
            "test_pr_post_merge_reconciliation.py",
            "test_git_metadata_preflight_contract.py",
        ):
            with self.subTest(pattern=pattern):
                result = self.fixture.accepted_tests(pattern, timeout=240)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertNotIn("skipped=", result.stderr)
        self.fixture.assert_preserved(self)

    def test_review_request_retry_regressions_preserve_caller_state(self):
        result = self.fixture.accepted_tests("test_pr_review_request.py", timeout=240)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("skipped=", result.stderr)
        self.fixture.assert_preserved(self)
