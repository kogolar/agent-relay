# ADR-0035 Windows routing and preflight

- **Date** 2026-12-21
- **Status** Accepted
- **Decider** Codex

## Context

The Windows runner could not import `fcntl`. This blocked routing and preflight before they started. The runner also depends on POSIX process groups to stop workers and their child processes.

## Decision

Use `flock` on Unix and `msvcrt.locking` on Windows. The lock files keep their locations and names. On Windows, lock one byte at offset zero. Translate lock contention to the same `BlockingIOError` as Unix. The blocking lock waits until it can acquire the file.

Enable `route`, `preflight`, and `capabilities` on Windows. Provider status commands can run with a timeout. The runner stops the direct status process if the timeout expires. It uses temporary output files to avoid waiting on inherited pipes. Refuse worker execution and other commands on Windows before they start.

## Alternatives rejected

Removing locks would allow users to overwrite each other's local state. Starting workers on Windows without process-tree cancellation would leave child processes running after a stop request. Adding a platform-specific dependency for worker execution needs its own design and tests.

## Why

The original report concerns routing and preflight. Those features need imports and local state, but no worker process. Supporting them now fixes that report while keeping the worker cancellation contract.

## Consequences

The cache format stays at 1. Lock locations and record formats stay unchanged. Use platform-local caches, as Unix file locks and Windows byte-range locks have different semantics. The CI smoke tests exercise lock ownership between processes, version, routing, preflight and the Windows worker guard. A future record must specify and test Windows process-tree cancellation before enabling jobs on Windows.
