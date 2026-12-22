"""Redeploy one service at a given image tag through Docker Compose (Member 3).

Why Compose and not the Docker SDK: the compose file is the single definition of how a service
is run (network, env, ports, limits, health check, restart policy). Recreating a container from
the SDK would mean re-implementing all of that and drifting from it.

This is the ONLY place in executor/ that starts a process, and it is deliberately narrow:
  * the command is a fixed list (never a shell, never a string) - shell=False
  * the only variable parts are a service name from a 2-entry allowlist and an image tag that
    must match [A-Za-z0-9_.-]{1,64} and come from configuration, never from an agent
  * it can only do `up -d --no-deps --no-build --pull never <service>`: no `down`, no `rm`,
    no volumes, no builds, no pulls
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
COMPOSE_FILE = Path("infrastructure") / "docker-compose.yml"
ENV_FILE = Path(".env")
TAG_PATTERN = re.compile(r"[A-Za-z0-9_.\-]{1,64}")

# service -> (compose variable that selects the deployed tag, variable holding the KNOWN-GOOD tag,
#             default known-good tag, image repository)
DEPLOYABLE = {
    "banking-api": ("API_IMAGE_TAG", "KNOWN_GOOD_API_TAG", "1.0.0", "sentinelops/banking-api"),
    "payment-worker": ("WORKER_IMAGE_TAG", "KNOWN_GOOD_WORKER_TAG", "1.0.0", "sentinelops/payment-worker"),
}
OVERRIDES_VARIABLE = "SENTINELOPS_COMPOSE_OVERRIDES"   # e.g. infrastructure/docker-compose.stubs.yml (dev only)


class ComposeError(Exception):
    pass


class ComposeOps:
    def __init__(self, runner=subprocess.run, timeout: float = 180.0, repo_root: Path = REPO_ROOT):
        self._run, self.timeout, self.root = runner, timeout, Path(repo_root)

    def known_good(self, service: str) -> tuple[str, str]:
        """(known-good tag, image reference) for a deployable service. Raises ComposeError."""
        if service not in DEPLOYABLE:
            raise ComposeError("Rollback is not available for this service.")
        _, tag_var, default, repo = DEPLOYABLE[service]
        tag = os.environ.get(tag_var, default)
        if not TAG_PATTERN.fullmatch(tag):
            raise ComposeError("The configured known-good version is not a valid tag.")
        return tag, f"{repo}:{tag}"

    def _overrides(self) -> list[str]:
        files = []
        for raw in filter(None, (os.environ.get(OVERRIDES_VARIABLE) or "").split(",")):
            path = (self.root / raw.strip()).resolve()
            if self.root.resolve() not in path.parents or not path.is_file() or path.suffix not in (".yml", ".yaml"):
                raise ComposeError("A compose override file is invalid.")
            files += ["-f", str(path)]
        return files

    def command(self, service: str) -> list[str]:
        if service not in DEPLOYABLE:
            raise ComposeError("Rollback is not available for this service.")
        return ["docker", "compose",
                "--env-file", str(self.root / ENV_FILE),
                "-f", str(self.root / COMPOSE_FILE), *self._overrides(),
                "up", "-d", "--no-deps", "--no-build", "--pull", "never", service]

    def deploy(self, service: str, tag: str) -> tuple[bool, str]:
        """Recreate `service` from image tag `tag` (which must already exist locally)."""
        if not TAG_PATTERN.fullmatch(tag or ""):
            return False, "Invalid image tag."
        command = self.command(service)
        env = {**os.environ, DEPLOYABLE[service][0]: tag}      # process env beats .env in compose
        try:
            done = self._run(command, cwd=self.root, env=env, capture_output=True, text=True,
                             timeout=self.timeout, shell=False, check=False)
        except subprocess.TimeoutExpired:
            return False, "Redeploy timed out."
        except OSError:
            return False, "Docker Compose could not be started."
        if done.returncode != 0:
            return False, f"Redeploy failed (compose exit code {done.returncode})."
        return True, f"{service} redeployed at {tag}"
