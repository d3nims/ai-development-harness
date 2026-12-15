# ADR 0001: Generic harness baseline is the primary product

- **Status:** Accepted

## Context

The repository can describe or later support direct-agent execution and delivery automation, but those operations can obscure the original need: a reusable, project-neutral baseline that replaces copying and rewriting complete guidance sets from earlier projects.

## Decision

The primary product is the Generic Development Harness: Generic Core, optional Profiles, inspection-backed project-local Adaptation, planning, reviewable installation, readiness, provenance, and safe lifecycle evolution. Agent-operation automation is an optional extension, not a core-product completion criterion.

## Consequences

Roadmap Track A has priority over optional operations. A host delivery runner, direct-agent runner, or central orchestrator requires separate scope and approval and cannot be used to claim that the core product is complete.

## Related documents

- [PRODUCT_VISION.md](../PRODUCT_VISION.md)
- [REFERENCE_ARCHITECTURE.md](../REFERENCE_ARCHITECTURE.md)
- [ROADMAP.md](../ROADMAP.md)
