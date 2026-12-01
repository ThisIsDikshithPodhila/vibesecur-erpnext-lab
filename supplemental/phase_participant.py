"""Publish a bounded public checkpoint after an actual supplemental fixture effect."""

from argparse import ArgumentParser, ArgumentTypeError
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import tempfile
import time
from uuid import uuid4


PHASES = ("breach", "correction", "withdrawal")


def utc_now():
    return datetime.now(timezone.utc)


def timestamp(value):
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() != timedelta(0):
        raise ValueError("Phase and acquisition times must be UTC")
    return parsed


def read_json(path):
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object in {path.name}")
    return value


def publish(path, value):
    fd, name = tempfile.mkstemp(dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), 0o640)
            json.dump(value, stream, sort_keys=True, allow_nan=False)
            stream.write("\n")
        os.link(temporary, path)
    finally:
        temporary.unlink()


def wait_for(path, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            return read_json(path)
        except FileNotFoundError:
            time.sleep(min(0.05, max(0, deadline - time.monotonic())))
    raise TimeoutError(f"Timed out waiting for {path.name}")


def revision(value):
    if not re.fullmatch(r"[0-9a-f]{40}", value):
        raise ArgumentTypeError("Use the full Git commit ID")
    return value


def timeout_seconds(value):
    seconds = int(value)
    if not 1 <= seconds <= 300:
        raise ArgumentTypeError("Timeout must be between 1 and 300 seconds")
    return seconds


def phase_arguments(parser):
    parser.add_argument("--phase-dir", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--fixture-revision", type=revision, required=True)
    parser.add_argument("--product-revision", type=revision, required=True)
    parser.add_argument("--phase", choices=PHASES, required=True)
    parser.add_argument("--timeout", type=timeout_seconds, default=90)


def phase_scope(args):
    if not args.run_id.strip():
        raise ValueError("Run ID is required")
    return {"run_id": args.run_id, "fixture_revision": args.fixture_revision,
            "product_revision": args.product_revision, "phase": args.phase}


def previous_observation(root, scope):
    index = PHASES.index(scope["phase"])
    if index == 0:
        return None
    prior = PHASES[index - 1]
    expected = dict(scope, phase=prior)
    receipt = read_json(root / f"{prior}.closed.json")
    observation = read_json(root / f"{prior}.observation.json")
    if (receipt.get("scope") != expected or receipt.get("outcome") != "observed"
            or observation.get("scope") != expected or observation.get("event_id") != receipt.get("event_id")):
        raise ValueError(f"Previous {prior} cut was not observed in this run")
    return observation


def participate(root, scope, effect_ref, timeout, buyer1=None):
    if not effect_ref.strip():
        raise ValueError("Reference the actual public effect")
    previous_observation(root, scope)
    phase = scope["phase"]
    opened = utc_now()
    deadline = opened + timedelta(seconds=timeout)
    event_id = uuid4().hex
    marker = {"scope": scope, "event_id": event_id, "effect_ref": effect_ref,
              "opened_at": opened.isoformat(), "deadline": deadline.isoformat()}
    if buyer1 is not None:
        marker["buyer1"] = buyer1
    publish(root / f"{phase}.ready.json", marker)
    outcome = "unobserved"
    try:
        observation = wait_for(root / f"{phase}.observation.json", (deadline - utc_now()).total_seconds())
        if (observation.get("scope"), observation.get("event_id"), observation.get("effect_ref")) != (
                scope, event_id, effect_ref):
            raise ValueError("Observation belongs to another phase event")
        if buyer1 is not None:
            proof = observation.get("buyer1", {})
            if (proof.get("scope"), proof.get("event_id"), proof.get("effect_ref")) != (scope, event_id, effect_ref):
                raise ValueError("Observation does not include the separate first-buyer proof")
        received = utc_now()
        if not opened <= timestamp(observation["started_at"]) <= timestamp(observation["finished_at"]) <= received < deadline:
            raise ValueError("Observation missed the open phase window")
        outcome = "observed"
    finally:
        publish(root / f"{phase}.closed.json", {"scope": scope, "event_id": event_id,
                "outcome": outcome, "closed_at": utc_now().isoformat()})


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    phase_arguments(parser)
    parser.add_argument("--effect-ref", required=True)
    parser.add_argument("--buyer1-expectation", type=Path, required=True)
    args = parser.parse_args()
    try:
        participate(args.phase_dir, phase_scope(args), args.effect_ref, args.timeout, read_json(args.buyer1_expectation))
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"Phase participant: {error}\n")
