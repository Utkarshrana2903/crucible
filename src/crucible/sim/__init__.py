"""Milestone 6 — Multi-Role World Simulation package for Crucible."""

from crucible.sim.roles import (
    infer_role_catalog,
    load_or_infer_role_catalog,
)
from crucible.sim.schemas import (
    ActionMapping,
    ActorRecord,
    ActorStatus,
    RoleCatalog,
    RoleDefinition,
    RoleEvidenceType,
    SimRunManifest,
    SimTargetGuardrail,
    WorkflowDefinition,
    WorkflowStepSpec,
    WorldEvent,
    WorldEventStatus,
)

__all__ = [
    "ActionMapping",
    "ActorRecord",
    "ActorStatus",
    "RoleCatalog",
    "RoleDefinition",
    "RoleEvidenceType",
    "SimRunManifest",
    "SimTargetGuardrail",
    "WorkflowDefinition",
    "WorkflowStepSpec",
    "WorldEvent",
    "WorldEventStatus",
    "infer_role_catalog",
    "load_or_infer_role_catalog",
]