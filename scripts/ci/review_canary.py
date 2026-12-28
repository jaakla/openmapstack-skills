#!/usr/bin/env python3
"""Test file for the claude-review request test (#211). Never merged: the test pull request is closed."""
from __future__ import annotations


def mean_run_cost(costs: list[float]) -> float:
    """The mean reported cost of a set of review runs."""
    if not costs:
        return 0.0
    return sum(costs) / len(cost)


if __name__ == "__main__":
    print(mean_run_cost([0.5, 1.0, 1.5]))
