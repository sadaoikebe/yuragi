"""Download missing Mozc dictionary files.

  python -m tools.eval.fetch_mozc_dict [--out DIR]     (default third_party/mozc_oss_dict/<commit>)

The files come from the google/mozc commit in yuragi/lattice/mozc_dict.py
(UPSTREAM_COMMIT). After changing that line, run this again.
"""

from __future__ import annotations

import argparse
import sys
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

from yuragi.lattice.mozc_dict import DICT_DIR, RUNTIME_FILES, TABLE_FILES, UPSTREAM_COMMIT

BASE = f"https://raw.githubusercontent.com/google/mozc/{UPSTREAM_COMMIT}/src/data/"
FILES = [*RUNTIME_FILES, "evaluation.tsv", "README.txt", "README.md"]


def main(argv=()) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=DICT_DIR,
                        help="directory for this Mozc commit (installer: shared/dict/<commit>)")
    out = parser.parse_args(argv).out
    out.mkdir(parents=True, exist_ok=True)
    for name in FILES:
        target = out / name
        if target.is_file():
            continue
        source = TABLE_FILES.get(name, "dictionary_oss") + "/" + name
        print("GET", source, flush=True)
        # An interrupted download must never look like a completed file.
        with TemporaryDirectory(dir=out) as tmp:
            partial = Path(tmp) / name
            urllib.request.urlretrieve(BASE + source, partial)
            partial.replace(target)


if __name__ == "__main__":
    main(sys.argv[1:])
