"""Optional offline estimate of generated B2+B3 bodies, excluding wrapper and schema."""
from unittest.mock import patch

from fixtures import CASES, templates
from replay import Trace


def tokens(case, tokenizer, channel, old):
    trace = Trace(case)
    counts = []
    for stage in [2, 3]:
        trace.stage = stage
        trace.stage_card(channel, old, False)
        counts.append(len(tokenizer.encode_ordinary(trace.bodies[stage])))
    return sum(counts)


def main():
    import tiktoken
    if tiktoken.__version__ != "0.14.0":
        raise SystemExit("expected tiktoken 0.14.0")
    # The encoding must already exist in the local cache. No implicit network fetches.
    with patch("tiktoken.load.read_file", side_effect=SystemExit("o200k_base is not cached")):
        tokenizer = tiktoken.get_encoding("o200k_base")
    old = templates()
    print("B2+B3 only, estimated tokens, tiktoken 0.14.0 o200k_base")
    print("case        baseline  message   output  reduction(message)")
    for case in CASES:
        if not case.direct:
            base, msg, out = [tokens(case, tokenizer, channel, old)
                              for channel in ["baseline", "message", "output"]]
            print(f"{case.name:10} {base:9} {msg:8} {out:8} {1-msg/base:10.1%}")


if __name__ == "__main__":
    main()
