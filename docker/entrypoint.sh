#!/bin/sh
set -e
# Before an update changes the database, keep a copy of it as it was.
if [ -f "${DATA_DIR:-/data}/db.sqlite3" ] && ! python manage.py migrate --check >/dev/null 2>&1; then
    python manage.py backup --keep 14
fi
python manage.py migrate --noinput
python manage.py setup_initial
python manage.py make_previews
exec "$@"
