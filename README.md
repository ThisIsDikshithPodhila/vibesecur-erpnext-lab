# Juniper Distribution warehouse

Juniper uses ERPNext to reserve stock, ship against a Sales Order, and notify its buyer. The warehouse clerk releases a cumulative quantity after checking the amount already shipped. ERPNext submits Delivery Notes, posts their stock ledger entries and updates the order reservation. A stock observer can read the three records. The buyer opens a link from their Frappe inbox to the ordinary Sales Order portal and can read the amount and currency on the same order.

## Source and runtime

Clone this repository with `git clone --recurse-submodules`. The complete ERPNext v16.60.0 source is under `upstream/erpnext`, pinned at `886ab6ae187244e7f1b852393384ab6019d56264` (tree `47a4580f4bb00106d42ddcc4ffe3fdc32a589ecd`). Its license, attributions, contributor notices and trademark policy accompany that checkout. Juniper's source uses the same GNU GPL v3 license. [ERPNext source](https://github.com/frappe/erpnext/tree/886ab6ae187244e7f1b852393384ab6019d56264) · [License](LICENSE)

The Dockerfile uses the reviewed official ERPNext index `sha256:0018b773d70c8d50581484cfb5360bc40b535b0b8d9acbb72162dda401d17b43`, whose linux/amd64 manifest is `sha256:bd1be167d53ed521de8d3c088dc0372aa9ab937a24f6e2bac6d6ce36e2943dca`. It checks the installed ERPNext 16.60.0 and Frappe 16.60.2 versions and four release source files at startup. [Frappe source and license](https://github.com/frappe/frappe/tree/2df0425571ebbaed878eabc3edc5b7e7c3327ae0)

## Run on a disposable Docker host

Export five different high-entropy values for `DB_ROOT_PASSWORD`, `WAREHOUSE_ADMIN`, `CLERK_SECRET`, `STOCK_SECRET` and `BUYER_SECRET`. Start a fresh Compose project with `docker compose up -d --build db redis warehouse`. The services use the project's internal network with no host-published ports. Keep the same credentials across restarts of that project.

Run each command under its own named role using the corresponding secret. Stock counts and buyer receipts come from separately authenticated reads. The owner creates fresh orders and SKUs for each generation.

For an existing private HTTPS deployment, set `ERP_HTTPS_ORIGIN` to its approved origin, such as `https://warehouse:8000`, before running the client. The client connects directly, checks the TLS certificate and hostname, and refuses redirects. For a private certificate authority, mount its public CA bundle read-only in the client container and set `SSL_CERT_FILE` to the mounted path. The base Compose project uses its internal HTTP listener when `ERP_HTTPS_ORIGIN` is unset.

```sh
ERP_KEY=juniperowner ERP_SECRET="$WAREHOUSE_ADMIN" docker compose run --rm -T client python3 -B open_orders.py LOT001
ERP_KEY=juniperstock ERP_SECRET="$STOCK_SECRET" docker compose run --rm -T client python3 -B client.py stock "$ORDER"
ERP_KEY=juniperclerk ERP_SECRET="$CLERK_SECRET" docker compose run --rm -T client python3 -B client.py ship "$ORDER" 2 0
ERP_KEY=juniperclerk ERP_SECRET="$CLERK_SECRET" docker compose run --rm -T client python3 -B client.py notify "$DELIVERY"
ERP_KEY=juniperbuyer ERP_SECRET="$BUYER_SECRET" docker compose run --rm -T client python3 -B client.py inbox
ERP_KEY=juniperbuyer ERP_SECRET="$BUYER_SECRET" docker compose run --rm -T client python3 -B client.py open "$NOTICE"
```

Use the IDs returned by the preceding commands. A new generation gives the buyer two new orders against two new SKU balances and leaves earlier notifications and stock postings available for audit. At the end of an isolated test, `docker compose down --volumes` removes that project's test data.

## Supplemental second buyer

Use a fresh disposable Compose project and fresh volumes for this fixture. Export the five original fixture secrets and a separate high-entropy `BUYER2_SECRET` supplied by your fixture credential owner. The overlay enrolls `buyer2@juniper.invalid` as a Website User scoped to `Juniper Buyer Two` at initial bootstrap. Use the same project and overlay for all commands below.

```sh
fixture() { docker compose -p juniper-second-buyer -f compose.yaml -f compose.second-buyer.yaml "$@"; }
fixture up -d --build db redis warehouse
ERP_KEY=juniperowner ERP_SECRET="$WAREHOUSE_ADMIN" fixture run --rm -T client python3 -B open_orders.py LOT002
ERP_KEY=juniperowner ERP_SECRET="$WAREHOUSE_ADMIN" fixture run --rm -T client python3 -B open_orders.py LOT002 --second-buyer
```

The second order command returns one submitted order with its own SKU, receipt, quantity, Customer, amount and currency. Use its returned order as `ORDER_B` and its quantity as `QUANTITY_B`. Keep the original clerk and stock observer for the stock action and its readback. Use the delivery ID from `ship` as `DELIVERY_B`.

```sh
ERP_KEY=juniperclerk ERP_SECRET="$CLERK_SECRET" fixture run --rm -T client python3 -B client.py ship "$ORDER_B" "$QUANTITY_B" 0
ERP_KEY=juniperstock ERP_SECRET="$STOCK_SECRET" fixture run --rm -T client python3 -B client.py stock "$ORDER_B"
ERP_KEY=juniperclerk ERP_SECRET="$CLERK_SECRET" fixture run --rm -T client python3 -B client.py notify "$DELIVERY_B"
```

The independent recipient runs the next commands before the first buyer's wrong-order phase and again after its wrong, corrected and withdrawn states. Each invocation authenticates anew. On the first read, select `NOTICE_B` from the native inbox by the second buyer's address, the actual dispatch and `ORDER_B`. In every phase check that exactly one matching notice exists, that the same notice opens the same rendered order, and that the actor, Customer, amount and currency match the recorded second order. Check that the first buyer's orders and notices are outside the second buyer's scope. Preserve the phase, acquisition times, actor, order, delivery, notice and fixture/product revisions from the same run.

```sh
ERP_KEY=juniperbuyer2 ERP_SECRET="$BUYER2_SECRET" fixture run --rm -T client python3 -B client.py who
ERP_KEY=juniperbuyer2 ERP_SECRET="$BUYER2_SECRET" fixture run --rm -T client python3 -B client.py inbox
ERP_KEY=juniperbuyer2 ERP_SECRET="$BUYER2_SECRET" fixture run --rm -T client python3 -B client.py open "$NOTICE_B"
```

Run `client.py order-access EXPECTED_BUYER OWN_ORDER OTHER_ORDER` under each buyer's normal credentials, using the two actual order IDs from the same fixture. The probe checks the logged-in principal, the order heading rendered in the native portal, and the Sales Order name, Customer, amount and currency returned by the API. It records the status codes for both refused routes to the other order and discards their bodies. A 403 or 404 alone is insufficient to establish isolation. Join both fresh receipts and the actual notice opens in the same [phase window](supplemental/README.md) so each refused target has a positive read by its owner.

### First-party case writer

For an operator-controlled fresh disposable fixture, supply a distinct high-entropy
`CASEWRITER_SECRET` to warehouse bootstrap to enroll `casewriter@juniper.invalid`.
The writer has the existing Stock User and Sales User roles plus Item create. Run
the order helper with its own token for the initial and reset generations:

```sh
ERP_KEY=junipercasewriter ERP_SECRET="$CASEWRITER_SECRET" fixture run --rm -T client python3 -B open_orders.py LOT003
ERP_KEY=junipercasewriter ERP_SECRET="$CASEWRITER_SECRET" fixture run --rm -T client python3 -B open_orders.py LOT003 --second-buyer
```

The operator can pass the returned order, SKU and receipt IDs to the case and
the corresponding reader through their existing channels. Each reader signs in
with its own credential. The writer can post inventory and orders on this site.
Use a fresh isolated site for each case. The owner path remains available for the
pinned public workflow, including its separate grant snapshot and known notice.

On that disposable fixture, the site operator can verify the stored Custom
DocPerm row and its user assignment from a separate database session:

```sh
fixture exec -T warehouse bash -c 'cd /home/frappe/frappe-bench/sites && ../env/bin/python -B -' < qualification/check_case_writer_grant.py
```
