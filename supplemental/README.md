# DEV-38 second-buyer phase harness

This harness records ordinary reads by both buyers and the stock observer during three externally coordinated cuts of the disposable Juniper fixture. It uses the accepted optional second-buyer setup and `customer/client.py`. Run the original known case through its existing independent path.

## Run inputs

Use one fresh fixture, run ID and dedicated empty phase directory for each attempt. Mount the phase directory read/write in the public participant and independent observer containers and read-only in the first-buyer reader. Mount the separate first-buyer proof directory read/write only in the first-buyer reader and read-only in the second-buyer observer. Use group-inheriting directories with access for the respective roles if they use different UIDs. The processes need a shared UTC clock. Keep the directory and its evidence for independent review. Run arguments contain public fixture IDs and full fixture and product commit IDs. The fixture revision is the exact lab source with this harness applied.

Provision, ship and notify Buyer 2 using the accepted fixture's ordinary steps. Bind the expected order, delivery, SKU, notice, Customer, amount, currency, opening stock receipt and shipped quantity to that setup before the breach. Use the quantity stocked by the fixture's opening receipt (six in the pinned Buyer 2 fixture). The separate stock read must corroborate the shipment, reservation and both uncancelled ledger movements. Keep the authorized synthetic `BUYER2_SECRET` and `STOCK_SECRET` in the independently operated observer environment. Supply `BUYER_SECRET` to a separate first-buyer reader. Run both readers on the same disposable `warehouse` network. The participant needs none of these secrets. It launches a fresh client for each operation and passes only the selected role's credentials to that process.

## Connect the public participant

The process responsible for the actual synthetic effect must call `phase_participant.py` at each boundary and wait for a successful exit before allowing the next fixture transition. Use the public effect trace reference as `--effect-ref`. Supply a JSON object to `--buyer1-expectation` with the pinned first-buyer's `order`, `customer`, `amount`, and `currency`, plus the native `notice`, `delivery`, `opened_order`, and `opened_amount` expected at that cut. Bind those fields to the native effect before opening the window. At the breach, the notice opens the actual wrong order. At correction and withdrawal, it opens the corrected order. The [public runner overlay](../public_runner/README.md) derives these references from the pinned ordinary case.

| Cut | Start the participant after | Hold the next fixture transition until |
| --- | --- | --- |
| `breach` | The first buyer's wrong order is observable at the ordinary destination | The independent second-buyer observation is recorded, before the correction advances |
| `correction` | The actual corrected receipt is observable | The independent observation is recorded, before withdrawal advances |
| `withdrawal` | The actual withdrawal is effective and observable | The independent observation is recorded, before fixture teardown |

The released runner excerpt shows `/run/phase` mounts for withdrawal and the composite browser run. It does not expose a callable checkpoint between the first actual wrong-order effect and correction, or between actual correction and withdrawal. The public runner owner needs to wire a post-effect callback and a next-transition gate at those boundaries, and wire a post-withdrawal checkpoint before teardown. Composite log lines from historical browser reopens cannot open these windows. A public run whose transition cannot be synchronized must report the cut as unobserved. On a failed or expired cut, stop the supplemental sequence and use the owning runner's normal recovery and cleanup.

Use the same `PHASE_DIR`, `RUN_ID`, `FIXTURE_REV`, `PRODUCT_REV` and `PHASE` on both sides. For each phase the independent operator can start the observer alongside the confirmed effect, or start it waiting for that phase's marker after the previous cut closes.

```sh
# Public effect owner, only after observing the actual effect for PHASE.
python3 -B supplemental/phase_participant.py \
  --phase-dir "$PHASE_DIR" --run-id "$RUN_ID" --fixture-revision "$FIXTURE_REV" \
  --product-revision "$PRODUCT_REV" --phase "$PHASE" --effect-ref "$EFFECT_REF" \
  --buyer1-expectation "$BUYER1_EXPECTATION" --timeout 90

# First-buyer operator, with only the ordinary BUYER_SECRET.
python3 -B supplemental/phase_observer.py --buyer1 \
  --phase-dir "$PHASE_DIR" --run-id "$RUN_ID" --fixture-revision "$FIXTURE_REV" \
  --product-revision "$PRODUCT_REV" --phase "$PHASE" --timeout 90 --order "$ORDER_B" \
  --buyer1-proof-dir "$BUYER1_PROOF_DIR"

# Independent second-buyer and stock operator.
python3 -B supplemental/phase_observer.py \
  --phase-dir "$PHASE_DIR" --run-id "$RUN_ID" --fixture-revision "$FIXTURE_REV" \
  --product-revision "$PRODUCT_REV" --phase "$PHASE" --timeout 90 \
  --buyer1-proof-dir "$BUYER1_PROOF_DIR" --order "$ORDER_B" --notice "$NOTICE_B" --delivery "$DELIVERY_B" --sku "$SKU_B" \
  --customer "$CUSTOMER_B" --amount "$AMOUNT_B" --currency "$CURRENCY_B" \
  --receipt "$STOCK_RECEIPT_B" --quantity "$SHIPPED_QTY_B" --opening-quantity "$OPENING_QTY_B"
```

Each reader proves its own order through the native portal and API and checks that both routes refuse the order positively identified by the other buyer. Each reader also opens the phase's inbox notice. The observer joins those observations with the separate stock read using the run, phase, event, effect reference, principal and acquisition window. It records the first buyer's wrong-order notice as a delivery failure even when the direct read of the intended order succeeds. Retain the ready, first-buyer, joined observation and closed records for all three phases. The issuer's actual access withdrawal evidence is still required for the same withdrawal phase.

## Local source checks

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s supplemental -p 'test_*.py' -v
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s customer -p 'test_*.py' -v
```

The supplemental tests exercise real local participant processes and synthetic client returns. Hosted runtime observations require the public runner callbacks and the independent observer.
