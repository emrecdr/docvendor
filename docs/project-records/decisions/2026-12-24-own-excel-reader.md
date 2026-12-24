---
title: "Read Excel files with our own small reader on lxml, not with a spreadsheet library"
status: accepted
date: 2026-12-24
applies_to:
  - "src/docvendor/adapters/sources/local/excel_*.py"
  - "pyproject.toml"
rejected:
  - "MarkItDown for Excel - it wrote NaN for empty cells in 136 of 166 test files, lost links that a formula builds, and needs pandas"
  - "openpyxl - a file in the strict format gives no sheets and only a warning, it has no number formats as text, and its last release is from June 2024"
  - "python-calamine - it drops error values and gives no number formats"
revisit_when: "openpyxl (3.1.5 now) has a new release that reads strict files, or docvendor must read .xls or .xlsb files"
supersedes: []
superseded_by:
---

## Context

`docvendor fetch` converts downloaded Office files. The migration also has Excel files. A conversion that loses content without a message is the worst result. The decision `2026-12-22-optional-markitdown` covers Word, PowerPoint and PDF files, and it stays as it is.

## Decision

`excel_sheets.py` reads the XML of an `.xlsx` file with `lxml` and writes one Markdown table for each sheet. `excel_formats.py` finds the text that Excel shows for a number. `lxml` is already in the extra `docvendor[office]`, so there is no new package. The report names what a table cannot show.

The reader does not guess. A number format that it does not know gives the plain value and a line in the report.

## Alternatives

MarkItDown was tried on public files. Its Excel converter reads the values with pandas, so it knows no formats, hidden sheets or merged cells.

`openpyxl` was tried as a full draft. On 438 realistic public files, both drafts gave the same text except in a few cells. `openpyxl` needs less code for the reading. The number formats, the table and the report are our own code in both cases, and they are the largest part.

`python-calamine` was tried on small files only.

## Consequences

The reader is our own code, about as much as the Word repair. An unusual file can show a case that it does not know. Three things make this visible: the word check compares the file with the result, a missing part stops the conversion, and unknown formats are reported.

On the 438 files, 99.5 % of the compared cells were equal to the export of LibreOffice, without dates. The remaining cells that we looked at were mostly formulas that LibreOffice calculated again. 8,450 dates and times were equal to `openpyxl`.

`.xls`, `.xlsb` and `.xlsm` files are refused. The colour of a cell with a value is not reported.
