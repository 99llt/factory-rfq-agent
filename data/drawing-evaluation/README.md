# Drawing evaluation data

This directory is the non-secret regression set for the drawing-understanding boundary.

Run the deterministic text-layer baseline:

```powershell
.\scripts\evaluate-drawings.ps1
```

On Windows, also exercise local page rendering and OCR:

```powershell
.\scripts\evaluate-drawings.ps1 -WithWindowsOcr
```

Each JSONL case is pinned by SHA-256 and records its license source. Files cannot escape this directory. `annotation_scope=sentinel` means only the listed fields are scored for recall; precision, F1, and whole-drawing exactness remain unavailable until the case has complete field-level annotation. Public evaluation cases must never be copied into a training split. Factory drawings belong in protected object storage after de-identification; Git should contain only their hash-addressed annotations, not customer files.

For every new internal case, label each unambiguous field separately (`kind`, `value`) and keep the owner's accept/edit/reject decision. Group all revisions and derived page crops from the same part into one split to prevent test leakage.
