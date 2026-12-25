"""Observe and step an independent Player. Run with python -m examples.auto_control_demo."""

import argparse
import json

from arkrogue.player.session_client import BattleSessionClient


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pid", type=int)
    args = parser.parse_args()
    session = BattleSessionClient(args.pid)
    session.pause()
    session.step(frames=2)
    print(json.dumps(session.snapshot(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
