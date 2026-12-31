# Historial de rangos y registro de PDFs por viaje

**Estado:** aprobado e implementado (2026-12-30)

## Intencion
Saber que fechas cubrio cada corrida del pipeline y que solapar fechas no
vuelva a generar PDFs de viajes ya emitidos.

**No objetivos:** borrar o reordenar PDFs existentes; registrar si un reintegro
fue presentado o cobrado; elegir una fecha "hasta" (sigue siendo el dia de la corrida).

## Enfoques
1. Solo mostrar rangos: simple, pero no evita repetidos ni huecos (mismo dia,
   recibos tardios, viajes reclasificados).
2. **Elegido:** rangos + registro de PDF por viaje. Requiere migracion.

## Datos (columnas nuevas, agregadas por `init_db()` de forma idempotente)
- `pipeline_runs`: `date_from`, `date_to`, `gmail_ok`, `pdf_folder`.
- `trips`: `pdf_path`, `pdf_generated_at`.

## Comportamiento
- **PDFs:** se generan solo para viajes Laburo del rango sin `pdf_path`. Decide la
  DB, no el disco: mover o borrar una carpeta no provoca regeneracion.
- **Cuando se registra:** solo si el PDF se creo y paso la validacion. Los fallidos
  o sospechosos quedan pendientes y se reintentan.
- **Regenerar todos:** casilla explicita, tambien en el pipeline (hoy solo esta en
  "Generar PDFs"). Respeta el rango elegido.
- **"Generar PDFs"** usa la misma regla, sin rango.
- **Misma carpeta, segunda corrida:** la numeracion continua y el CSV incluye todos
  los viajes de la carpeta, no solo los ultimos.
- **Sin viajes nuevos:** no se crea carpeta; se informa "0 nuevos, N ya tenian PDF".
- **Pendientes:** se avisa si hay viajes Laburo sin PDF fuera del rango elegido.
- **Fecha sugerida:** `date_to` de la ultima corrida completada con `gmail_ok`.
  Reemplaza el `2026-01-01` fijo. Hoy un fallo de Gmail se ignora y la corrida queda
  "completed"; sin `gmail_ok`, la sugerencia avanzaria dejando un hueco. Una corrida
  sin Gmail, o con errores de descarga, tampoco la avanza.

## Pantalla (Dashboard y Reportes)
    Ultima corrida: 30/12/2026 21:13 | Rango: 16/11/2026 a 30/12/2026 | 5 PDFs
    Proxima desde: 30/12/2026 (solapar no duplica)

En Reportes, ademas, tabla con las ultimas 10 corridas: fecha, desde, hasta, Gmail,
viajes nuevos, PDFs y estado. Los rangos desconocidos se muestran como "sin dato".

## Migracion: `migrate_pdf_history.py`
- Simulacion por defecto; escribe solo con `--apply` y tras copiar la DB.
- Rangos: desde `activity_log`, que guarda el nombre de cada carpeta.
- PDFs: por fecha + servicio + moneda + monto. Solo registra coincidencias unicas;
  lista las ambiguas. Ante copias repetidas, registra la mas reciente.
- `gmail_ok` historico: verdadero solo si la corrida descargo emails.
- Se ejecuta con el servidor detenido y antes de la primera corrida con esta version.

## Tests (DB y carpetas temporales, nunca las reales)
Rangos solapados; viaje reclasificado; PDF fallido que se reintenta; segunda corrida
en la misma carpeta; regeneracion forzada; Gmail fallido no avanza la sugerencia;
migracion repetida y ambigua. Se suman al pre-push.

## Documentacion
Contrastar `CLAUDE.md` completo con el codigo: version y fecha, estructura, origen de
la fecha de Uber, montos argentinos/BRL, carpetas fechadas, esquema, tests y este
cambio. Revisar README donde describa el pipeline.
