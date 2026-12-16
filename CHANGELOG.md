# Changelog

## 1.12.0

- Export DOCX tables using the print layout of an installed Word or Writer, with the portable converter available offline.
- Edit text on the PDF page, find matches, work with page thumbnails and save a separate copy. The text view keeps native Word table cells, merges and nested tables.
- Preserve all frames of multi-page image inputs and continue batch conversions after individual failures.
- Open the PDF produced by the converter directly in the editor. The dashboard follows the selected light or dark theme.

## 1.11.0 (2026-11-19)
- Installation and upgrade share one entry point on both platforms; backups and rollback for changed application files.
- Windows setup reuses existing Python/venv and checks new code before replacing the installed version.
- Nautilus dropzone is persistent after a conversion, with Linux duplicate-instance lock.
- Word-style editor preserves soft line breaks and removes unwanted paragraph spacing during DOCX save.
- Improved dark-theme contrast; added root installers, publishing documentation, CI templates and curated .gitignore.
- Existing conversion engine, PDF tools and user settings retained.

## 1.10.0
- Graphical installer source, separate zone icon, GNOME top-panel extension removal and publishing templates.

For historical details, consult prior tagged versions.
