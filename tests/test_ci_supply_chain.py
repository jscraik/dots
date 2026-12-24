import json
import re
import runpy
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]


class CiSupplyChainTests(unittest.TestCase):
    def test_circleci_executors_use_fixed_snapshots(self):
        config = (ROOT / ".circleci/config.yml").read_text()
        self.assertRegex(
            config,
            r"(?m)^    machine:\n      image: ubuntu-2204:2026\.10\.1$",
        )
        self.assertRegex(config, r"(?m)^\s+- image: ghcr\.io/gitleaks/gitleaks:v8\.30\.1@sha256:[0-9a-f]{64}$")
        self.assertNotRegex(config, r"(?m)^\s+image: .*:(?:current|edge|latest)$")
        self.assertLess(config.index('name: Provision protected hook toolchain'),
                        config.index('name: Verify migrated sources'))
        self.assertIn('/usr/bin/python3 -I codex/scripts/prepare-hook-toolchain.py', config)
        self.assertIn('export PATH="/opt/dots-hook-tools/current/bin:$PATH"', config)
        protect = config.index('find codex -type f -links 1 -exec chmod go-w {} +')
        self.assertLess(config.index('- checkout'), protect)
        self.assertLess(protect, config.index('name: Provision protected hook toolchain'))
        test_step = config.split('name: Test Linux CLI compatibility and disposable-home staging', 1)[1]
        self.assertLess(test_step.index('umask 077'), test_step.index('/usr/bin/setpriv'))

    def test_circleci_installs_the_complete_hash_locked_file(self):
        config = (ROOT / ".circleci/config.yml").read_text()
        self.assertIn(
            "pip install --disable-pip-version-check --require-hashes "
            "-r requirements/codex-validation-ci.lock",
            config,
        )
        self.assertNotIn("pip install --disable-pip-version-check -r requirements/codex-validation.txt", config)
        profile = config.split("name: Verify shared Python development profile", 1)[1]
        self.assertIn('uv_archive="${uv_release##*/}"', profile)
        self.assertIn('uv_dir="${uv_archive%.tar.gz}"', profile)
        self.assertIn('tar -xzf "$tool_dir/uv.tar.gz" -C "$tool_dir" "$uv_dir/uv"', profile)
        self.assertIn('export PATH="$tool_dir/$uv_dir:$PATH"', profile)
        self.assert_osv_job(config)
        self.assert_evidence_command(config)

    def assert_evidence_command(self, config):
        job = yaml.safe_load(config)["jobs"]["evidence-shadow"]
        self.assertEqual(job["environment"]["EVIDENCE_PR"], "<< pipeline.parameters.evidence_pr >>")
        command = job["steps"][0]["run"]["command"]
        # CircleCI expands tags before Bash parses either heredoc.
        self.assertEqual(re.findall(r"(\\*)<<", command), ["\\", "\\"])
        rendered = command.replace(r"\<<", "<<")
        inner = rendered.split("\n", 1)[1].removesuffix("SHADOW\n")
        for script in (rendered, inner):
            result = subprocess.run(["bash", "-n"], input=script, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stderr, "")

    def assert_osv_job(self, config):
        workflow = yaml.safe_load(config)
        self.assertIn("osv-audit", workflow["workflows"]["dots-validation"]["jobs"])
        steps = workflow["jobs"]["osv-audit"]["steps"]
        self.assertEqual(steps[2]["run"]["command"], 'bash scripts/check-osv.sh "$CIRCLE_SHA1" /tmp/dots-osv-evidence')
        self.assertEqual(steps[3]["store_artifacts"]["path"], "/tmp/dots-osv-evidence")
        self.assertEqual(json.loads((ROOT / ".osv-audit.json").read_text()), {"lockfiles": ["uv.lock"]})
        self.assert_osv_wrapper()

    def assert_osv_wrapper(self):
        script = ROOT / "scripts/check-osv.sh"
        pin = "44df4943a3826c523ee0c94dbdb9cd0c5b699eb2"
        self.assertIn(f"runner_sha={pin}\n", script.read_text())
        with tempfile.TemporaryDirectory() as folder:
            tools = Path(folder)
            self.write_osv_stubs(tools)
            env = {"TMPDIR": folder, "PATH": folder + ":/usr/bin:/bin", "REVISION": pin, "TRACE": str(tools / "trace")}
            self.assert_osv_rejections(script, tools, env)
            self.assert_runner_exit(script, tools / "new", env | {"CHECKOUT": "23"}, 23)
            self.assert_runner_exit(script, tools / "new", env | {"REVISION": "0" * 40}, 2, "Unexpected OSV")
            self.assert_runner_exit(script, tools / "new", env, 17)

    def write_osv_stubs(self, tools):
        git = 'echo "$3" >> "$TRACE"\ncase "$3" in\n'
        git += 'checkout) exit "${CHECKOUT:-0}" ;;\nrev-parse) echo "$REVISION" ;;\nesac'
        python = 'if [ "$4" = -c ]; then exit "${VERSION_STATUS:-0}"; fi\n'
        python += 'test "$5" = run || exit 3; exit 17'
        for name, stub in {"git": git, "python3": python}.items():
            path = tools / name
            path.write_text("#!/bin/sh\n" + stub + "\n")
            path.chmod(0o700)

    def assert_osv_rejections(self, script, tools, env):
        self.assert_runner_exit(script, tools / "new", env, 2, "Invalid candidate SHA", candidate="main")
        (tools / "file").write_text("original")
        (tools / "dir").mkdir()
        (tools / "link").symlink_to(tools / "missing")
        for name in ("file", "dir", "link"):
            with self.subTest(evidence=name):
                self.assert_runner_exit(script, tools / name, env, 2, "Evidence path already exists")
        self.assertEqual((tools / "file").read_text(), "original")
        self.assertTrue((tools / "link").is_symlink())
        self.assert_runner_exit(script, tools / "new", env | {"VERSION_STATUS": "1"}, 2, "Python 3.12")
        self.assertFalse((tools / "trace").exists())

    def assert_runner_exit(self, script, evidence, env, expected, message="", candidate="a" * 40):
        command = ["bash", str(script), candidate, str(evidence)]
        result = subprocess.run(command, cwd=env["TMPDIR"], env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, expected, result.stderr)
        if message:
            self.assertIn(message, result.stderr)

    def locked_packages(self, filename):
        lock_lines = (ROOT / "requirements" / filename).read_text().splitlines()
        packages = {}
        index = 0
        while index < len(lock_lines):
            line = lock_lines[index].strip()
            index += 1
            if not line or line.startswith("#"):
                continue
            self.assertTrue(line.endswith("\\"), f"{line!r} is not pinned")
            requirement = line[:-1].strip()
            self.assertRegex(requirement, r"^[A-Za-z0-9_.-]+==[^\\\s]+$")
            package, version = requirement.split("==", 1)
            hashes = []
            while index < len(lock_lines) and lock_lines[index].lstrip().startswith("--hash="):
                hash_line = lock_lines[index].strip()
                index += 1
                continues = index < len(lock_lines) and lock_lines[index].lstrip().startswith("--hash=")
                self.assertEqual(hash_line.endswith("\\"), continues,
                                 f"{package} has a detached hash line: {hash_line!r}")
                hashes.append(hash_line.removesuffix("\\").strip())
            self.assertTrue(hashes, f"{package} is missing hashes")
            self.assertTrue(all(re.fullmatch(r"--hash=sha256:[0-9a-f]{64}", item) for item in hashes))
            packages[package.lower().replace("_", "-")] = version

        return packages

    def validation_pins(self):
        direct_pins = {}
        for line in (ROOT / "requirements/codex-validation.txt").read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                package, version = line.split("==", 1)
                direct_pins[package.lower().replace("_", "-")] = version

        return direct_pins

    def test_installer_and_validation_wrapper_match_requirements(self):
        pins = self.validation_pins()
        installer = runpy.run_path(str(ROOT / "codex/scripts/install-hook-toolchain.py"))
        self.assertEqual(installer["VALIDATION_PINS"], pins)
        wrapper = (ROOT / "codex/scripts/codex-validation-python-uv.sh").read_text()
        for package, module in (("pyyaml", "yaml"), ("pydantic", "pydantic"), ("markdown-it-py", "markdown_it")):
            self.assertIn(f'"{package}=={pins[package]}"', wrapper)
            self.assertEqual(wrapper.count(f'{module}.__version__ == "{pins[package]}"'), 2)
        readiness = (ROOT / "codex/scripts/pr_gate_reply.py").read_text()
        self.assertIn(f"package.version != {pins['markdown-it-py']!r}", readiness)

    def test_hash_lock_covers_existing_pins_and_ruff(self):
        packages = self.locked_packages("codex-validation-ci.lock")
        hook = self.locked_packages("hook-toolchain.lock")
        direct_pins = self.validation_pins()
        self.assertEqual({name: packages.get(name) for name in direct_pins}, direct_pins)
        self.assertEqual({name: hook.get(name) for name in direct_pins}, direct_pins)
        ci_inputs = (ROOT / "requirements/codex-validation-ci.in").read_text().splitlines()
        self.assertIn("-r codex-validation.txt", ci_inputs)
        for requirement in ci_inputs:
            if requirement and not requirement.startswith(("#", "-r ")):
                name, version = requirement.split("==", 1)
                self.assertEqual(packages.get(name), version)
        ruff_version = tomllib.loads((ROOT / "home/private_dot_config/mise/config.toml").read_text())["tools"]["ruff"]
        self.assertEqual(packages.get("ruff"), ruff_version)
        self.assert_development_pins({**direct_pins, "ruff": ruff_version})

    def assert_development_pins(self, expected):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text())
        dev = project["dependency-groups"]["dev"]
        locked = tomllib.loads((ROOT / "uv.lock").read_text())["package"]
        versions = {row["name"]: row["version"] for row in locked}
        for name, version in expected.items():
            self.assertIn(f"{name}=={version}", dev)
            self.assertEqual(versions[name], version)


if __name__ == "__main__":
    unittest.main()
