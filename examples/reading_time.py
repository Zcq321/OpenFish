"""Run with python -m examples.reading_time from the OpenFish source directory."""

from pydantic import Field
from openfish.tools import Args, Tool, register


class ReadingArgs(Args):
    characters: int = Field(ge=1, le=100_000)


async def reading_time(root, owner, args):
    """Estimate minutes for reading Chinese text at 300 characters per minute."""
    return {"estimated_minutes": (args.characters + 299) // 300}


def install():
    return register(
        Tool(
            name="reading_time",
            description="Estimate reading time at 300 characters per minute",
            parameters=ReadingArgs,
            run=reading_time,
            parallel=True,
            idempotent=True,
            timeout=1,
            retries=0,
        )
    )


if __name__ == "__main__":
    import runpy

    install()
    runpy.run_module("openfish", run_name="__main__")
