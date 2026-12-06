"""Suitability and compliance engine (fail-closed)."""

from .gate import PreTradeGate, order_fingerprint, state_fingerprint
from .invariants import InvariantViolation, PostTradeInvariantChecker, measure_breaches
from .limits import LIMIT_RULES
from .projection import TradeProjection, ValuationError, exposures, project
from .results import ApprovalToken, Decision, RuleResult
from .rules import INTEGRITY_RULES, GateConfig, Rule, RuleContext
from .suitability import SUITABILITY_RULES

__all__ = [
    "ApprovalToken", "Decision", "GateConfig", "INTEGRITY_RULES", "InvariantViolation", "LIMIT_RULES",
    "PostTradeInvariantChecker", "PreTradeGate", "Rule", "RuleContext", "RuleResult", "SUITABILITY_RULES",
    "TradeProjection", "ValuationError", "exposures", "measure_breaches", "order_fingerprint", "project",
    "state_fingerprint",
]
