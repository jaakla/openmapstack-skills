"""Clean fixture for the static security check: never imported or run."""
import subprocess

import yaml


def greet(name):
    # An argument list without a shell; Bandit rates this below the gate.
    return subprocess.run(["echo", name], check=False)


def load(text):
    return yaml.safe_load(text)
