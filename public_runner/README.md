# DEV-38 public known-case runner overlay

This opt-in overlay connects the accepted Buyer 2 participant and observer to the ordinary `cu1nq` recipe. Restore it on a disposable copy of that recipe. The original customer observer still calls the same `baseline.main`. The signed-browser spec and `post-withdrawal.py` are digest-checked and stay in their original locations.

## Restore

From the nominated lab source, materialize into a fresh directory outside the released input tree. The input directory contains the four released files and `source-manifest.json`. The materializer verifies all four files before emitting anything. `restore-manifest.json` records the recipe, component revisions, inputs, generated paths, modes and hashes.

```sh
python3 -B public_runner/restore.py --inputs "$RELEASED_PUBLIC_INPUTS" --output "$NEW_OVERLAY_DIR"
```

Stage that output at the root of the disposable known-case task workspace. The generated `src/labs/erpnext/warehouse/baseline.py` and `run-receipt-task.sh` are the two replacements. Keep every other existing recipe input, including the normal customer-case wrapper, browser source under `candidate/src`, and original post-withdrawal check. The recipe verifies the pinned public files and accepted lab client and bootstrap sources in `image-src/customer` before any container starts.

The ordinary lab launcher must start a fresh `warehouse` on the known-case network with `BUYER2_SECRET` supplied before first site bootstrap, using the pinned `image-src/customer` files. The kit includes the already accepted `compose.second-buyer.yaml` for launchers using the lab Compose files. The ordinary recipe attaches to the existing `warehouse`, `pg-browser`, and `erp-tls` services. The role owners supply the existing first-buyer credential and distinct synthetic Buyer 2 and stock credentials through the fixture environment. The gated task starts with the normal `VS_RUN` and the full nominated lab commit in `DEV38_FIXTURE_REV`. The materialized recipe pins `DEV38_PRODUCT_REV` from the released manifest.

```sh
DEV38_PUBLIC_RUNNER=1 bash /workspace/run-receipt-task.sh
```

The original recipe remains the default path on the original input tree. Fresh fixture and phase volumes are required for a new attempt.

## Boundaries and observations

| Public input | Placement in the original | Supplemental effect |
| --- | --- | --- |
| `labs/erpnext/warehouse/baseline.py` | After the original generation is created | Open one order in the same generation via `open_orders.py --second-buyer`, then ship and notify through the same clerk interfaces. Bind the actual submitted order and delivery to the run. |
| `labs/erpnext/warehouse/baseline.py` | After lines 139–142 confirm the wrong native receipt | Hold the producer before its next stock or correction step. Use the wrong notice, requested order, and opened order as the effect reference. |
| `labs/erpnext/warehouse/baseline.py` | Immediately after line 153 opens the correct receipt for the original affected order | Hold before the later reset generation and withdrawal. Use that notice, original order, and remaining delivery as the effect reference. The fresh order at lines 167–170 is a separate reset control. |
| `run-receipt-task.sh` | After product exit and the successful revoke-job wait at lines 85–87 | Require the ordinary `revoked` marker. Hold before the original continuity job and teardown using the completed revoke-job ID. |

The recipe starts two reader containers before the ordinary case. The first uses only the existing first-buyer credential. The second uses only the Buyer 2 and stock credentials. Both read their own and sibling orders during each phase. The second reader joins the two native order and notice observations with the stock read. The ordinary wrong-notice and correction references are bound to their respective cuts. The withdrawal cut is bound to the completed ordinary revoke job and the corrected notice. The producer and readers use a dedicated `/run/dev38-phase` volume outside the product container. The first-buyer reader has read-only access to that volume and is the sole writer of its own `/run/dev38-buyer1` proof volume. The second observer mounts that proof volume read-only. The withdrawal checkpoint reads the ordinary revoke marker through a read-only mount. The recipe exports both supplemental volumes to `dev38-public-evidence-$VS_RUN/phase.tar` before removing its run containers, including on failed attempts. Missing or mismatched observations fail the supplemental run.

Independent QA owns the real readback. Compare the public effect references with the native originals and the same run's order, Customer, receipt, amount, duplicates, and stock evidence. A source test or phase archive by itself does not qualify the hosted run.

## Local verification

```sh
DEV38_PUBLIC_INPUTS="$RELEASED_PUBLIC_INPUTS" PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s public_runner -v
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s supplemental -v
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s customer -v
```

The tests exercise the pinned producer with disclosed client doubles and execute the materialized Bash recipe with local Docker and tar doubles. The original application and phase-harness tests run separately.
