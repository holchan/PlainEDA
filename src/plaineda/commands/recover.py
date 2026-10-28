"""Review pending publications and explicitly restore unchanged interrupted operations."""

from __future__ import annotations

import argparse
from pathlib import Path

from plaineda.commands.footprint import CommandGroup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, canonical_json, freeze, sequence, table, text
from plaineda.core.recovery import (
    GroupJournal,
    Journal,
    RecoveryPlan,
    identifier,
    read_record,
    recover,
    recover_group,
    unlinked,
)
from plaineda.core.workspace import Workspace
from plaineda.core.writer_lock import peek_owner


def parser(sub: CommandGroup) -> argparse.ArgumentParser:
    command = sub.add_parser("recover", help="Review and recover interrupted publications")
    command.add_argument("transaction", nargs="?", help="Transaction or publication group UUID")
    command.add_argument("--state", type=Path, help="Use a specific recovery-state directory")
    command.add_argument("--apply", action="store_true", help="Apply the guarded recovery plan")
    command.add_argument("--all", action="store_true", help="Include completed transaction history")
    return command


def _member(plan: RecoveryPlan) -> dict[str, object]:
    return {
        "id": plan.journal.identity,
        "phase": plan.journal.phase,
        "action": plan.action,
        "destination": str(plan.journal.destination),
        "candidate": str(plan.journal.candidate),
        "previous": str(plan.journal.previous),
    }


def review(state: Path, identity: str, apply: bool) -> Table:
    identifier(identity)
    group_path = state / "groups" / identity / "journal.json"
    if not group_path.exists():
        journal = Journal.load(state, identity)
        if journal.group is not None:
            identity = journal.group
            group_path = state / "groups" / identity / "journal.json"
    if group_path.exists():
        result = recover_group(state, identity, apply=apply)
        return table(
            freeze(
                {
                    "id": identity,
                    "kind": "group",
                    "phase": result.group.phase,
                    "applied": apply,
                    "members": [_member(p) for p in result.members],
                }
            )
        )
    result = recover(state, identity, apply=apply)
    return table(
        freeze(
            {
                "id": identity,
                "kind": "publication",
                "phase": result.journal.phase,
                "applied": apply,
                "members": [_member(result)],
            }
        )
    )


def pending(state: Path, *, all_history: bool = False) -> tuple[str, ...]:
    unlinked(state)
    identities: list[str] = []
    members: set[str] = set()
    for path in sorted((state / "groups").glob("*/journal.json")):
        try:
            group = GroupJournal.load(state, path.parent.name)
            members.update(group.members)
            journals = tuple(Journal.load(state, member) for member in group.members)
            if (
                all_history
                or group.phase not in {"committed", "aborted", "recovered"}
                or any(peek_owner(journal.lock) == journal.owner for journal in journals)
            ):
                identities.append(group.identity)
        except (OSError, ValueError):
            identities.append(path.parent.name)
    for path in sorted((state / "transactions").glob("*/journal.json")):
        if path.parent.name in members:
            continue
        try:
            data = read_record(path)
            if all_history or data.get("phase") not in {"committed", "aborted", "rolled_back"}:
                identities.append(identifier(path.parent.name))
            elif data.get("schema") == "plaineda/transaction/2":
                journal = Journal.load(state, path.parent.name)
                if peek_owner(journal.lock) == journal.owner:
                    identities.append(journal.identity)
        except (OSError, ValueError):
            identities.append(path.parent.name)
    return tuple(identities)


def run(args: argparse.Namespace, workspace: Workspace | None) -> int:
    if args.state is not None:
        state: Path = args.state.absolute()
    elif workspace is not None:
        state = workspace.root / workspace.paths.state
    else:
        raise PlainEDAError("RECOVERY_STATE_REQUIRED", "Select a workspace or use --state PATH.")
    if args.apply and args.transaction is None:
        raise PlainEDAError("RECOVERY_SELECTION_REQUIRED", "Select the operation to recover.")
    if args.transaction is not None:
        records = (review(state, args.transaction, args.apply),)
    else:
        records_list: list[Table] = []
        for identity in pending(state, all_history=args.all):
            try:
                records_list.append(review(state, identity, False))
            except (OSError, ValueError) as exc:
                records_list.append(
                    table(
                        freeze(
                            {
                                "id": identity,
                                "error": (
                                    exc.diagnostic.code
                                    if isinstance(exc, PlainEDAError)
                                    else "RECOVERY_INVALID"
                                ),
                                "message": str(exc),
                                "location": exc.diagnostic.location
                                if isinstance(exc, PlainEDAError)
                                else "",
                                "remedy": exc.diagnostic.remedy
                                if isinstance(exc, PlainEDAError)
                                else "",
                            }
                        )
                    )
                )
        records = tuple(records_list)
    if args.json:
        print(
            canonical_json(
                Table().with_field("state", str(state)).with_field("operations", records)
            )
        )
    elif not records:
        print("No pending publications.")
    else:
        for record in records:
            print(f"Operation: {record.get('id')}")
            if record.get("error") is not None:
                print(f"  {record.get('error')}: {record.get('message')}")
                continue
            print(f"  State: {record.get('phase')}")
            for member in sequence(record.get("members")):
                item = table(member)
                print(f"  {item.get('action')}: {item.get('destination')}")
                print(f"    Retained files: {Path(text(item.get('candidate'))).parent}")
        if not args.apply:
            print("Review an operation with recover UUID; apply it with recover UUID --apply.")
    return 0
