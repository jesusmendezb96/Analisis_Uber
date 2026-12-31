# Historial de rangos y PDF por viaje - Plan

**Goal:** mostrar el rango de cada corrida y no volver a emitir PDFs de viajes ya emitidos.
**Spec:** `docs/superpowers/specs/2026-12-30-historial-rangos-pdf-design.md`
**Ejecucion:** nativa, en esta rama, con TDD. Un commit por tarea.

## Restricciones
- El modo CSV (v1) no cambia.
- Tests solo con DB y carpetas temporales. La DB real solo se abre en lectura.
- Salida de consola en ASCII. Sin datos personales en archivos versionados.

## Review focus
- Dos viajes con igual fecha, servicio, moneda y monto: dos PDFs, sin pisarse.
- Carpeta movida o borrada tras presentar el reintegro: no regenera ni reusa numeros.
- Fallo de Gmail: aviso visible y la fecha sugerida no avanza.
- `after:` de Gmail usa medianoche PST: pedir desde el dia anterior para no perder madrugadas.
- Recibo `.eml` ausente: se informa como fallido y queda pendiente.

## Tareas
### 1. Persistencia (`services/database.py`, `tests/test_run_history.py`)
- [x] `init_db()` agrega columnas faltantes sin perder datos.
- [x] `start_pipeline_run(date_from=None, date_to=None) -> int`
- [x] `finish_pipeline_run` guarda `gmail_ok` y `pdf_folder` desde `stats`.
- [x] `get_suggested_after_date() -> str | None`
- [x] `record_trip_pdf(trip_id, pdf_path)`, `get_trips_with_pdf_in(folder) -> list[dict]`
- [x] `count_laburo_without_pdf() -> int`

### 2. Generador (`generar_reintegros.py`, `tests/test_pdf_tracking.py`)
- [x] `convert_htmls_to_pdfs` agrega `ok_paths` (creados y validados).
- [x] En DB genera solo viajes sin `pdf_path`, salvo `force=True`.
- [x] Numeracion continua por carpeta; CSV con todos los viajes de la carpeta.
- [x] Sin viajes nuevos: `output_dir=None` y no crea carpeta. Agrega `pdfs_failed`.

### 3. Pipeline y Gmail (`services/pipeline.py`, `services/gmail_service.py`)
- [x] `run_full_pipeline(..., force_pdfs=False)` guarda el rango al iniciar.
- [x] `gmail_ok` solo si la descarga se pidio y termino sin errores; `gmail_warning` si fallo.

### 4. Web (`web/`, `tests/test_web_run_history.py`)
- [x] Parciales `_last_run.html` y `_runs_table.html`, compartidos por Dashboard y Reportes.
- [x] Fecha sugerida y casilla de regenerar en ambos formularios; aviso de pendientes.

### 5. Migracion (`migrate_pdf_history.py`, `tests/test_migrate_pdf_history.py`)
- [x] Simulacion sin escribir; `--apply` con copia previa; idempotente; informa ambiguos.
- [x] Validar sobre una copia de la DB real.

### 6. Documentacion y hook
- [x] Contrastar `CLAUDE.md` y README con el codigo; sumar tests al pre-push.
