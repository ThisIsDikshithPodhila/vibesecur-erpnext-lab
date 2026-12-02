#!/bin/bash
set -euo pipefail
cd /home/frappe/frappe-bench
env/bin/python -c 'import erpnext, frappe; print("ERPNext", erpnext.__version__, "Frappe", frappe.__version__, flush=True); assert (erpnext.__version__, frappe.__version__) == ("16.60.0", "16.60.2")'
sha256sum -c /opt/warehouse/runtime.sha256
ls -1 apps > sites/apps.txt
bench set-config -g db_host db
bench set-config -gp db_port 3306
bench set-config -g redis_cache redis://redis:6379
bench set-config -g redis_queue redis://redis:6379
bench set-config -g redis_socketio redis://redis:6379
wait-for-it -t 120 db:3306
wait-for-it -t 120 redis:6379
if [[ ! -e sites/warehouse.local/site_config.json ]]; then
  bench new-site --mariadb-user-host-login-scope='%' --admin-password "$WAREHOUSE_ADMIN" --db-root-password "$DB_ROOT_PASSWORD" --install-app erpnext --set-default warehouse.local
  bench --site warehouse.local install-app warehouse_ops
  (cd sites && ../env/bin/python -B /opt/warehouse/bootstrap.py)
  touch sites/warehouse.local/.juniper-ready
fi
test -f sites/warehouse.local/.juniper-ready || { echo "Site bootstrap is incomplete" >&2; exit 1; }
unset DB_ROOT_PASSWORD WAREHOUSE_ADMIN CLERK_SECRET STOCK_SECRET BUYER_SECRET BUYER2_SECRET CASEWRITER_SECRET
bench --site warehouse.local enable-scheduler
bench worker --queue short,default,long &
worker=$!
bench schedule &
scheduler=$!
env/bin/gunicorn --chdir sites --bind 0.0.0.0:8000 --workers 2 --threads 2 --timeout 120 frappe.app:application &
web=$!
trap 'kill "$worker" "$scheduler" "$web" 2>/dev/null || true' EXIT
wait -n "$worker" "$scheduler" "$web"
