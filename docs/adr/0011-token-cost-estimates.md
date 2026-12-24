# ADR-0011 Estimate model costs from recorded tokens

- **Date** 2026-12-14
- **Status** Accepted. [ADR-0043](0043-cached-input-estimates.md) replaces the rule for cached input.
- **Decider** Codex

## Context

Some providers report token counts without a dollar cost. The runner already has a local catalog of estimated input and output rates.

## Decision

Store a separate estimate when an attempt has no reported cost, the catalog has both rates, and the saved input and output counts are positive. Multiply the recorded totals by the catalog rates. Keep the two rates with the estimate. Use the same rule to display estimates for eligible old records without rewriting their files. Use the cost reported by the provider for budget checks.

## Alternatives rejected

Treating a missing cost as zero would understate usage. Storing an estimate in the reported cost field would change budget and retry checks. The local catalog has no rates for cache discounts or account plans.

## Why

The local rates are already available to the runner. Keeping the estimate and its rates together makes the calculation visible. Keeping reported costs separate preserves their original meaning.

## Consequences

Estimates use base input and output rates. They do not model cache discounts or subscription charges. A zero or missing token count leaves the estimate unknown. Older records use the current catalog until a saved estimate is available. To roll back, remove estimate calculation and display. The optional fields in saved records can remain.
