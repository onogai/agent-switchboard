"""Bounded local subprocess calls for Host infrastructure inspection."""
import subprocess

from .deployment_config import InstallError


def command(*args, check=True):
    try:
        result = subprocess.run(args, text=True, capture_output=True,
                                timeout=20, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise InstallError("Cannot execute local Host infrastructure command: " + args[0]) from exc
    if check and result.returncode:
        raise InstallError("Host infrastructure command failed: " + " ".join(args[:4])
                           + "; verify local Docker access")
    return result


