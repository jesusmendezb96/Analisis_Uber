"""
Regression test for the recurring "blank PDF" bug.

This bug has bitten us 3 times in 4 months. Each time the symptom is the
same: HTMLs look fine, PDFs render blank or with invisible text. Root cause
each time has been external @font-face from Uber's CDN not loading before
PDF rendering, and/or prefers-color-scheme:dark CSS painting white-on-white.

Run manually before any release / after changes to:
  - parser.py (changes HTML extraction)
  - generar_reintegros.py (changes PDF rendering pipeline)
  - playwright version bumps

Usage:
    python -m tests.test_pdf_generation

Exits 0 if all sample PDFs pass size + text sanity checks. Non-zero otherwise.
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from parser import _extract_html_from_eml
from generar_reintegros import convert_htmls_to_pdfs, _is_suspect_pdf


def _pick_sample_emls(receipts_dir, want=3):
    """Pick a few .eml files that should produce real receipts (not promos)."""
    emls = sorted(p for p in receipts_dir.glob('*.eml')
                  if 'Tu viaje' in p.name and 'precio' not in p.name.lower())
    return emls[:want]


def main():
    receipts = Path(__file__).parent.parent / 'receipts'
    if not receipts.exists():
        print(f"[SKIP] No hay carpeta {receipts}/ con .eml de muestra")
        return 0

    samples = _pick_sample_emls(receipts)
    if not samples:
        print(f"[SKIP] No hay .eml de muestra en {receipts}/")
        return 0

    print(f"Generando PDFs de prueba para {len(samples)} recibos...")

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        pairs = []
        for i, eml in enumerate(samples):
            html, _ = _extract_html_from_eml(str(eml))
            if not html:
                print(f"  [SKIP] {eml.name}: sin HTML")
                continue
            pairs.append((html, tmp_path / f"test_{i}.pdf"))

        if not pairs:
            print("[FAIL] Ningun sample produjo HTML")
            return 1

        result = convert_htmls_to_pdfs(pairs)

        failures = []
        for _, pdf_path in pairs:
            is_suspect, reason = _is_suspect_pdf(pdf_path)
            if is_suspect:
                failures.append(f"{pdf_path.name}: {reason}")
            else:
                size = pdf_path.stat().st_size
                print(f"  [OK] {pdf_path.name}: {size:,} bytes")

        if failures:
            print(f"\n[FAIL] {len(failures)} problema(s):")
            for f in failures:
                print(f"  - {f}")
            print("\nLos PDFs salen en blanco. Probable causa:")
            print("  - @font-face externo de Uber no carga a tiempo")
            print("  - prefers-color-scheme:dark activado en headless")
            print("Ver CLAUDE.md seccion 6 y generar_reintegros._prepare_html_for_pdf")
            return 1

        print(f"\n[OK] {len(pairs)} PDFs generados correctamente")
        return 0


if __name__ == '__main__':
    sys.exit(main())
