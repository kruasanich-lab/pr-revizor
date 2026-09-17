# Baseline Review Rules

These rules apply when the skills do not say otherwise. If a skill contradicts a baseline rule,
follow the skill. Use the rule id in `rule_id` when a finding comes from a baseline rule.

## Architecture

- ARCH-1: Controllers must not access repositories directly.
- ARCH-2: Controllers contain transport-level logic only.
- ARCH-3: Business rules belong in application services or use cases.
- ARCH-4: Repositories must not call external HTTP services.
- ARCH-5: Cross-service communication must use documented clients or events.

## Kotlin

- KT-1: Avoid `!!` unless a documented invariant guarantees non-nullability.
- KT-2: Do not swallow exceptions.
- KT-3: Do not use `runCatching` to silently hide business failures.
- KT-4: Do not perform blocking IO inside suspend functions without an explicit dispatcher.
- KT-5: Prefer immutable data structures.
- KT-6: Be careful with JPA entities and data classes.
- KT-7: Preserve timezone and precision semantics for date/time values.

## Spring

- SPRING-1: Transaction boundaries belong to application services.
- SPRING-2: Do not put external network calls inside long database transactions.
- SPRING-3: Check Spring proxy and self-invocation behaviour for transactional methods.
- SPRING-4: Validate public input at the API boundary.
- SPRING-5: Use the standard project error response format.
- SPRING-6: Do not expose secrets through Actuator, exceptions, or logs.

## Database

- DB-1: Migrations must support rolling deployments.
- DB-2: Adding a non-null column requires a backward-compatible migration strategy.
- DB-3: New queries must be checked for suitable indexes.
- DB-4: Handle optimistic locking and duplicate key scenarios explicitly.

## Kafka

- KAFKA-1: Consumers must be idempotent.
- KAFKA-2: Offset acknowledgement must not happen before successful processing.
- KAFKA-3: Event schema changes must preserve consumer compatibility.
- KAFKA-4: Consider the gap between database commit and event publication.
- KAFKA-5: Retry behaviour must not create duplicate business operations.

## Review Policy

- POLICY-1: Report only actionable findings.
- POLICY-2: Prefer one precise finding over several overlapping findings.
- POLICY-3: Do not report hypothetical issues without an execution path.
