"""Public strategy-router surface backed by the explainable simulator."""

from .simulation import (
    SimulationDecision,
    StateEstimate,
    StrategySimulationResult,
    choose_strategy,
    default_rules,
    estimate_state_from_input,
    merge_rule_overrides,
    simulate_all_strategies,
    simulate_strategy,
)

__all__ = [
    "SimulationDecision",
    "StateEstimate",
    "StrategySimulationResult",
    "choose_strategy",
    "default_rules",
    "estimate_state_from_input",
    "merge_rule_overrides",
    "simulate_all_strategies",
    "simulate_strategy",
]
