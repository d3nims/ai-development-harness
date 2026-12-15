# ADR 0002: Product direction and next task are repository-owned

- **Status:** Accepted

## Context

When product direction, current limitations, and the next recommended task exist only in chat history, later work can restart from stale assumptions or prioritize optional automation over an unclosed core-product gap.

## Decision

Maintain the product vision, reference architecture, roadmap, and current state as checked-in project memory. Agents consult these documents only when selecting roadmap work, evaluating product direction, changing scope or architecture, updating roadmap status, or continuing an unspecified next stage.

## Consequences

Bounded implementation and bug-fix tasks retain selective context loading. A merged roadmap item, material limitation, blocker, scope change, or changed primary recommendation updates `CURRENT_STATE.md` and, when applicable, `ROADMAP.md`.

## Related documents

- [PRODUCT_VISION.md](../PRODUCT_VISION.md)
- [CURRENT_STATE.md](../CURRENT_STATE.md)
- [ROADMAP.md](../ROADMAP.md)
