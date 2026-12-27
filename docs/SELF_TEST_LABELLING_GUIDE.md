# Labelling guide: why does a model-written test reject the reference solution?

Sheet: `benchmarks/self_test/run1-round1-asserts/labelling_sheet.csv`, 30 cases. Fill in the `label`
column with exactly one label from the list below; the spelling must match. Use `comment` for anything
worth noting. Work alone, and don't discuss cases with the other labeller until both sheets are done.

## What each row shows

| Column | Meaning |
|---|---|
| `problem` | The HumanEval problem text: the function signature, docstring and examples. This is all the model saw. |
| `assert` | One test line the model wrote. It fails when run against the official reference solution. |
| `expected_value` | What the assert expects: its right-hand side as the model wrote it. A leading `!=`, `<` etc. shows a comparison other than `==`. |
| `reference_output` | What the official reference solution actually returns for the assert's call. It was computed in a sandbox. `raises: …` means the reference raised an error. |
| `suite` | A: the model wrote the test from the problem alone. B: it had also seen its own solution. |

Judge each case against the **problem text**. The reference solution is evidence, not the final
authority.

## Labels

| Label | Use when |
|---|---|
| `wrong expected value` | The model understood the task, but its expected value is wrong for this input: an arithmetic or counting slip, a mis-traced example, or a garbled string or list. |
| `exact float comparison` | The expected value is right up to floating-point rounding, but the assert compares floats with `==`. |
| `invalid input` | The input breaks the problem's stated or clearly implied preconditions (wrong type, empty where non-empty is required, out of range). The problem doesn't define a right answer for it. |
| `misread problem` | The expected value follows a different rule from the one the problem describes, for example the wrong sort key, a step left out, or the wrong quantity counted. |
| `reference solution wrong` | By the problem text the assert is correct, and the reference solution returns the wrong value. |
| `harness or parser fault` | The assert as written would pass, but the reported reference output or the shown assert looks garbled or mismatched. This points to a fault in how the test was extracted or run. |
| `other` | None of the above fits. Explain in `comment`. |

## Tie-breaking

* **Misread problem vs wrong expected value:** if you can name the different rule the model applied, use
  `misread problem`. If the expected value is just a mistaken computation of the right rule, use
  `wrong expected value`.
* **Invalid input vs the other labels:** decide `invalid input` first. If the input is invalid, the
  expected value doesn't matter.
* **Reference solution wrong:** use it only when the problem text clearly supports the model's expected
  value. If the text is ambiguous, prefer `other` and explain the ambiguity.
* **Several reasons:** if more than one label applies, pick the one that explains the failure, and
  mention the rest in `comment`.

## Agreement

When both sheets are complete, run:

```bash
.venv/bin/python evaluation/self_test/labelling.py agree sheet1.csv sheet2.csv
```

It reports percent agreement, chance-corrected agreement (Cohen's kappa) and the list of disagreements.
Only cases labelled in both sheets are compared.
