"""Prove command/managed constraints, instruction pointers and local-only state."""

import ast
import itertools
import fcntl
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest import mock
from pathlib import Path

from policy_fixture import CONTROLS, ROOT, PolicyFixture

SPEC = importlib.util.spec_from_file_location(
    "public_guidance", ROOT / "scripts/check-public-guidance.py"
)
GUIDANCE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(GUIDANCE)


class PublicControlsTests(unittest.TestCase):
    def setUp(self):
        self.fixture = PolicyFixture(self)

    def controls(self, *arguments, binary=None):
        fixture = self.fixture
        env = fixture.env | {"CODEX_EXECPOLICY_REQUIRE_CLI": "1"}
        if binary is not None:
            env["CODEX_BIN"] = binary
        return subprocess.run(
            [
                sys.executable,
                "-B",
                str(fixture.codex / "scripts/validate-execpolicy-rules.py"),
                *arguments,
            ],
            cwd=fixture.repo,
            env=env,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )

    @unittest.skipUnless(
        os.environ.get("DOTS_CODEX_BIN"), "explicit installed Codex binary required"
    )
    def test_all_accepted_native_cases_and_exact_managed_identities(self):
        result = self.controls(binary=os.environ["DOTS_CODEX_BIN"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Validated 97 execpolicy cases", result.stdout)
        self.assertIn("2 MCP identities", result.stdout)
        self.fixture.assert_preserved(self)

    def test_missing_cli_never_reports_native_success(self):
        result = self.controls(binary=str(self.fixture.home / "no-such-codex"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("execpolicy CLI-backed cases: capability probe unavailable", result.stderr)
        self.assertNotIn("execpolicy cases plus", result.stdout)

    def test_managed_constraint_or_identity_drift_blocks_before_projection(self):
        fixture = self.fixture
        path = fixture.codex / "requirements.toml"
        original = path.read_text()
        mutations = [
            ('"workspace-write"', '"danger-full-access"'),
            ("https://policy.example.invalid/mcp", "https://other.example.invalid/mcp"),
            ("https://policy.example.invalid/mcp", "*"),
            ('"on-request", "never"', '"untrusted", "on-request", "never"'),
        ]
        for old, new in mutations:
            with self.subTest(new=new):
                self.assertIn(old, original)
                path.write_text(original.replace(old, new))
                before = fixture.managed_snapshot()
                result = fixture.project()
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(fixture.managed_snapshot(), before)
        path.write_text(original)
        fixture.assert_preserved(self)

    def test_new_rule_layer_is_rejected_before_projection(self):
        fixture = self.fixture
        (fixture.codex / "rules/extra.rules").write_text(
            'prefix_rule(pattern=["env"], decision="allow")'
        )
        before = fixture.managed_snapshot()
        result = fixture.project()
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(fixture.managed_snapshot(), before)
        fixture.assert_preserved(self)

    def test_global_guidance_and_rules_project_but_requirements_and_handoff_do_not(
        self,
    ):
        fixture = self.fixture
        result = fixture.project()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            (fixture.runtime / "AGENTS.md").read_bytes(),
            (fixture.codex / "AGENTS.md").read_bytes(),
        )
        self.assertTrue((fixture.runtime / "rules").is_symlink())
        self.assertTrue(
            (fixture.runtime / "instructions/agents/16-git-and-release.md").is_file()
        )
        self.assertFalse((fixture.runtime / "requirements.toml").exists())
        self.assertFalse((fixture.runtime / "FORJAMIE.md").exists())
        self.assertEqual(fixture.project("--check").returncode, 0)
        fixture.assert_preserved(self)

    @unittest.skipUnless(
        os.environ.get("DOTS_CODEX_BIN"), "explicit installed Codex binary required"
    )
    def test_canary_rendering_quotes_paths_without_widening_approval(self):
        fixture = self.fixture
        home = fixture.home / "home with spaces '\";$(echo never)"
        source = home / "repo/codex"
        rules, _ = CONTROLS.render_controls(fixture.base.root, source, home)
        path = fixture.home / "quoted-default.rules"
        path.write_text(rules["default.rules"])
        script = str(source / "scripts/run-auth-backed.sh")
        base = ["bash", script, "--env-file", str(home / ".codex/.env")]
        for arguments, expected in (
            (["--canary", "OLLAMA_API_KEY"], "allow"),
            (["--require-env", "OLLAMA_API_KEY", "--", "bash", "-c", "env"], None),
        ):
            env = fixture.env | {"CODEX_HOME": str(fixture.runtime)}
            result = subprocess.run(
                [
                    os.environ["DOTS_CODEX_BIN"],
                    "execpolicy",
                    "check",
                    "--rules",
                    str(path),
                    "--",
                    *base,
                    *arguments,
                ],
                env=env,
                cwd=fixture.repo,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout).get("decision"), expected)
        fixture.assert_preserved(self)

    def test_requirement_identity_serialization_does_not_allow_toml_injection(self):
        data = tomllib.loads(self.fixture.base.generated["config"])
        injected = 'https://policy.example.invalid/mcp/";allowed_sandbox_modes=["danger-full-access"]'
        data["mcp_servers"]["codex-repo"]["url"] = injected
        _, output = CONTROLS.render_controls(
            data, self.fixture.codex, self.fixture.home
        )
        parsed = tomllib.loads(output)
        self.assertEqual(
            parsed["mcp_servers"]["codex-repo"]["identity"]["url"], injected
        )
        self.assertEqual(
            parsed["allowed_sandbox_modes"], ["read-only", "workspace-write"]
        )

    def test_invalid_managed_endpoints_are_rejected(self):
        data = tomllib.loads(self.fixture.base.generated["config"])
        for value in (
            "*",
            "http://policy.example.invalid/mcp",
            "https://policy.example.invalid/mcp\nother",
            "https://user:password@policy.example.invalid/mcp",
            "https://policy.example.invalid/mcp?token=example",
        ):
            with self.subTest(value=value):
                data["mcp_servers"]["codex-repo"]["url"] = value
                with self.assertRaises(ValueError):
                    CONTROLS.render_controls(
                        data, self.fixture.codex, self.fixture.home
                    )

    def test_non_object_events_fail_admission_without_state_changes(self):
        fixture = self.fixture
        for payload in ("[]", "null", '"fixture-string"'):
            with self.subTest(payload=payload):
                result = subprocess.run(
                    [
                        sys.executable,
                        "-B",
                        str(fixture.codex / "scripts/admit-hook-fixture.py"),
                        payload,
                    ],
                    env=fixture.env,
                    cwd=fixture.repo,
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("Hook event must be an object", result.stderr)
                fixture.assert_preserved(self)


class PublicGuidanceTests(unittest.TestCase):
    def test_command_prefixes_have_one_owner(self):
        decisions = {}
        for source in (ROOT / "codex/templates/rules").glob("*.rules"):
            for statement in ast.parse(source.read_text()).body:
                if not isinstance(statement, ast.Expr) or not isinstance(statement.value, ast.Call):
                    continue
                rule = {arg.arg: ast.literal_eval(arg.value) for arg in statement.value.keywords}
                parts = [part if isinstance(part, list) else [part] for part in rule["pattern"]]
                for prefix in itertools.product(*parts):
                    self.assertNotIn(prefix, decisions, (prefix, source, statement.lineno))
                    decisions[prefix] = rule["decision"]
        for kind in ("repo", "issue", "project", "variable", "secret", "environment"):
            self.assertEqual(decisions["gh", kind, "delete"], "forbidden")
        for prefix in [("sudo", "rm", "-rf"), ("gh", "api", "-X", "DELETE"),
                       ("gh", "api", "--method", "DELETE")]:
            self.assertEqual(decisions[prefix], "forbidden")
        self.assertEqual(decisions["gh", "repo", "edit"], "prompt")
        self.assertEqual(decisions["gh", "pr", "merge"], "prompt")
        self.assertEqual(decisions["gh", "pr", "view"], "allow")

    def test_desktop_instruction_overlay_preserves_canonical_anchor(self):
        spec = importlib.util.spec_from_file_location(
            "fixture_desktop_compatibility", ROOT / "codex/scripts/desktop_compatibility.py")
        compat = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(compat)
        path = ("desktop", "git-pr-instructions")
        key = path[-1]
        watch = "git-pr-watch-instructions"
        canonical = {"desktop": {key: "canonical PR instructions", watch: "canonical watch instructions"}}
        observed = {"desktop": {**canonical["desktop"], key: "reviewed local PR instructions"}}
        row = {"path": list(path), "before": compat.get(canonical, path), "after": compat.get(observed, path)}
        self.assertEqual(compat.desktop_instruction_errors(canonical, observed, [row], (path,)), [])
        self.assertEqual(compat.desktop_instruction_errors(observed, observed, [row], (path,)), [])
        self.assertEqual(compat.desktop_instruction_errors(observed, canonical, [row], (path,)), [
            f"Installed instruction differs from canonical source: desktop.{key}",
        ])
        malformed = row | {"before": {"present": True, "value": 123}}
        with self.assertRaisesRegex(ValueError, "Desktop instructions must be text"):
            compat.desktop_instruction_errors(observed, observed, [malformed], (path,))
        self.assertEqual(compat.desktop_instruction_errors(canonical, observed, [], (path,)), [
            f"Installed instruction differs from canonical source: desktop.{key}",
        ])
        missing = {"desktop": {watch: canonical["desktop"][watch]}}
        removal = row | {"after": {"present": False}}
        self.assertEqual(compat.desktop_instruction_errors(canonical, missing, [removal], (path,)), [])
        self.assertEqual(compat.desktop_instruction_errors(canonical, missing, [], (path,)), [
            f"Installed instruction differs from canonical source: desktop.{key}",
        ])
        newer = {"desktop": {**canonical["desktop"], key: "new canonical PR instructions"}}
        self.assertEqual(compat.desktop_instruction_errors(newer, observed, [row], (path,)), [
            f"Installed Desktop instruction approval differs from canonical source: desktop.{key}",
        ])
        drift = {"desktop": {**observed["desktop"], watch: "unreviewed watch instructions"}}
        self.assertEqual(compat.desktop_instruction_errors(canonical, drift, [row], (path,)), [
            f"Installed instruction differs from canonical source: desktop.{watch}",
        ])

    def test_read_rejects_replacement_of_an_instruction_parent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            parent = root / "instructions"
            parent.mkdir()
            target = parent / "policy.md"
            target.write_text("reviewed")
            target.chmod(0o600)
            fstat = os.fstat

            def replace_parent(fd):
                record = fstat(fd)
                if parent.exists() and not (root / "displaced").exists():
                    parent.rename(root / "displaced")
                    parent.mkdir()
                    target.write_text("other instructions")
                    target.chmod(0o600)
                return record

            with (mock.patch.object(GUIDANCE.os, "fstat", side_effect=replace_parent),
                  self.assertRaisesRegex(ValueError, "Installed input changed while reading")):
                GUIDANCE.read_runtime_file(target)

    def test_full_library_provenance_scopes_and_context_pointers(self):
        self.assertEqual(GUIDANCE.check_tree(ROOT), [])
        provenance = json.loads(
            (ROOT / "codex/templates/guidance-provenance.json").read_text()
        )
        instructions = {
            row["path"]
            for row in provenance["files"]
            if row["path"].startswith("codex/instructions/")
        }
        tracked = subprocess.check_output(
            ["git", "ls-files", "-z", "--", "codex/instructions"], cwd=ROOT,
        )
        tracked_instructions = {
            entry.decode() for entry in tracked.split(b"\0") if entry
        }
        self.assertEqual(instructions, tracked_instructions)
        self.assertTrue(
            any(row.get("deferred_context_pointers") for row in provenance["files"])
        )

    def check_missing_permission_mapping(self, home, runtime):
        source = home / "source"
        env = {"HOME": str(home), "PATH": os.environ["PATH"], "GIT_CONFIG_NOSYSTEM": "1"}

        def git(*args):
            subprocess.run(["git", *args], cwd=home, env=env, capture_output=True, check=True, timeout=30)

        git("clone", "--local", "--no-hardlinks", str(ROOT), str(source))
        checker = "scripts/check-public-guidance.py"
        for script in (checker, "scripts/public_guidance_source.py"):
            shutil.copyfile(ROOT / script, source / script)
        git("-C", str(source), "rm", "codex/templates/policy-provenance.json")
        git("-C", str(source), "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
            "commit", "-m", "test: omit permission mapping")
        result = subprocess.run([sys.executable, "-B", str(source / "scripts/check-public-guidance.py"),
                                 "--runtime-home", str(runtime)], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 1)
        self.assertIn("missing its permission path mapping", result.stdout)

    def test_runtime_instruction_comparison_checks_layout_and_desktop_prompts(self):
        with tempfile.TemporaryDirectory(dir=Path("/tmp").resolve()) as location:
            home = Path(location)
            runtime = home / ".codex"
            state = home / "installation"
            compact = state / "payload/codex/instructions/compact-prompt.md"
            source = ROOT / "codex"
            archive = subprocess.check_output(["git", "ls-tree", "-rz", "--name-only", "HEAD", "--",
                                              "codex/AGENTS.md", "codex/instructions"], cwd=ROOT)
            for entry in filter(None, archive.decode().split("\0")):
                target = runtime / entry.removeprefix("codex/")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(subprocess.check_output(["git", "show", f"HEAD:{entry}"], cwd=ROOT))
                target.chmod(0o600)
            bundle = json.loads(subprocess.check_output(
                ["git", "show", "HEAD:codex/templates/policy-bundle.json"], cwd=ROOT))
            canonical = bundle["config"]
            public_source = subprocess.check_output(
                ["git", "ls-tree", "--name-only", "HEAD", "--", "codex/config.toml"], cwd=ROOT)
            if public_source:
                import tomllib
                canonical = tomllib.loads(subprocess.check_output(
                    ["git", "show", "HEAD:codex/config.toml"], cwd=ROOT).decode())
            for name in bundle.keys() - {"config"}:
                (runtime / f"{name}.config.toml").touch(mode=0o600)

            compact.parent.mkdir(parents=True)
            compact_bytes = (runtime / "instructions/compact-prompt.md").read_bytes()
            compact.write_bytes(compact_bytes)
            compact.chmod(0o400)
            reference = runtime / ".dots-package.json"
            reference.write_text(json.dumps({"schema_version": 1, "state_dir": str(state)}))
            reference.chmod(0o600)
            payload = state / "payload"
            package = payload / "codex"
            spec = importlib.util.spec_from_file_location("fixture_scope", ROOT / "codex/scripts/deployment_scope.py")
            scope = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(scope)
            (package / ".runtime-source.json").write_bytes(reference.read_bytes())
            (package / ".runtime-source.json").chmod(0o400)
            spec = importlib.util.spec_from_file_location("fixture_installer", ROOT / "codex/scripts/install-codex.py")
            installer = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(installer)
            mapping = subprocess.check_output(
                ["git", "show", "HEAD:codex/templates/projection-map.json"], cwd=ROOT)
            read_blobs = installer.source_blobs

            def duplicate_map_key(root, rows):
                return [
                    raw.replace(b'{', b'{"codex_projection": [],', 1)
                    if row["path"] == "codex/templates/projection-map.json" else raw
                    for row, raw in zip(rows, read_blobs(root, rows))
                ]

            with (mock.patch.object(installer, "source_blobs", side_effect=duplicate_map_key),
                  self.assertRaisesRegex(ValueError, "Duplicate JSON key")):
                GUIDANCE.reviewed_instructions(ROOT, installer)
            projection = installer.installation_projection(json.loads(mapping))
            map_path = package / "projection-map.json"
            map_path.write_text(json.dumps(projection))
            map_path.chmod(0o400)
            before = {row["name"]: {"kind": "absent"} for row in projection["codex_projection"]}
            retained = {name: {"type": "absent"} for name in ("automations", "usage-data", "browser", "pets")}
            files = scope.fingerprint(payload)
            marker = package / ".deployment.json"
            marker.write_text(json.dumps({"home": str(home), "state_dir": str(state),
                                         "schema_version": 2, "mode": "rehearsal", "retained": retained,
                                         "before": before, "session_evidence_root": str(runtime / "sessions"),
                                         "files": files, "package_digest": scope.identity(files)}))
            marker.chmod(0o400)
            directories = [payload, package, compact.parent]
            for directory in directories:
                directory.chmod(0o500)

            def cli():
                return subprocess.run([sys.executable, "-B", str(ROOT / "scripts/check-public-guidance.py"),
                                       "--runtime-home", str(runtime)], capture_output=True, text=True, timeout=30)

            def write_config(pr_prompt, limit=canonical["project_doc_max_bytes"], compact_path=compact,
                             inline="", fallback=canonical["project_doc_fallback_filenames"],
                             markers=canonical["project_root_markers"]):
                desktop = canonical["desktop"]
                (runtime / "config.toml").write_text(
                    f"developer_instructions = {json.dumps(canonical['developer_instructions'])}\n"
                    f"project_doc_max_bytes = {limit}\n"
                    f"project_doc_fallback_filenames = {json.dumps(fallback)}\n"
                    f"project_root_markers = {json.dumps(markers)}\n"
                    f"experimental_compact_prompt_file = {json.dumps(str(compact_path))}\n"
                    f"{inline}"
                    "[desktop]\n"
                    f"git-commit-instructions = {json.dumps(desktop['git-commit-instructions'])}\n"
                    f"git-pr-watch-instructions = {json.dumps(desktop['git-pr-watch-instructions'])}\n"
                    f"git-pr-instructions = {json.dumps(pr_prompt)}\n"
                )
                (runtime / "config.toml").chmod(0o600)

            write_config(canonical["desktop"]["git-pr-instructions"])
            lock_path = home / ".local/state/dots/installation.lock"
            self.assertEqual(cli().returncode, 1)
            self.assertFalse(lock_path.parent.exists())
            lock_path.parent.mkdir(parents=True)
            os.mkfifo(lock_path, 0o600)
            self.assertEqual(cli().returncode, 1)
            lock_path.unlink()
            lock_path.touch(mode=0o600)
            valid_marker = marker.read_bytes()
            incomplete = json.loads(valid_marker)
            incomplete.update(before={}, retained={})
            marker.chmod(0o600)
            marker.write_text(json.dumps(incomplete))
            marker.chmod(0o400)
            with self.assertRaisesRegex(ValueError, "Incomplete managed-target inventory"):
                GUIDANCE.check_runtime_instructions(ROOT, runtime)
            malformed = json.loads(valid_marker)
            malformed["retained"]["pets"] = {}
            marker.chmod(0o600)
            marker.write_text(json.dumps(malformed))
            marker.chmod(0o400)
            with self.assertRaisesRegex(ValueError, "Invalid retained-state record"):
                GUIDANCE.check_runtime_instructions(ROOT, runtime)
            marker.chmod(0o600)
            marker.write_bytes(valid_marker)
            marker.chmod(0o400)
            initial_reference = reference.read_bytes()
            reference.write_bytes(b'{"schema_version":1,' + initial_reference[1:])
            with self.assertRaisesRegex(ValueError, "Duplicate deployment field"):
                GUIDANCE.check_runtime_instructions(ROOT, runtime)
            reference.write_bytes(initial_reference)
            self.assertEqual(GUIDANCE.check_runtime_instructions(ROOT, runtime), [])
            result = cli()
            self.assertEqual(result.returncode, 0)
            self.assertIn("PASS: managed instruction file contents", result.stdout)
            if public_source:
                self.check_missing_permission_mapping(home, runtime)
            docs = runtime / "docs.config.toml"
            (runtime / "config.toml").unlink()
            result = cli()
            self.assertEqual(result.returncode, 1)
            self.assertIn("Cannot verify installed input: config.toml", result.stdout)
            write_config(canonical["desktop"]["git-pr-instructions"])
            docs.unlink()
            result = cli()
            self.assertEqual(result.returncode, 1)
            self.assertIn("Cannot verify installed standalone profile: docs.config.toml", result.stdout)
            docs.touch(mode=0o600)
            setting = "skills.include_instructions"
            docs.write_text(f"{setting} = false\n")
            self.assertEqual(GUIDANCE.check_runtime_instructions(ROOT, runtime), [
                f"Installed instruction setting differs from canonical source: docs.config.toml ({setting})",
            ])
            docs.write_text("")
            write_config(canonical["desktop"]["git-pr-instructions"], inline=f"{setting} = false\n")
            self.assertEqual(GUIDANCE.check_runtime_instructions(ROOT, runtime), [
                f"Installed instruction setting differs from canonical source: {setting}",
            ])
            write_config(canonical["desktop"]["git-pr-instructions"], inline=f"{setting} = 0\n")
            with self.assertRaisesRegex(ValueError, "Expected a boolean"):
                GUIDANCE.check_runtime_instructions(ROOT, runtime)
            write_config(canonical["desktop"]["git-pr-instructions"])
            for key in ("compact_prompt", "model_instructions_file", "instructions"):
                with self.subTest(profile_override=key):
                    docs.write_text(f'{key} = "stale profile override"\n')
                    self.assertEqual(GUIDANCE.check_runtime_instructions(ROOT, runtime), [
                        f"Installed instruction setting differs from canonical source: docs.config.toml ({key})",
                    ])
            for key in ("include_permissions_instructions", "include_apps_instructions", "include_collaboration_mode_instructions"):
                docs.write_text(f"{key} = false\n")
                self.assertEqual(GUIDANCE.check_runtime_instructions(ROOT, runtime), [
                    f"Installed instruction setting differs from canonical source: docs.config.toml ({key})",
                ])
            for selector in ("docs", ""):
                docs.write_text(f"profile = {json.dumps(selector)}\n")
                self.assertEqual(GUIDANCE.check_runtime_instructions(ROOT, runtime), [
                    "Installed standalone profile uses a retired selector: docs.config.toml",
                ])
            docs.write_text("")
            self.assertEqual(GUIDANCE.check_runtime_instructions(ROOT, runtime), [])
            write_config(canonical["desktop"]["git-pr-instructions"],
                         inline='model_instructions_file = "unreviewed.md"\n')
            self.assertEqual(GUIDANCE.check_runtime_instructions(ROOT, runtime), [
                "Installed instruction setting differs from canonical source: model_instructions_file",
            ])
            for selector in ("docs", ""):
                write_config(canonical["desktop"]["git-pr-instructions"],
                             inline=f"profile = {json.dumps(selector)}\n")
                self.assertEqual(GUIDANCE.check_runtime_instructions(ROOT, runtime), [
                    "Installed root configuration uses a retired profile selector",
                ])
            write_config(canonical["desktop"]["git-pr-instructions"],
                         inline='[profiles.stale]\ndeveloper_instructions = "local override"\n')
            self.assertEqual(GUIDANCE.check_runtime_instructions(ROOT, runtime), [
                "Installed legacy embedded profiles are outside the managed policy",
            ])
            write_config(canonical["desktop"]["git-pr-instructions"])
            with lock_path.open("rb") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                result = cli()
                self.assertEqual(result.returncode, 1)
                self.assertIn("Installation is busy. Retry", result.stdout)
            write_config(canonical["desktop"]["git-pr-instructions"],
                         compact_path=Path("instructions/compact-prompt.md"))
            self.assertEqual(GUIDANCE.check_runtime_instructions(ROOT, runtime), [
                "Installed compact prompt does not select the active package",
            ])
            write_config(canonical["desktop"]["git-pr-instructions"])
            write_config(canonical["desktop"]["git-pr-instructions"], inline='compact_prompt = "stale"\n')
            self.assertEqual(GUIDANCE.check_runtime_instructions(ROOT, runtime), [
                "Installed inline compact prompt shadows the active package",
            ])
            write_config(canonical["desktop"]["git-pr-instructions"], compact_path=home / "old/compact-prompt.md")
            result = cli()
            self.assertEqual(result.returncode, 1)
            self.assertIn("Installed compact prompt does not select the active package", result.stdout)
            write_config(canonical["desktop"]["git-pr-instructions"])
            compact.chmod(0o600)
            compact.write_text("previous compact prompt")
            with self.assertRaisesRegex(ValueError, "package changed"):
                GUIDANCE.check_runtime_instructions(ROOT, runtime)
            compact.write_bytes(compact_bytes)
            compact.chmod(0o400)
            case_variant = compact.with_name("Compact-Prompt.md")
            if not case_variant.exists():
                compact.parent.chmod(0o700)
                compact.rename(case_variant)
                compact.symlink_to(case_variant)
                write_config(canonical["desktop"]["git-pr-instructions"], compact_path=case_variant)
                result = cli()
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout.strip(),
                                 "Cannot verify installed instructions from the selected Codex directory")
                compact.unlink()
                case_variant.rename(compact)
                compact.parent.chmod(0o500)
            write_config(canonical["desktop"]["git-pr-instructions"], float(canonical["project_doc_max_bytes"]))
            self.assertEqual(GUIDANCE.check_runtime_instructions(ROOT, runtime), [
                "Installed instruction setting differs from canonical source: project_doc_max_bytes",
            ])
            write_config(canonical["desktop"]["git-pr-instructions"],
                         fallback=list(reversed(canonical["project_doc_fallback_filenames"])))
            self.assertEqual(GUIDANCE.check_runtime_instructions(ROOT, runtime), [
                "Installed instruction setting differs from canonical source: project_doc_fallback_filenames",
            ])
            write_config(canonical["desktop"]["git-pr-instructions"], markers=[])
            self.assertEqual(GUIDANCE.check_runtime_instructions(ROOT, runtime), [
                "Installed instruction setting differs from canonical source: project_root_markers",
            ])
            (runtime / "AGENTS.md").write_text("older instructions\n")
            (runtime / "instructions/PULL_REQUEST_TEMPLATE.md").unlink()
            write_config("older prompt")
            self.assertEqual(GUIDANCE.check_runtime_instructions(ROOT, runtime), [
                "Installed instruction differs from canonical source: AGENTS.md",
                "Missing installed instruction: instructions/PULL_REQUEST_TEMPLATE.md",
                "Installed instruction differs from canonical source: desktop.git-pr-instructions",
            ])
            override = runtime / "AGENTS.override.md"
            extra = runtime / "instructions/private-name.txt"
            override.write_text("local instructions")
            extra.write_text("untracked instructions")
            errors = GUIDANCE.check_runtime_instructions(ROOT, runtime)
            self.assertIn("Installed AGENTS.override.md can override the canonical instructions", errors)
            self.assertIn("Unexpected entries in the installed instruction directory: 1", errors)
            self.assertNotIn("private-name.txt", " ".join(errors))
            (runtime / "AGENTS.md").unlink()
            (runtime / "AGENTS.md").hardlink_to(override)
            with self.assertRaisesRegex(ValueError, "unshared regular file"):
                GUIDANCE.check_runtime_instructions(ROOT, runtime)
            result = cli()
            self.assertEqual(result.returncode, 1)
            self.assertIn("Cannot verify installed instructions from the selected Codex directory", result.stdout)
            self.assertIn("Installed AGENTS.override.md", result.stdout)
            (runtime / "instructions/alias.md").symlink_to(source / "AGENTS.md")
            with self.assertRaisesRegex(ValueError, "symlinks"):
                GUIDANCE.check_runtime_instructions(ROOT, runtime)

    def test_provenance_and_pointer_regressions_fail(self):
        with tempfile.TemporaryDirectory(dir=Path("/tmp").resolve()) as location:
            root = Path(location)
            # Explicit public surface list, never a copy of caller runtime state.
            paths = [
                "AGENTS.md",
                "README.md",
                "codex/templates/guidance-provenance.json",
                "codex/instructions/migration-scope.md",
            ]
            provenance = json.loads((ROOT / paths[2]).read_text())
            paths.extend(row["path"] for row in provenance["files"])
            for name in set(paths):
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / name, target)
            (root / "codex/AGENTS.md").write_text(
                "unsafe replacement\n[missing](instructions/no-such-doc.md)\n"
                "`[inline example](instructions/example-inline.md)`\n\n"
                "<!-- [comment example](instructions/example-comment.md) -->\n\n"
                "```markdown\n[fenced example](instructions/example-fenced.md)\n```\n"
            )
            errors = GUIDANCE.check_tree(root)
            self.assertTrue(any("provenance drift" in error for error in errors))
            self.assertIn(
                "codex/AGENTS.md: missing local Context Pointer instructions/no-such-doc.md", errors,
            )
            self.assertNotIn("instructions/example-", "\n".join(errors))
            self.assertTrue(any("lost a safeguard" in error for error in errors))
