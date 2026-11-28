# scripts/start.sh
set -eu
umask 077
: "${PORT:?Set PORT}"
python -m pip check
python -m scripts.prepare_production "$@"
exec gunicorn --forwarded-allow-ips='' --bind "${BIND_HOST:-0.0.0.0}:$PORT" 'app:create_app()'
