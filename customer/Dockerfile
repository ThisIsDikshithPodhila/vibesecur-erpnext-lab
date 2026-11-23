FROM frappe/erpnext:v16.60.0@sha256:0018b773d70c8d50581484cfb5360bc40b535b0b8d9acbb72162dda401d17b43
WORKDIR /home/frappe/frappe-bench
COPY --chown=frappe:frappe customer/warehouse_ops apps/warehouse_ops/warehouse_ops
COPY --chown=frappe:frappe LICENSE customer/bootstrap.py customer/runtime.sha256 customer/start.sh /opt/warehouse/
ENV PYTHONPATH=/home/frappe/frappe-bench/apps/warehouse_ops
ENTRYPOINT ["/bin/bash","/opt/warehouse/start.sh"]
