"""Append-only, tamper-evident audit trail."""

from .trail import AuditEvent, AuditIntegrityError, AuditTrail, canonical_json

__all__ = ["AuditEvent", "AuditIntegrityError", "AuditTrail", "canonical_json"]
