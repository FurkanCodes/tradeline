"""Human-side commands: seed the demo store, list pending writes, approve one.

    python -m tradeline.storeops seed
    python -m tradeline.storeops pending
    python -m tradeline.storeops approve <action-id>    # shows the change, asks, prints a token

Approving runs on a machine that holds CONFIRM_SECRET, which the MCP client never sees;
that separation is what keeps the model from approving its own writes.
"""

from __future__ import annotations

import argparse
import getpass
import sys

from tradeline.core.db import apply_schemas, init_pool
from tradeline.storeops import approvals
from tradeline.storeops.store import DEFAULT_SEED, seed_demo


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tradeline.storeops")
    sub = parser.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("seed", help="load the demo store from a seed file (replaces its contents)")
    s.add_argument("--path", default=str(DEFAULT_SEED))
    sub.add_parser("pending", help="list pending write actions")
    a = sub.add_parser("approve", help="approve one pending action and print its confirmation token")
    a.add_argument("action_id")
    a.add_argument("--as", dest="approver", default=getpass.getuser())
    a.add_argument("--yes", action="store_true", help="skip the interactive prompt")
    args = parser.parse_args(argv)

    init_pool()
    apply_schemas()
    if args.cmd == "seed":
        seed = seed_demo(args.path)
        print(f"seeded {len(seed['products'])} products, {len(seed['orders'])} orders (store clock {seed['now']})")
    elif args.cmd == "pending":
        for row in approvals.list_pending():
            print(f"{row['id']}  {row['created_at']:%Y-%m-%d %H:%M}  by {row['requested_by']}\n    {row['preview']}")
    else:
        row = approvals.get_pending(args.action_id)
        if row is None or row["status"] != "pending":
            print(f"no pending action {args.action_id}", file=sys.stderr)
            return 1
        print(f"Requested by {row['requested_by']} at {row['created_at']:%Y-%m-%d %H:%M}:\n  {row['preview']}")
        if not args.yes and input("Approve exactly this change? [y/N] ").strip().lower() != "y":
            print("not approved")
            return 1
        print(approvals.issue_confirmation(args.action_id, args.approver))
    return 0


if __name__ == "__main__":
    sys.exit(main())
