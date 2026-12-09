"""One real mentor turn end to end, printing timings. Usage:
    python scripts/smoke_turn.py [mentor_model_id] [guard_model_id]
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.container import Container
from app.core.config import load_settings


async def main() -> None:
    mentor = sys.argv[1] if len(sys.argv) > 1 else "local-gemma2-2b"
    guard = sys.argv[2] if len(sys.argv) > 2 else "local-gemma2-2b"
    settings = load_settings(env="dev", overrides={"llm": {"roles": {"mentor": [mentor], "guard": [guard],
                                                                     "judge": [mentor]}}})
    c = Container(settings)
    await c.startup()
    session, _opening = await c.engine.start_session(next(iter(c.packs)))
    for text in ["The UK wants to stop under-16s having social media accounts from May 2027.",
                 "What do you think, is the ban a good idea?"]:
        session = await c.store.get(session.id)
        t0 = time.perf_counter()
        result = await c.engine.handle_message(session, text)
        print(json.dumps({"student": text, "reply": result.reply, "category": result.category,
                          "seconds": round(time.perf_counter() - t0, 1), "debug": result.debug}, indent=1, default=str))
    await c.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
