# ADR-0043 Use the cached input price in cost estimates

- **Date** 2026-12-24
- **Status** Accepted. Replaces the part of [ADR-0011](0011-token-cost-estimates.md) that ignores cache discounts.
- **Decider** Claude
- **Related** [ADR-0011](0011-token-cost-estimates.md), [ADR-0044](0044-usage-report.md)

## Context

ADR-0011 multiplies all input tokens by the base input rate. An agent sends its conversation again on each turn, so most input comes from the provider cache. In the job records that we checked, more than 90% of the input was cached input. The provider sells it for a small part of the base rate. For one Codex model, the old estimate was about seven times too high. A report with the old estimate would give wrong advice about the cost of a model.

## Decision

1. `models.json` can hold `cached_input_per_1m` for a model. The rates come from the public price pages of [OpenAI](https://developers.openai.com/api/docs/pricing) and [Google](https://ai.google.dev/gemini-api/docs/pricing).
2. The estimate uses this rate for the cached part of the input and the base rate for the rest. A cached count that is larger than the input count is limited to the input count.
3. A model without a cached rate keeps the rule of ADR-0011. Claude has no cached rate in the catalog, because Claude Code reports its own cost.
4. A saved estimate that has no cached rate is calculated again when it is shown, if its input rate is still the rate in the catalog. The record on disk does not change.
5. Budgets continue to use only the cost that the provider reported.

## Alternatives rejected

- Keep the base rate and add a note. The error is larger than the cost, so a note does not help.
- Rewrite the old records. A display rule gives the same result and has no migration risk.
- Use one fixed discount for all models. The discount is not the same for each provider.

## Why

The runner already saves the cached token count. Only the rate was missing.

## Consequences

Estimates become smaller and nearer to the invoice. They use the rates for short context. They do not include higher rates for long context, the price of cache storage, or the discounts of an account. A price change needs an edit of `models.json`. To roll back, remove `cached_input_per_1m` from the catalog.
