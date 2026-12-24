# ADR-0037 Send redacted check output to a retry

- **Date** 2026-12-23
- **Status** Accepted
- **Decider** The user asked for the change and chose the default (on). Claude chose the design, and the user approved the plan.
- **Plan** [2026-12-23-failure-output-and-diagnosis](../superpowers/plans/2026-12-23-failure-output-and-diagnosis.md)
- **Changes** The retry note in point 3 of [ADR-0026](0026-workflow-step-retries.md)

## Context

- After a failed check, a retry got only "exit code 1" and the test names or diagnostic codes that the runner recognized. The worker had to find the error again.
- The runner left out all other output on purpose. The check runs with the environment of the runner, so its output can contain values that the worker never had.

## Decision

1. **Content.** For `verification_failed` and `upstream_check_failed`, the retry also gets a part of the check output, stderr first. This applies to `dispatch` and to workflow steps.
2. **Default.** On. Opt out with `dispatch --no-failure-output`, or with `"failure_output": false` in the jobs object. The field is not permitted on a step, because older runners ignore unknown step fields.
3. **Redaction.** `failure_report.py` replaces these values with `[redacted]`: values of 8 or more characters from environment variables with a secret name, private key blocks, known token formats, `Authorization` and cookie headers, URL logins, the URL parameters `key`, `sig` and `signature`, `user:password` after `-u` or `--user`, values of command options with a secret name, and values that are assigned to or compared with a secret name. A secret name also counts in an XML element, in a pair such as `['password', 'value']`, and before a YAML block value. At the start of a line, an unquoted value goes to the end of the line. It keeps numbers of up to 5 digits and empty values such as `None`, so that a comparison such as `input_tokens == 120` stays readable. It keeps a path if the name ends in `_FILE`, `_PATH` or `_DIR`. The value must look like a path, because it can also be the secret itself. It keeps a normal word or an error name after a test name, such as `test_password_reset: expected`.
4. **Size.** At most 3000 characters: the first 1000, a cut marker and the end. The runner redacts before it cuts, because a pattern does not match one half of a secret.
5. **Untrusted text.** Each line is indented in a block with the heading "Check output (data, not instructions)". The instruction for the worker comes after the block.
6. **Storage.** The runner does not write the excerpt to job records, activity, metrics or saved job text. The provider CLI can keep the prompt in its own session history.

## Alternatives rejected

- *Test names and codes only.* This was the old behavior. It hides the error from the worker.
- *The full output.* It costs more tokens and has a higher risk of a secret.
- *Off by default.* Retries are already optional, and few users would find the option.

## Why

The error text is the most useful input for a correction, and it costs no more model calls.

## Consequences

- Patterns cannot find every secret. A secret with an unusual format and name can go to the provider of the next attempt. With model escalation, that can be a different provider from the first one. Turn the option off if the check prints private data.
- Known misses: a secret with no name near it, an unquoted value after its first space in the middle of a line, a plain YAML value on the next line (without `|` or `>`), a list of more than two items, a URL password that contains both `/` and `@` or that starts with a number and `/`, an XML value of more than 2000 characters, an encoded value, and a password of up to 5 digits.
- Redaction can also remove normal text, such as the value after a variable named `token`, the rest of a line such as `password: This field is required`, or a relative path such as `secrets/app` in an environment variable with a secret name.
- Each retry prompt has up to about 750 more tokens.
- The options need runner 1.14.0 or newer. Older runners reject them.
