"""Bounded local subprocess calls for Host infrastructure inspection/enforcement."""
import os
import subprocess

from .deployment_config import InstallError


def command(*args, privileged=False, check=True):
    prefix = ["sudo", "-n", "--"] if privileged and os.geteuid() != 0 else []
    try:
        result = subprocess.run([*prefix, *args], text=True, capture_output=True,
                                timeout=20, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise InstallError("Cannot execute local Host infrastructure command: " + args[0]) from exc
    if check and result.returncode:
        raise InstallError("Host infrastructure command failed: " + " ".join(args[:4])
                           + "; verify local rootful Docker and sudo -n firewall privileges")
    return result


