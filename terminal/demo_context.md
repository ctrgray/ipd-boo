# Bundled demo: project briefing

This is the briefing shipped with the ipd-boo tutorial. It describes the made-up project that `terminal/demo.py` stands in for, so you can try `project` and see how `ask` uses a briefing. Nothing here describes a real system.

## Purpose

The demo is a tiny "order summary" job. It takes a list of records, each with a `name` and a numeric `value`, and reports the values, their subtotal and a scaled total. A real project would be a pipeline with many stages; this one has a single stage so every intermediate value can be inspected.

## Pipeline stages

1. `main` builds two synthetic records: `alpha` (value 2) and `beta` (value 3). With `--fail`, beta's value becomes the string `"invalid"` so you can watch the failure happen.
2. `summarize(records, scale=2)` extracts the values, sums them into `subtotal`, and calls `multiply(subtotal, scale)` to get `total`.
3. `multiply(value, factor)` is a plain product.
4. `main` prints the result dict.

## Expected observations

- Before the call: `records` is a list of two dicts.
- After stepping through: `values == [2, 3]`, `subtotal == 5`, `total == 10`.
- With `--fail`: `sum` raises a `TypeError` because a string cannot be added to an int.

## Design choices

- The scale is passed as an argument, not read from configuration, so you can see it enter `multiply`.
- The pause (`# DEBUG_START`) sits just before `summarize`, with inputs ready, so `s` steps into the real implementation.

## How this differs from real use

A briefing for a real walkthrough is written from the project itself: its purpose, stages, statistical or design choices, and how the example differs from normal operation. It describes intent, not live state; the debugger's snapshot supplies the current values. Try asking "Why is the total twice the subtotal?" or "What would happen if scale were 0?" and compare the answers with and without this briefing (`project` shows what is attached).
