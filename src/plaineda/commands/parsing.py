"""Parser registration shared by the command modules."""

import argparse
from typing import Protocol


class CommandGroup(Protocol):
    def add_parser(self, name: str, *, help: str = "") -> argparse.ArgumentParser: ...
