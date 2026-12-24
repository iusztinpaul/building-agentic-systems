**Verification cost: $?** (verify-memory: ? runs, $?; verify-formally: ?)

<!--
The cost line stays first. Sum the `cost` of every `verify-memory` run made for this PR, failed ones
included, and update it after each new run. `verify-formally` calls no paid API, so it is $0. Name
what the sum leaves out, such as Bright Data or a run whose cost was not measured.
Good: **Verification cost: $0.0008** (verify-memory: 2 runs, $0.0008; verify-formally: not needed, $0)
Good, docs only: **Verification cost: $0** (docs only, nothing run)
Bad: the cost of the last run alone.

Title: `type(scope): subject`. Body: under 40 lines. Drop empty sections and these comments.
-->

## Why

<!-- The goal and the problem. End with `Closes #<n>` when an issue exists. -->

## What changed

## Scope

<!-- What you left out on purpose. -->

## Tradeoffs

<!-- Only the rejected options that a reviewer would ask about. -->

## Blast Radius

<!-- What this could break outside the diff, and what shows that it does not. -->

## Verification

<!--
One line per check or acceptance criterion: the command and its result, every WARN, and what you did
not run.
Good: `make memory-tests`: 2285 passed, with the new `test_comma_grouped_number`.
Bad: all criteria met.
-->
