---
title: "One way of testing misses faults in the escape of typed text"
status: active
date: 2026-12-29
applies_to:
  - "src/docvendor/adapters/typed_marks.py"
rule: "After a change here, convert random whole Word and slide files, read the result with a real Markdown parser, and also read the code. Neither finds all faults alone. A random test finds only the forms that its texts and its parser know."
revisit_by: 2027-06-27
---

## What happened

- 2026-12-24, commit be31dd4: a random test with a new seed found a live link that no review had reported. A line break in a formula could start `[label]: address`.
- The next review read the code. It found that the Word converter can choose other parts of a file than docvendor. No random test had found that.
- 2026-12-29, commit ba20957: a review found four more forms: a typed `[^1]`, the start of a note, `$` in an address, and two empty formulas. The random test had no such texts, and its parser knows no notes and no formulas.
- Measured on 2026-12-29: we removed eight rules from the code, one at a time. The random test found five, each in less than ten seconds, and one of them only after we added its text and a check for it. It missed three in about 500 Word files. The existing tests found all eight.

## Why

A mark is live or not because of its neighbours in the final text. There are too many combinations to read. But a random test cannot invent a new kind of text, such as a note.

So test a change in this way:

1. Build files from random pieces with `make_docx` and `python-pptx`: single marks, halves of a link, line breaks, invisible characters. Put them in runs, table cells, symbols, formulas, notes and picture texts.
2. Convert them with `convert_office_file`, and read the result with `rendered_tokens` of `tests/office_files.py`. Only links, images and tags of the converter may be live. The typed text must still be there.
3. Add each new form to the pieces, and to the check when the parser does not know it.
4. Remove one rule first. The random test must find that. Then use new seeds.
5. A typed mark that changes only the look stays as it is, such as `> `, `- `, `~~` or a code fence. This is intended, because `source.md` still has each character.

## Can a machine catch it?

In part. `tests/adapters/test_typed_marks.py` and `tests/adapters/local/test_word_repair.py` catch the return of each known fault. A random test with a fixed seed can live in `tests/`, but it is not built. It would mostly repeat these tests, because a new fault needs new seeds and a longer run. No machine sees that the pieces lack a new form.
