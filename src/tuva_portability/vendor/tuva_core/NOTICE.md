# Vendored from Tuva Core

`portability_lint.py` and `portability_rules.yml` are copied unmodified from
https://github.com/tuva-health/tuva-core at tag v1.0.0 (commit 131d12a,
`scripts/`). They are licensed under the Apache License 2.0; see `LICENSE` in
this folder. Copyright The Tuva Project.

tuva-portability imports the linter as a library (`load_rules`, `scan_paths`)
and does not change it. When the repo being checked carries its own
`scripts/portability_lint.py` and `scripts/portability_rules.yml` (Tuva Core
itself), that copy and its baseline are used instead of this one.

To refresh: copy both files from a newer Tuva Core tag and update the commit above.
