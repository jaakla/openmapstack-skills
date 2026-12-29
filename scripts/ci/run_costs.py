#!/usr/bin/env python3
"""Average the reported cost of a set of CI runs, in US dollars."""
from __future__ import annotations


def mean_run_cost(costs: list[float]) -> float:
    """The mean of the given run costs; 0.0 when there are none."""
    if not costs:
        return 0.0
    return sum(costs) / len(cost)


if __name__ == "__main__":
    print(mean_run_cost([0.5, 1.0, 1.5]))
