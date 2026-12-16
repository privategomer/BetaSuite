import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/installers.yml"
DIGEST = "sha256:" + "a" * 64

CONTAINER_STUB = """
import json
import os
from pathlib import Path
import sys

tool = Path(sys.argv[0]).name
args = sys.argv[1:]
config = None
if args[0] == "--config":
    config = Path(args[1])
    args = args[2:]
with open(os.environ["CALLS"], "a") as log:
    print(f"{tool} {args[0]}", file=log)

if args[0] == "pull":
    if tool == "docker":
        assert config is not None
        assert config.stat().st_mode & 0o777 == 0o700
        auth = config / "config.json"
        expected = {"auths": {"https://index.docker.io/v1/": {}}}
        assert args == ["pull", "--platform", "linux/amd64", os.environ["TAG"]]
        assert config != Path(os.environ["DOCKER_CONFIG"])
    else:
        assert args[1] == "--authfile"
        auth = Path(args[2])
        assert auth.stat().st_mode & 0o777 == 0o600
        assert auth != Path(os.environ["REGISTRY_AUTH_FILE"])
        expected = {"auths": {}}
        assert args[3:] == [os.environ["RESOLVED"]]
    assert auth.resolve().is_relative_to(Path(os.environ["RUNNER_TEMP"]).resolve())
    assert json.loads(auth.read_text()) == expected
    if tool == os.environ.get("FAIL_PULL"):
        sys.exit(42)
elif args[0] == "image":
    assert tool == "docker"
    assert args == ["image", "inspect", "--format", "{{index .RepoDigests 0}}", os.environ["TAG"]]
    print("canonical/repo@" + os.environ["RESOLVED"].split("@")[1])
elif args[0] == "run":
    assert "--rm" in args and "--pull=never" in args
    phase = args[-2]
    assert args[-5:] == [
        os.environ["RESOLVED"], "bash", "/transfer/installer_ci_linux.sh",
        phase, os.environ["BUNDLE"],
    ]
    if phase == "build":
        assert tool == "docker"
        assert os.environ["INSTALLER_BUILD_IMAGE"] == os.environ["RESOLVED"]
    else:
        assert phase == "smoke" and tool == os.environ["SMOKE_RUNNER"]
        assert os.environ["RUNNER_TEMP"] + "/installer-transfer:/transfer:ro" in args
else:
    raise AssertionError(args)
"""


class InstallerLinuxPullTest(unittest.TestCase):
    def setUp(self):
        self.scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))
        bin_dir = self.scratch / "bin"
        bin_dir.mkdir()
        for tool in ("docker", "podman", "node", "rustup"):
            stub = bin_dir / tool
            stub.write_text(f"#!{sys.executable}\n{CONTAINER_STUB}", encoding="utf-8")
            stub.chmod(0o755)
        self.env = {
            "PATH": str(bin_dir) + os.pathsep + os.defpath,
            "HOME": str(self.scratch / "home"),
            "DOCKER_CONFIG": str(self.scratch / "inherited-docker"),
            "REGISTRY_AUTH_FILE": str(self.scratch / "inherited-auth.json"),
            "XDG_CONFIG_HOME": str(self.scratch / "config"),
            "XDG_RUNTIME_DIR": str(self.scratch / "runtime"),
            "GITHUB_WORKSPACE": str(ROOT),
        }
        self.inherited = {}
        for path in (
            Path(self.env["HOME"]) / ".docker/config.json",
            Path(self.env["DOCKER_CONFIG"]) / "config.json",
            Path(self.env["REGISTRY_AUTH_FILE"]),
            Path(self.env["XDG_CONFIG_HOME"]) / "containers/auth.json",
            Path(self.env["XDG_RUNTIME_DIR"]) / "containers/auth.json",
        ):
            path.parent.mkdir(parents=True, exist_ok=True)
            self.inherited[path] = '{"credsStore":"blocked","auths":{"docker.io":{"auth":"dGVzdDp0ZXN0"}}}'
            path.write_text(self.inherited[path], encoding="utf-8")

    def run_attempt(self, bundle, tag, smoke_runner, fail_pull=""):
        runner = Path(tempfile.mkdtemp(dir=self.scratch))
        calls = runner / "calls"
        github_env = runner / "github-env"
        resolved = tag.rsplit(":", 1)[0] + "@" + DIGEST
        env = dict(self.env, RUNNER_TEMP=str(runner), CALLS=str(calls),
                   GITHUB_ENV=str(github_env), TAG=tag, IMAGE=tag, RESOLVED=resolved,
                   BUNDLE=bundle, SMOKE_RUNNER=smoke_runner, FAIL_PULL=fail_pull)
        linux = WORKFLOW.read_text(encoding="utf-8").split("\n  linux:\n", 1)[1].split("\n  windows:\n", 1)[0]
        self.assertIn(f"            image: {tag}\n"
                      f"            bundle: {bundle}\n"
                      f"            smoke-runner: {smoke_runner}\n", linux)
        build, smoke = self.pull_steps(linux)
        result = subprocess.run(["bash", "-e", "-c", textwrap.dedent(build)], cwd=ROOT,
                                env=env, capture_output=True, text=True, timeout=10)
        expected = ["docker pull"]
        if fail_pull == "docker":
            self.assertEqual(result.returncode, 42, result.stderr)
            self.assertFalse(github_env.exists())
        else:
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(github_env.read_text(encoding="utf-8"), f"IMAGE={resolved}\n")
            expected += ["docker image", "docker run"]
            env["IMAGE"] = resolved
            result = subprocess.run(["bash", "-e", "-c", textwrap.dedent(smoke)], cwd=ROOT,
                                    env=env, capture_output=True, text=True, timeout=10)
            if smoke_runner == "podman":
                expected.append("podman pull")
            self.assertEqual(result.returncode, 42 if fail_pull else 0, result.stderr)
            if not fail_pull:
                expected.append(f"{smoke_runner} run")
        self.assertEqual(calls.read_text(encoding="utf-8").splitlines(), expected)
        self.assertEqual(sorted(path.name for path in runner.iterdir()),
                         sorted(["calls", "installer-transfer"] + (["github-env"] if github_env.exists() else [])))
        for path, original in self.inherited.items():
            self.assertEqual(path.read_text(encoding="utf-8"), original)

    def pull_steps(self, linux):
        steps = re.split(r"(?m)^      - ", linux)
        positions = []
        scripts = []
        for name in (
            "Build and stage the native package locally",
            "Install and exercise the staged package in a fresh container",
        ):
            matches = [index for index, step in enumerate(steps)
                       if step.splitlines()[0] == f"name: {name}"]
            self.assertEqual(len(matches), 1, name)
            positions.append(matches[0])
            blocks = re.findall(r"(?m)^        run: \|\n((?:^          .*\n|^\n)+)",
                                steps[matches[0]])
            self.assertEqual(len(blocks), 1, name)
            self.assertTrue(any(line.strip() and not line.lstrip().startswith("#")
                                for line in blocks[0].splitlines()), name)
            scripts.append(blocks[0])
        self.assertLess(*positions, "Build must precede smoke")
        return scripts

    def test_ubuntu_pull_failure_and_successful_reruns(self):
        target = ("deb", "ubuntu:24.04", "docker")
        self.run_attempt(*target, fail_pull="docker")
        self.run_attempt(*target)
        self.run_attempt(*target)

    def test_fedora_pull_failures_and_successful_reruns(self):
        target = ("rpm", "docker.io/library/fedora:44", "podman")
        self.run_attempt(*target, fail_pull="docker")
        self.run_attempt(*target, fail_pull="podman")
        self.run_attempt(*target)
        self.run_attempt(*target)
