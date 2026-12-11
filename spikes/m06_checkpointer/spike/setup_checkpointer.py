"""One-shot ``setup()``, as the ``migrate`` service would run it.

APP_DATABASE_URL=<url> uv run --locked python -m spike.setup_checkpointer
"""

import os
import sys

from spike.db import open_saver, run


async def main(database_url: str) -> None:
    async with open_saver(database_url, max_size=1) as (_, saver):
        await saver.setup()


if __name__ == "__main__":
    url = os.environ.get("APP_DATABASE_URL")
    if not url:
        sys.exit("setup_checkpointer: APP_DATABASE_URL is not set")
    run(main(url))
    print("setup_checkpointer: ok")
