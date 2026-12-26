#!/usr/bin/env python3
"""
Repository Wrapped: an Atmire-branded, Spotify-Wrapped-style year in review for a DSpace
repository (repository mode) or for its individual users (user mode, or a file of emails).

READ-ONLY. The script only sends GET requests to the DSpace REST API (no Solr, no server
access needed). It never creates, changes or deletes anything. It does need a site administrator account,
because only an administrator may list other people's drafts and workflow tasks.

Every request is paced (adaptive delay, one request at a time, backoff on 429/5xx,
Retry-After honoured): see polite.py.

Usage:
    python -m examples.repository_wrapped.main
    python -m examples.repository_wrapped.main --mode repository --year 2026 --top 15
    python -m examples.repository_wrapped.main --mode user --email jane@example.org
    python -m examples.repository_wrapped.main --mode users-file --emails-file people.txt
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import getpass
import json
import re
import sys
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from rich.console import Console

from dspace_client import (
    AuthenticationError,
    DSpaceAuthClient,
    DSpaceClient,
    ServerVersionMismatchError,
)
from dspace_client.exceptions import DSpaceAPIError

if __package__ in (None, ""):  # run as a plain script: make the package importable
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = "examples.repository_wrapped"

from .answers import SavedAnswers, find_expired, remove_expired
from .collect import Collector, ScanNotConfirmedError, explain, is_timeout
from .polite import MIN_GAP, PoliteThrottle, ServerBusyError
from .render import PdfPrinter, render_repository, render_user

# DEVELOPER DECLARES: written for DSpace 7.6 and 9.x (every REST endpoint, discovery
# configuration and provenance format used was checked against the 7.6.7 and 9.4 sources;
# DSpace 8 sits in between and is included).
TARGET_VERSIONS = ["7.6", "8.0", "9.0"]
SCRIPT_AUTHORS = "Bram Luyten (Atmire)"
USER_AGENT = "dspace-repository-wrapped/0.1 (+https://github.com/atmire/dspace-python-client)"
LOGIN_ATTEMPTS = 3

console = Console()


def ask(prompt: str, default: str | None = None) -> str:
    hint = f" (Enter for {default})" if default else ""
    value = console.input(f"[bold]{prompt}[/bold]{hint}: ").strip()
    return value or (default or "")


def default_year(now: datetime | None = None) -> int:
    """This year from July onwards, otherwise last year (a January run wraps last year)."""
    now = now or datetime.now()
    return now.year if now.month >= 7 else now.year - 1


def read_emails(path: Path) -> list[str]:
    """One address per line; blank lines and # comments ignored; duplicates dropped."""
    seen: list[str] = []
    # utf-8-sig: Windows Notepad may start the file with a byte-order mark.
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line and line.lower() not in (s.lower() for s in seen):
            seen.append(line)
    return seen


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "report"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Repository Wrapped: a year in review as an Atmire-branded PDF."
    )
    p.add_argument("--url", help="DSpace base URL (without /server)")
    p.add_argument("--user", help="site administrator email")
    p.add_argument("--year", type=int)
    p.add_argument("--mode", choices=["repository", "user", "users-file"])
    p.add_argument("--email", help="user mode: the account's email address")
    p.add_argument("--emails-file", type=Path, help="users-file mode: one email address per line")
    p.add_argument(
        "--top", type=int, help="repository mode: how many top users to list (default 10)"
    )
    p.add_argument("--hint-limit", type=int, default=10, help="max items per 'next year' list")
    p.add_argument(
        "--access-scan",
        type=int,
        default=500,
        help="DSpace 7 only: how many items with files to check one by one for embargoes "
        "(DSpace 8 and later count them with one search)",
    )
    p.add_argument(
        "--scan-limit",
        type=int,
        default=20_000,
        help="read at most this many of the year's new items in full (100 per request)",
    )
    p.add_argument(
        "--usage-item-cap",
        type=int,
        default=None,
        help="user reports with Atmire CUA: look up usage for at most this many of the "
        "items a person deposited in the year, newest first (default: all of them)",
    )
    p.add_argument(
        "--request-timeout",
        type=float,
        default=120.0,
        help="seconds to wait for one answer before giving up (default 120); pages shrink "
        "automatically when the server is slow",
    )
    p.add_argument(
        "--full-scan",
        action="store_true",
        help="user reports: always read all of the year's items, for approval counts and "
        "the depositor ranking (done anyway when the year has at most 3,000 items, or "
        "for a users file of 3 or more people)",
    )
    p.add_argument(
        "--confirm-above",
        type=int,
        default=1000,
        help="ask before a long read (the year's items, or one person's) when there are more "
        "than this many items (default 1000)",
    )
    p.add_argument(
        "--fresh",
        action="store_true",
        help="read all of the year's items again, even when an earlier run (in the last 24 "
        "hours) already read some of them",
    )
    p.add_argument(
        "--yes",
        action="store_true",
        help="do not ask before long reads (for unattended runs)",
    )
    p.add_argument(
        "--persons",
        choices=("exclude", "include"),
        help="leave Person profiles (dspace.entity.type = Person) out of the counts, or keep "
        "them (default: exclude; asked when the repository has any)",
    )
    p.add_argument("--out", type=Path, default=Path("wrapped-reports"))
    p.add_argument("--ui-url", help="public UI URL for links (default: what the server reports)")
    p.add_argument(
        "--min-delay",
        type=float,
        default=2.0,
        help="never less than this between requests (s); 2 s is the floor and cannot be lowered",
    )
    p.add_argument("--initial-delay", type=float, default=2.0)
    p.add_argument("--max-delay", type=float, default=15.0)
    p.add_argument("--no-pdf", action="store_true", help="write HTML and JSON only")
    p.add_argument("--skip-version-check", action="store_true")
    return p.parse_args(argv)


def resolve_inputs(args: argparse.Namespace) -> None:
    args.url = (args.url or ask("DSpace base URL (e.g. https://repo.example.org)")).rstrip("/")
    args.url = args.url.removesuffix("/server")
    args.user = args.user or ask("Site administrator email")
    if not args.year:
        args.year = int(ask("Which year should be wrapped?", str(default_year())))
    if not args.mode:
        console.print(
            "Wrap what?\n  [bold]1[/bold] the whole repository\n  [bold]2[/bold] one user account"
            "\n  [bold]3[/bold] every account in a text file (one email per line)"
        )
        args.mode = {"1": "repository", "2": "user", "3": "users-file"}.get(
            ask("Choice", "1"), "repository"
        )
    if args.mode == "user" and not args.email:
        args.email = ask("Email address of the account")
    if args.mode == "users-file" and not args.emails_file:
        args.emails_file = Path(ask("Path to the file with email addresses"))
    if args.mode == "repository" and args.top is None:
        args.top = int(ask("How many top users should be listed?", "10"))
    args.top = args.top or 10


async def login(
    args: argparse.Namespace, throttle: PoliteThrottle
) -> tuple[DSpaceAuthClient, DSpaceClient, str] | None:
    password = getpass.getpass("Admin password: ")
    auth = DSpaceAuthClient(args.url, timeout=args.request_timeout)
    auth.show_atmire_promo = True
    await auth._ensure_client()
    if auth.client is not None:
        auth.client.headers["User-Agent"] = USER_AGENT
        throttle.install(auth.client)
    console.print(f"Logging in to {args.url} as {args.user}…")
    jwt = None
    for attempt in range(1, LOGIN_ATTEMPTS + 1):
        try:
            jwt, _status = await auth.authenticate(args.user, password)
            break
        except AuthenticationError as exc:
            if not exc.credential_failure or attempt == LOGIN_ATTEMPTS:
                console.print(f"[red]Login failed:[/red] {exc}")
                await auth.close()
                return None
            console.print(
                f"[yellow]Incorrect password.[/yellow] {LOGIN_ATTEMPTS - attempt} tries left."
            )
            password = getpass.getpass("Admin password: ")
    client = DSpaceClient(
        base_url=args.url,
        jwt_token=jwt,
        csrf_token=auth.csrf_token,
        http_client=auth.client,
        target_versions=TARGET_VERSIONS,
        courtesy_delay=0,  # pacing is PoliteThrottle's job; no second, fixed delay on top
    )
    if args.skip_version_check:
        console.print("[yellow]Skipping the server version check (--skip-version-check).[/yellow]")
    else:
        try:
            await client.verify_server_version(raise_on_mismatch=True)
        except ServerVersionMismatchError as exc:
            console.print(
                f"[red]{exc}[/red]\nThis script supports DSpace {', '.join(TARGET_VERSIONS)}. "
                "Use --skip-version-check only if you know the server is compatible."
            )
            await auth.close()
            return None
    console.print("Checking that the account is a site administrator…")
    me = await client.get_current_eperson()
    if not me or not await client.is_site_admin(str(me["uuid"])):
        console.print(
            "[red]This account is not a site administrator.[/red] Wrapped reports need one, to "
            "read other people's drafts and workflow tasks."
        )
        await auth.close()
        return None
    return auth, client, password


async def refresh(
    auth: DSpaceAuthClient, client: DSpaceClient, user: str, password: str, force: bool = False
) -> None:
    """Keep the login fresh during long runs (DSpace logins expire after about 30 minutes)."""
    jwt = await auth.ensure_session(user, password, force=force)
    client.jwt_token = auth.jwt_token or jwt
    if auth.csrf_token:
        client.csrf_token = auth.csrf_token


async def server_root(client: DSpaceClient) -> dict:
    response = await client._http.get(
        f"{client.base_url}/server/api", headers=client._get_headers()
    )
    data: dict = response.json() if response.status_code == 200 else {}
    return data


def record_persons(report: Any, collector: Collector) -> None:
    """Say in the JSON whether Person profiles were part of the figures."""
    if collector.persons_total:
        report.person_profiles = "left out" if collector.exclude_persons else "included"
        report.person_profiles_total = collector.persons_total


def write_outputs(out_dir: Path, stem: str, html: str, data: Any) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    html_path = out_dir / f"{stem}.html"
    html_path.write_text(html, encoding="utf-8")
    (out_dir / f"{stem}.json").write_text(
        json.dumps(asdict(data), indent=2, default=str), encoding="utf-8"
    )
    return html_path


def report_busy(exc: ServerBusyError, collector: Collector | None) -> None:
    console.print(f"[red bold]{exc}[/red bold]")
    if collector is not None:
        console.print(f"[red]  while {collector.step}[/red]")
    console.print(
        "Nothing was changed on the server. Try again later, outside busy hours; finished "
        "parts of the year's read are saved and will be reused."
    )


def report_failure(
    exc: BaseException, collector: Collector | None, args: argparse.Namespace
) -> None:
    """Say what failed, where, and what to try: never just "Request failed:"."""
    console.print(f"[red bold]The run stopped: {explain(exc)}[/red bold]")
    if collector is not None:
        console.print(f"[red]  while {collector.step}[/red]")
        if collector.last_request:
            console.print(f"[red]  last request: {collector.last_request[:300]}[/red]")
    detail = str(exc).strip()
    if detail and detail != explain(exc):
        console.print(f"  {detail[:500]}")
    if is_timeout(exc):
        console.print(
            f"[yellow]The server did not answer within {args.request_timeout:.0f}s, even for "
            "small pages. It may be busy: try again later, or allow more time with "
            "--request-timeout 300.[/yellow]"
        )


def clean_expired(args: argparse.Namespace) -> None:
    """
    Offer to delete saved data older than 24 hours: no run uses it any more, and it holds
    names, email addresses and titles in a hidden folder that is easy to forget.
    """
    cache_dir = args.out / ".cache"
    found = find_expired(cache_dir)
    if not found:
        return
    console.print(
        f"Saved data from earlier runs in {cache_dir} is older than 24 hours: "
        f"{found.describe()}. It is no longer used, and holds names and email addresses."
    )
    if args.yes:
        answer = "y"
    elif sys.stdin.isatty():
        answer = ask("Delete it now? (y/n)", "y")
    else:
        console.print("  Kept (no terminal to ask). Run with --yes to delete it.")
        return
    if answer.strip().lower().startswith("y"):
        remove_expired(found)
        console.print("  Deleted. Saved data from the last 24 hours is kept.")
    else:
        console.print("  Kept.")


async def run(args: argparse.Namespace) -> int:
    clean_expired(args)
    resolve_inputs(args)
    if args.min_delay < MIN_GAP or args.initial_delay < MIN_GAP:
        console.print(
            f"[yellow]Requests are always at least {MIN_GAP:g} s apart, to keep the server "
            "comfortable; using that instead of a shorter delay.[/yellow]"
        )
    throttle = PoliteThrottle(
        initial_delay=args.initial_delay,
        min_delay=args.min_delay,
        max_delay=args.max_delay,
        console=console,
    )
    started = datetime.now()
    try:
        session = await login(args, throttle)
    except ServerBusyError as exc:
        report_busy(exc, None)
        return 1
    if session is None:
        return 1
    auth, client, password = session
    printer: PdfPrinter | None = None
    collector: Collector | None = None
    try:
        root = await server_root(client)
        ui_url = args.ui_url or str(root.get("dspaceUI") or args.url)
        repo_name = str(root.get("dspaceName") or urlsplit(args.url).netloc)
        cache_dir = args.out / ".cache"
        cache_stem = f"{slug(urlsplit(args.url).netloc)}-{args.year}"
        collector = Collector(
            client,
            year=args.year,
            ui_url=ui_url,
            console=console,
            hint_limit=args.hint_limit,
            access_scan=args.access_scan,
            scan_limit=args.scan_limit,
            usage_item_cap=args.usage_item_cap,
            confirm_above=args.confirm_above,
            assume_yes=args.yes,
            ask=ask if sys.stdin.isatty() else None,
            cache_path=cache_dir / f"{cache_stem}-items.json",
            answers=SavedAnswers(cache_dir / f"{cache_stem}-answers.jsonl", fresh=args.fresh),
            fresh=args.fresh,
            scan_for_users=args.full_scan
            or (args.mode == "users-file" and len(read_emails(args.emails_file)) >= 3),
            keep_session=lambda force: refresh(auth, client, args.user, password, force),
            exclude_persons=args.persons != "include",
            pace=throttle.install,
        )
        persons = await collector.count_persons()  # one count; also shown in the report
        if persons and args.persons is None and sys.stdin.isatty():
            answer = ask(
                f"This repository has {persons:,} Person profiles. Include them in the counts "
                "and lists? (y/n)",
                "n",
            )
            collector.exclude_persons = not answer.strip().lower().startswith("y")
        if persons:
            console.print(
                f"Person profiles ({persons:,}): "
                + ("left out of the counts." if collector.exclude_persons else "counted.")
            )
        if not collector.exclude_persons:
            collector.cua.person_ids = None
        if not args.no_pdf:
            printer = await PdfPrinter().__aenter__()
        jobs: list[tuple[Path, Path]] = []
        host = slug(urlsplit(args.url).netloc)

        if args.mode == "repository":
            console.print(f"[bold]Wrapping {repo_name} for {args.year}…[/bold]")
            repo = await collector.repository_year(root, args.top)
            notes = collector.scan_notes()
            record_persons(repo, collector)
            stem = f"{args.year}-wrapped-{host}"
            jobs.append(
                (
                    write_outputs(args.out, stem, render_repository(repo, notes=notes), repo),
                    args.out / f"{stem}.pdf",
                )
            )
        else:
            emails = [args.email] if args.mode == "user" else read_emails(args.emails_file)
            summary: list[dict[str, Any]] = []
            for n, email in enumerate(emails, 1):
                await refresh(auth, client, args.user, password)
                console.print(f"[bold][{n}/{len(emails)}] {email}[/bold]")
                eperson = await collector.find_eperson(email)
                if not eperson:
                    console.print("[yellow]  no account with this email; skipped[/yellow]")
                    summary.append({"email": email, "status": "no such account"})
                    continue
                user = await collector.user_year(eperson)
                notes = collector.scan_notes() + user.notes
                record_persons(user, collector)
                stem = f"{args.year}-wrapped-{slug(email)}"
                html_path = write_outputs(
                    args.out, stem, render_user(user, repo_name=repo_name, notes=notes), user
                )
                jobs.append((html_path, args.out / f"{stem}.pdf"))
                if printer:
                    await printer.print(*jobs[-1])
                summary.append(
                    {
                        "email": email,
                        "status": "ok",
                        "name": user.name,
                        "deposited": user.deposited,
                        "approvals": user.approvals,
                        "drafts": user.drafts_total,
                        "open_tasks": user.tasks_total,
                        "views": user.usage.views if user.usage else "",
                        "downloads": user.usage.downloads if user.usage else "",
                        "file": f"{stem}.pdf" if printer else f"{stem}.html",
                    }
                )
            if args.mode == "users-file":
                summary_path = args.out / f"{args.year}-wrapped-summary.csv"
                fields = sorted(
                    {k for row in summary for k in row}, key=lambda k: (k != "email", k)
                )
                with summary_path.open("w", newline="", encoding="utf-8") as fh:
                    writer = csv.DictWriter(fh, fieldnames=fields)
                    writer.writeheader()
                    writer.writerows(summary)
                console.print(f"Summary: {summary_path}")
            jobs = jobs if not printer else []  # already printed one by one

        if printer:
            for html_path, pdf_path in jobs:
                await printer.print(html_path, pdf_path)
        console.print(f"[green]Done.[/green] Reports are in {args.out.resolve()}")
    except ScanNotConfirmedError as exc:
        console.print(f"[yellow]{exc}[/yellow]")
        return 1
    except ServerBusyError as exc:
        report_busy(exc, collector)
        return 1
    except (DSpaceAPIError, httpx.HTTPError) as exc:
        report_failure(exc, collector, args)
        return 1
    finally:
        if printer:
            await printer.__aexit__(None, None, None)
        s = throttle.stats
        if collector is not None and collector.answers.describe():
            console.print(collector.answers.describe())
        console.print(
            f"{s.requests} requests in {(datetime.now() - started).total_seconds():.0f}s, "
            f"{s.slept_seconds:.0f}s of it spent pacing; {s.load_signals} load signals "
            f"(429/503) from the server; final delay {throttle.current_delay:.2f}s."
        )
        await auth.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(run(parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
