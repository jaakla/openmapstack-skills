#!/usr/bin/env python3
"""Average the reported cost of a set of CI runs, in US dollars, and compare it with a budget."""
from __future__ import annotations


def mean_run_cost(costs: list[float]) -> float:
    """The mean of the given run costs; 0.0 when there are none."""
    if not costs:
        return 0.0
    return sum(costs) / len(costs)


def amount_over_budget(costs: list[float], budget: float) -> float:
    """How much the total of the given run costs exceeds the budget; 0.0 when it does not."""
    total = sum(costs)
    return max(0.0, budget - total)


if __name__ == "__main__":
    print(mean_run_cost([0.5, 1.0, 1.5]))
    print(amount_over_budget([2.0, 3.0], 4.5))
