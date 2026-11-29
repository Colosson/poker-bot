# Registro de sesiones en Dokploy

El PC registra cada evento en SQLite antes de enviarlo. La API confirma el lote tras la transacción de PostgreSQL. Reenviar el mismo contenido es idempotente. Un cuerpo distinto con una clave existente devuelve HTTP 409 y conserva el lote original en SQLite. La clave contiene la sesión, la mano, el paso y el tipo de evento.

## Instalación

Desde la raíz del proyecto, usa `deploy/compose.yaml` para un despliegue Compose con tres servicios. Define `POSTGRES_PASSWORD` y `POKER_INGEST_TOKEN` en el entorno del proyecto Dokploy. Añade un dominio HTTPS para el contenedor `ingest` en su puerto interno 8080. PostgreSQL usa un volumen persistente y una conexión privada. Las copias usan un segundo volumen.

La instalación de práctica en Dokploy utiliza tres recursos equivalentes en el proyecto `poker-practica`: la base nativa `jugadas`, la aplicación `registro-api` y el proceso `copia-jugadas`. Las aplicaciones se despliegan por ZIP con sus Dockerfiles. El paquete de la API incluye `storage/{__init__,events}.py` y `deploy/{__init__,ingest}.py`. El paquete de copias incluye `deploy/backup.sh`. En cada ZIP, el Dockerfile correspondiente ocupa la raíz bajo el nombre `Dockerfile`.

La API admite un token mediante `POKER_INGEST_TOKEN` o su digest hexadecimal SHA-256 mediante `POKER_INGEST_TOKEN_SHA256`. En Dokploy se configuró el digest. Los dos servicios utilizan variables libpq `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER` y `PGPASSWORD`. Usa `GET /healthz` para verificar la conexión a la base y `POST /v1/events` con JSON `{"events":[...]}` y cabecera bearer para la sincronización.

## Sincronización desde el PC

```sh
python3 -m storage.sync --db /ruta/al/diario.sqlite --url https://tu-api --token-file deploy/.local/ingest-token
```

Puedes pasar la URL y el token mediante `POKER_INGEST_URL` y `POKER_INGEST_TOKEN`. En caso de fallo, vuelve a ejecutar el comando con la misma base. Las filas ya confirmadas siguen disponibles para informes.

## Copias y recuperación

El servicio de copias ejecuta `pg_dump` en formato personalizado una vez por fecha UTC. Publica cada archivo después de restaurarlo en una base temporal nueva, comparar el recuento de eventos del archivo con PostgreSQL y registrar su SHA-256. Reintenta los fallos al minuto y conserva las siete fechas más recientes en `/backups`. Las copias y los datos principales residen en volúmenes distintos del mismo servidor. Para cubrir la pérdida del servidor se requiere un destino externo. [Copias externas de Dokploy](https://docs.dokploy.com/docs/core/databases/backups)

Para recuperar una fecha concreta en otra base, desde el contenedor de copias define `ARCHIVE=/backups/poker-AAAA-MM-DD.dump`. Compara la salida de `sha256sum "$ARCHIVE"` con el archivo adyacente `.verified` y escoge un nombre de recuperación nuevo. Ejecuta:

```sh
createdb --maintenance-db=postgres poker_recuperada
pg_restore --exit-on-error --single-transaction --no-owner --no-acl --dbname=poker_recuperada "$ARCHIVE"
psql --dbname=poker_recuperada -c 'SELECT count(*) FROM poker_events'
```

Verifica el recuento con el marcador `.verified`. Los logs de `copia-jugadas` registran la comprobación en cada fecha.
