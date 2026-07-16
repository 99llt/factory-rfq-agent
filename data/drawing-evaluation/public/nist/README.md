# NIST FTC-06 evaluation fixture

- Source: <https://www.nist.gov/document/nist-cad-model-ftc-06>
- Retrieved: 2026-07-16
- SHA-256: `501a976013cb1e2c13bfc998b5dfa010b064945a1f0a1eaa303a59d96ddc893c`
- Size: 167,608 bytes
- Use: immutable evaluation only; do not include it in model fine-tuning.
- Terms: NIST states that its PMI test cases, CAD models, and STEP files can be used without restriction. Attribution is appreciated; the NIST logo must not be used for promotion.

This fixture is a sentinel regression, not a completely annotated drawing. It checks real-world PDF extraction behavior, including rotated engineering text. Two expected fields are visibly present in the PDF text layer (`Rev D` and `UNITS: INCHES`); the third (`0.50 +/- 0.05`) sits in the graphical drawing area and measures the additional value contributed by OCR. Its result may be reported only as sentinel-field recall, never as whole-drawing accuracy.
