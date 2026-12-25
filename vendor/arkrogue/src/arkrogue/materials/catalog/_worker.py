"""Build the catalog in an isolated local process."""

import argparse
from pathlib import Path

from arkrogue.core.runtime_paths import CODEC_SOURCE, PYTHON_TOOLS, STATE
from arkrogue.core.state_access import state_lease
from .builder import write_catalogs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--materials", type=Path, required=True)
    parser.add_argument("--resource-index", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--topics", nargs="+", required=True)
    args = parser.parse_args()
    with state_lease(STATE):
        write_catalogs(
            args.materials,
            args.resource_index,
            args.output,
            PYTHON_TOOLS,
            CODEC_SOURCE,
            topic_ids=args.topics,
        )


if __name__ == "__main__":
    main()
