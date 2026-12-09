"""Command line interface: `athena-asks` after `uv sync` (or `python -m app.cli`).

  athena-asks chat [--pack ID] [--model ID]      talk to the mentor in the terminal
  athena-asks models                              which models are configured / usable
  athena-asks packs validate                      check every context pack
  athena-asks news headlines --feed indianexpress-technology [--q "social media"]
  athena-asks news draft --topic "..." --feed bbc-technology --q "social media"
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import textwrap

from app.container import Container
from app.core.config import load_settings
from app.core.logging import configure_logging
from app.knowledge.pack import load_pack
from app.news.drafter import draft_pack, write_draft
from app.news.providers import NewsProviderError, get_provider

WRAP = 92


def say(who: str, text: str) -> None:
    print(f"\n{who}:")
    for para in text.split("\n"):
        print(textwrap.fill(para, WRAP, initial_indent="  ", subsequent_indent="  ") if para.strip() else "")


async def cmd_chat(args: argparse.Namespace) -> int:
    c = Container(load_settings(env=args.env))
    await c.startup()
    pack_id = args.pack or next(iter(c.packs))
    pack = c.packs[pack_id]
    session, opening = await c.engine.start_session(pack_id, args.model, args.region)
    print(f"\n=== {pack.title} ===\n{pack.summary}\n")
    for s in pack.sources:
        print(f"  [{s.id}] {s.title} ({s.publisher}, {s.date})")
    print("\nCommands: /sources  /source S2  /score  /details  /quit (deletes the session)")
    say("Mentor", opening.reply)
    details = False
    while True:
        try:
            text = input("\nYou: ").strip()
        except (EOFError, KeyboardInterrupt):
            text = "/quit"
        if not text:
            continue
        if text == "/quit":
            await c.store.delete(session.id)
            print("Session deleted. Bye!")
            break
        if text == "/details":
            details = not details
            print(f"details {'on' if details else 'off'}")
            continue
        if text == "/sources":
            for s in pack.sources:
                print(f"  [{s.id}] {s.title}")
            continue
        if text.startswith("/source"):
            src = pack.source(text.split()[-1].upper())
            say(src.id if src else "?", src.text if src else "Unknown source id")
            continue
        if text == "/score":
            report = await c.engine.score(await c.store.get(session.id))
            if report.status != "scored":
                say("Score", report.message)
                continue
            lines = [f"{report.total}/{report.max_total} ({report.level}) via {report.method}"]
            for d in report.dimensions:
                lines.append(f"{d.name}: {d.score}/3 - {d.feedback}" + (f' (you said: "{d.quote}")' if d.quote else ""))
            lines += [f"Next step: {report.next_step}", report.note]
            say("Score", "\n".join(lines))
            continue
        session = await c.store.get(session.id)
        if session is None:
            print("Session expired.")
            break
        result = await c.engine.handle_message(session, text)
        say("Mentor", result.reply)
        if result.safety:
            for h in result.safety.helplines:
                print(f"    * {h['name']}: {h['contact']}" + (f" ({h['note']})" if h.get("note") else ""))
        for n in result.notices:
            print(f"  note: {n}")
        if details:
            print("  " + json.dumps({"category": result.category, "kind": result.kind, "model": result.debug.get("model"),
                                     "citations": result.citations, "not_in_pack": result.not_in_pack,
                                     "violations": result.debug.get("violations")}, default=str))
    await c.shutdown()
    return 0


async def cmd_models(args: argparse.Namespace) -> int:
    c = Container(load_settings(env=args.env))
    await c.startup()
    for row in c.router.models_status():
        mark = "OK " if row["available"] else "-- "
        roles = ",".join(row["roles"]) or "-"
        print(f"{mark}{row['id']:<20} {row['provider']:<12} roles={roles:<22} {row['reason'] or ''}")
    for role in c.settings.llm.roles:
        usable = [m for m in c.router.chain_for(role) if c.registry.availability(m)[0]]
        print(f"role {role:<7} -> {usable[0] if usable else 'NO MODEL AVAILABLE'}")
    await c.shutdown()
    return 0


def cmd_packs_validate(args: argparse.Namespace) -> int:
    settings = load_settings(env=args.env)
    root = settings.resolve_path(settings.knowledge.packs_dir)
    status = 0
    for file in sorted(root.glob("**/pack.yaml")):
        try:
            pack = load_pack(file)
        except Exception as exc:
            print(f"FAIL {file.relative_to(root)}: {exc}")
            status = 1
            continue
        warnings = pack.lint()
        print(f"{'WARN' if warnings else 'OK  '} {file.relative_to(root)} ({pack.id}, {len(pack.sources)} sources)")
        for w in warnings:
            print(f"     - {w}")
    return status


async def cmd_news(args: argparse.Namespace) -> int:
    settings = load_settings(env=args.env)
    c = Container(settings)
    try:
        provider = get_provider(args.provider, settings, c.secrets)
        articles = await provider.headlines(feed=args.feed, query=args.q, limit=args.limit)
    except NewsProviderError as exc:
        print(f"error: {exc}")
        return 1
    if args.news_cmd == "headlines":
        for a in articles:
            print(f"- {a.title}\n  {a.outlet} | {a.published}\n  {a.url}")
        print(f"\n{len(articles)} article(s)")
        return 0
    pack, warnings = draft_pack(articles, args.topic)
    path = write_draft(pack, settings.resolve_path(settings.knowledge.packs_dir))
    print(f"Draft written to {path}")
    for w in warnings:
        print(f"  warning: {w}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="athena-asks", description="Athena Asks: a news mentor for 14-18 year olds")
    parser.add_argument("--env", default=None, help="settings environment (dev | test | prod)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    chat = sub.add_parser("chat", help="chat with the mentor in the terminal")
    chat.add_argument("--pack")
    chat.add_argument("--model", help="preferred mentor model id (see `models`)")
    chat.add_argument("--region", help="helpline region, e.g. IN, UK, US")

    sub.add_parser("models", help="list configured models and availability")

    packs = sub.add_parser("packs", help="context pack tools")
    packs.add_argument("packs_cmd", choices=["validate"])

    news = sub.add_parser("news", help="browse free news sources / draft a pack")
    news.add_argument("news_cmd", choices=["headlines", "draft"])
    news.add_argument("--provider", default="rss", choices=["rss", "gnews", "guardian"])
    news.add_argument("--feed", default="indianexpress-technology", help="feed name from settings or a URL")
    news.add_argument("--q", help="keywords that must appear")
    news.add_argument("--limit", type=int, default=15)
    news.add_argument("--topic", default="Untitled story", help="draft pack title")

    args = parser.parse_args(argv)
    settings = load_settings(env=args.env)
    configure_logging("WARNING" if args.cmd == "chat" else settings.logging.level, json_format=False)
    if args.cmd == "chat":
        return asyncio.run(cmd_chat(args))
    if args.cmd == "models":
        return asyncio.run(cmd_models(args))
    if args.cmd == "packs":
        return cmd_packs_validate(args)
    if args.news_cmd == "draft" and args.topic == "Untitled story":
        parser.error("news draft needs --topic")
    return asyncio.run(cmd_news(args))


if __name__ == "__main__":
    sys.exit(main())
