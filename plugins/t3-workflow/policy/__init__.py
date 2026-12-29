"""Versioned Yoyo workflow strategy. Independent of provider selection."""

# The two kinds of evidence, see `build_evidence`. The hook names them for each command that an agent runs. They are here
# because the hook loads this file in any case, so it opens no other file for them.
BUILD, VERIFICATION = "build", "verification"
