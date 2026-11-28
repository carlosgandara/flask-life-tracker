# deploy/railway-start.sh
set -eu
: "${RAILWAY_VOLUME_MOUNT_PATH:?Attach the persistent Railway volume}"
: "${DATABASE_PATH:?Set DATABASE_PATH to the SQLite file on the volume}"
export DATABASE_STORAGE_ROOT="$RAILWAY_VOLUME_MOUNT_PATH"
exec sh scripts/start.sh "$@"
