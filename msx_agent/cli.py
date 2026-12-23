"""Local CLI with distinct proposal and operator-authorized run commands."""

import argparse
from pathlib import Path

from . import __version__, deepseek
from .inp_patch import sha256_bytes
from .plan import PlanError, build_plan, check_instruction, json_bytes, load_case, local_candidate, verify_plan
from .runtime import backend_hashes, backend_snapshot, read_bounded, run


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m msx_agent", description="MSX-Agent public research prototype")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    proposal = commands.add_parser("propose", help="Preview one bounded edit without running the solver")
    proposal.add_argument("instruction")
    proposal.add_argument("--backend-dir", type=Path, required=True)
    proposal.add_argument("--proposal", type=Path, required=True)
    proposal.add_argument("--planner", choices=("local", "deepseek"), default="local")
    proposal.add_argument("--model", default="deepseek-flash", help="DeepSeek model for the optional planner")
    execute = commands.add_parser("run", help="Run the exact proposal after operator approval")
    execute.add_argument("--backend-dir", type=Path, required=True)
    execute.add_argument("--proposal", type=Path, required=True)
    execute.add_argument("--approve-sha256", required=True, help="Digest printed by propose after local review")
    execute.add_argument("--output", type=Path, default=Path("runs"))
    args = parser.parse_args(argv)

    try:
        case = load_case()
        files = backend_snapshot(args.backend_dir)
        fingerprints = backend_hashes(files)
        if args.command == "propose":
            text = check_instruction(args.instruction)
            candidate = local_candidate(text) if args.planner == "local" else deepseek.candidate(text, args.model)
            plan, _ = build_plan(case, text, candidate, args.planner, fingerprints)
            raw = json_bytes(plan)
            with args.proposal.open("xb") as stream:
                stream.write(raw)
            change = plan["change"]
            print(f"[{change['section']}] {change['key']}: {change['old']} -> {change['new']}")
            print(f"Proposal: {args.proposal}")
            print(f"Approval SHA-256: {sha256_bytes(raw)}")
        else:
            raw = read_bounded(args.proposal, 16_384)
            plan, patched = verify_plan(raw, args.approve_sha256, case, fingerprints)
            attempt, receipt = run(plan, raw, patched, case.msx, files, args.output)
            result = receipt["result"]
            print(f"EPANET-MSX completed. Node {result['node']}, {result['periods']} report times.")
            for name, curve in result["curves"].items():
                print(f"{name}: {curve['first']:.6g} -> {curve['last']:.6g} {curve['unit']}")
            print(f"Outputs: {attempt}")
            print("Output integrity: PASS. Independent numerical validation: NOT_EVALUATED.")
    except (OSError, ValueError) as exc:
        parser.exit(2, f"msx-agent: {exc}\n")
    return 0
