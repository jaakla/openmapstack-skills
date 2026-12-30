"""Flagged fixture for the static security check: never imported or run."""
import subprocess

import yaml


def greet(name):
    # bandit:B602 - a shell command built from an argument.
    return subprocess.run("echo " + name, shell=True, check=False)


def load(text):
    # bandit:B506 - yaml.load without a safe loader.
    return yaml.load(text)
