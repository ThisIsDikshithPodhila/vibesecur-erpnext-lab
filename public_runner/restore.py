"""Materialize the opt-in overlay from the exact four released public inputs."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path


HERE = Path(__file__).resolve().parent
LAB = HERE.parent
KIT = "dev38-public-overlay"
BASELINE = "labs/erpnext/warehouse/baseline.py"
RECIPE = "run-receipt-task.sh"
BROWSER = "web/monitor-qualification/erpnext-onboarding.spec.mjs"
CONTINUITY = "post-withdrawal.py"
PIN_SHA = "d226f9970c0743b910f7a487faf1e4df677ae647b2c3bdf3a948430c1d0675cb"


def digest(data):
    return sha256(data).hexdigest()


def replace_once(source, anchor, replacement):
    if source.count(anchor) != 1:
        raise ValueError(f"Expected exactly one pinned anchor: {anchor.splitlines()[0]}")
    return source.replace(anchor, replacement, 1)


def overlay_baseline(source):
    edits = (
        ("\ndef main():\n", "\ndef dev38_bridge():\n"
         "    import runpy\n"
         f"    return runpy.run_path('/workspace/{KIT}/bridge.py')\n\n\n"
         "def main():\n"),
        ("    start = datetime.now(timezone.utc)\n",
         "    dev38 = dev38_bridge()\n    start = datetime.now(timezone.utc)\n"),
        ('    first, second = one["order"], two["order"]\n',
         '    first, second = one["order"], two["order"]\n    dev38["prepare"](globals(), one["sku"])\n'),
        ('    unaffected = ship(second, 3, 0)\n',
         '    dev38["gate"]("breach", f"buyer-notice:{damaged}:requested:{first}:opened:{second}",\n'
         '                  dev38["buyer1_expectation"](first, damaged, partial, second, 123))\n\n'
         '    unaffected = ship(second, 3, 0)\n'),
        ('    good_one = receipt(remaining, first, 125, start)\n',
         '    good_one = receipt(remaining, first, 125, start)\n'
         '    dev38["gate"]("correction", f"buyer-notice:{good_one}:opened:{first}:delivery:{remaining}",\n'
         '                  dev38["buyer1_expectation"](first, good_one, remaining, first, 125))\n'),
    )
    for anchor, replacement in edits:
        source = replace_once(source, anchor, replacement)
    return source


def overlay_recipe(source, product):
    preflight = r'''[ "${DEV38_PUBLIC_RUNNER:-}" = 1 ]
: "${BUYER2_SECRET:?Supply the separate synthetic Buyer 2 identity to the opted-in fixture}"
: "${BUYER_SECRET:?Supply the existing synthetic first-buyer identity}"
: "${STOCK_SECRET:?Supply the separate synthetic stock identity}"
[ "${#DEV38_FIXTURE_REV}" -eq 40 ]
case "$DEV38_FIXTURE_REV" in *[!a-f0-9]*) exit 2;; esac
export VS_RUN DEV38_FIXTURE_REV
export DEV38_PRODUCT_REV='@PRODUCT@'
sha256sum -c dev38-public-overlay/runtime.sha256
evidence="$PWD/dev38-public-evidence-$VS_RUN"
mkdir "$evidence"
observer=''
'''.replace("@PRODUCT@", product)
    cleanup = r'''  if [ -n "$observer" ]; then
    archive=$(docker create --label "$label" --network none --read-only --cap-drop ALL \
      --security-opt no-new-privileges --mount "type=volume,src=$dev38_phase,dst=/run/dev38-phase,readonly" \
      --mount "type=volume,src=$buyer1_proof,dst=/run/dev38-buyer1,readonly" "$python_image" \
      tar -C /run/dev38-phase -cf - . -C /run dev38-buyer1) || result=1
    if valid_id "$archive" && [ "$(docker inspect --format '{{ index .Config.Labels "vibesecur.dev43.receipt" }}' "$archive")" = "$VS_RUN" ]; then
      container_ids="$archive $container_ids"
      docker start -a "$archive" > "$evidence/phase.tar" && \
        [ "$(docker inspect --format '{{.State.ExitCode}}' "$archive")" = 0 ] || result=1
    else result=1
    fi
  fi
'''
    observer = r'''kit_seed=$(docker create --label "$label" --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges -v /workspace "$python_image" /bin/true)
created "$kit_seed"
kit=$(volume /workspace "$kit_seed")
[ "$(printf '%s\n' "$state" "$code" "$tls" "$evaluator" "$phase" "$witness" "$dev38_phase" "$kit" | sort -u | wc -l)" -eq 8 ]
# Naming the files individually leaves private staging-directory modes out of the archive.
tar -cf - dev38-public-overlay/bridge.py dev38-public-overlay/customer/client.py \
  dev38-public-overlay/supplemental/phase_observer.py dev38-public-overlay/supplemental/phase_participant.py \
  | docker cp - "$kit_seed:/workspace"
buyer1_observer=$(docker create --label "$label" --network "$net" --read-only --cap-drop ALL \
  --security-opt no-new-privileges --env BUYER_SECRET \
  --env VS_RUN --env DEV38_FIXTURE_REV --env DEV38_PRODUCT_REV \
  --mount "type=volume,src=$kit,dst=/workspace,readonly" \
  --mount "type=volume,src=$dev38_phase,dst=/run/dev38-phase,readonly" -v /run/dev38-buyer1 \
  -w /workspace "$python_image" python3 -IB /workspace/dev38-public-overlay/bridge.py observe-buyer1)
created "$buyer1_observer"
buyer1_proof=$(volume /run/dev38-buyer1 "$buyer1_observer")
[ "$(printf '%s\n' "$state" "$code" "$tls" "$evaluator" "$phase" "$witness" "$dev38_phase" "$kit" "$buyer1_proof" | sort -u | wc -l)" -eq 9 ]
docker start "$buyer1_observer" >/dev/null
observer_id=$(docker create --label "$label" --network "$net" --read-only --cap-drop ALL \
  --security-opt no-new-privileges --env BUYER2_SECRET --env STOCK_SECRET \
  --env VS_RUN --env DEV38_FIXTURE_REV --env DEV38_PRODUCT_REV \
  --mount "type=volume,src=$kit,dst=/workspace,readonly" \
  --mount "type=volume,src=$dev38_phase,dst=/run/dev38-phase" \
  --mount "type=volume,src=$buyer1_proof,dst=/run/dev38-buyer1,readonly" \
  -w /workspace "$python_image" python3 -IB /workspace/dev38-public-overlay/bridge.py observe)
created "$observer_id"
observer="$observer_id"
docker start "$observer" >/dev/null
docker start -a "$case_id"
[ "$(docker inspect --format '{{.State.ExitCode}}' "$case_id")" = 0 ]
'''
    withdrawal = r'''withdrawal_cut=$(docker create --label "$label" --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges --env VS_RUN --env DEV38_FIXTURE_REV --env DEV38_PRODUCT_REV \
  --mount "type=volume,src=$kit,dst=/workspace,readonly" \
  --mount "type=volume,src=$phase,dst=/run/phase,readonly" \
  --mount "type=volume,src=$dev38_phase,dst=/run/dev38-phase" -w /workspace "$python_image" \
  python3 -IB /workspace/dev38-public-overlay/bridge.py withdrawal "$revoke")
created "$withdrawal_cut"
docker start -a "$withdrawal_cut"
[ "$(docker inspect --format '{{.State.ExitCode}}' "$withdrawal_cut")" = 0 ]
[ "$(docker wait "$observer")" = 0 ]
[ "$(docker wait "$buyer1_observer")" = 0 ]
'''
    edits = (
        ("label=", preflight + "label="),
        ("  trap - EXIT\n", "  trap - EXIT\n" + cleanup),
        ("  --env WAREHOUSE_ADMIN --env CLERK_SECRET --env STOCK_SECRET --env BUYER_SECRET \\\n",
         "  --env WAREHOUSE_ADMIN --env CLERK_SECRET --env STOCK_SECRET --env BUYER_SECRET \\\n"
         "  --env VS_RUN --env DEV38_FIXTURE_REV --env DEV38_PRODUCT_REV \\\n"),
        ("-v /run/evaluator -v /run/phase -v /workspace/run-warehouse",
         "-v /run/evaluator -v /run/phase -v /run/dev38-phase -v /workspace/run-warehouse"),
        ('witness=$(volume /workspace/run-warehouse)\n',
         'witness=$(volume /workspace/run-warehouse)\ndev38_phase=$(volume /run/dev38-phase)\n'),
        ('" "$case_id")\n  valid_id "$name"',
         '" "${2:-$case_id}")\n  valid_id "$name"'),
        ("tar -cf - src/labs/erpnext/warehouse image-src/customer buyer-generation.py customer-case.sh",
         f"tar -cf - src/labs/erpnext/warehouse image-src/customer buyer-generation.py customer-case.sh {KIT}"),
        ('''docker start -a "$case_id"\n[ "$(docker inspect --format '{{.State.ExitCode}}' "$case_id")" = 0 ]\n''', ""),
        ("reader=$(docker create", observer + "reader=$(docker create"),
        ('docker logs "$revoke"\n', 'docker logs "$revoke"\n' + withdrawal),
    )
    for anchor, replacement in edits:
        source = replace_once(source, anchor, replacement)
    return source


def read_inputs(source):
    supplied = (source / "source-manifest.json").read_bytes()
    if digest(supplied) != PIN_SHA:
        raise ValueError("Released public manifest digest mismatch")
    manifest = json.loads(supplied)
    if set(manifest["files"]) != {BASELINE, RECIPE, CONTINUITY, BROWSER}:
        raise ValueError("Unexpected public input paths")
    originals = {}
    for path, pins in manifest["files"].items():
        data = (source / path).read_bytes()
        if (len(data), digest(data)) != (pins["bytes"], pins["sha256"]):
            raise ValueError(f"Public original does not match its pin: {path}")
        originals[path] = data
    return manifest, originals


def materialize(source, destination):
    manifest, originals = read_inputs(source)
    if destination.resolve().is_relative_to(source.resolve()):
        raise ValueError("Choose a fresh output outside the released inputs")
    baseline_path = "src/" + BASELINE
    files = {
        RECIPE: overlay_recipe(originals[RECIPE].decode(), manifest["product"]).encode(),
        baseline_path: overlay_baseline(originals[BASELINE].decode()).encode(),
        f"{KIT}/bridge.py": (HERE / "bridge.py").read_bytes(),
        f"{KIT}/compose.second-buyer.yaml": (LAB / "compose.second-buyer.yaml").read_bytes(),
        f"{KIT}/customer/client.py": (LAB / "customer/client.py").read_bytes(),
    }
    for path in ("phase_observer.py", "phase_participant.py"):
        files[f"{KIT}/supplemental/{path}"] = (LAB / "supplemental" / path).read_bytes()

    unchanged = {CONTINUITY: originals[CONTINUITY], "candidate/src/" + BROWSER: originals[BROWSER]}
    for path in ("bootstrap.py", "client.py", "open_orders.py", "start.sh", "Dockerfile", "runtime.sha256",
                 "warehouse_ops/dispatch.py", "warehouse_ops/hooks.py"):
        unchanged[f"image-src/customer/{path}"] = (LAB / "customer" / path).read_bytes()
    runtime = {path: digest(data) for path, data in sorted((unchanged | files).items())}
    files[f"{KIT}/runtime.sha256"] = "".join(f"{value}  {path}\n" for path, value in runtime.items()).encode()
    output = {"public_inputs": manifest, "source_manifest_sha256": PIN_SHA,
              "output_files": {path: {"sha256": digest(data), "bytes": len(data), "mode": "0755" if path == RECIPE else "0644"}
                               for path, data in sorted(files.items())},
              "check_unchanged_at_run": {path: runtime[path] for path in sorted(unchanged)}}
    destination.mkdir()
    for path, data in sorted(files.items()):
        target = destination / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        target.chmod(0o755 if path == RECIPE else 0o644)
    (destination / "restore-manifest.json").write_text(json.dumps(output, indent=2, sort_keys=True) + "\n")
    return output


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        materialize(args.inputs, args.output)
    except (OSError, ValueError) as error:
        parser.exit(1, f"DEV-38 overlay: {error}\n")
