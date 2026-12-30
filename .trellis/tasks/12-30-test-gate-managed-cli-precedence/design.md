# Design

- `classify_segment` and `decide_segment` ask `_is_plain_managed_call` before every pattern. It needs the wrapper at the
  exact script position, also behind wrappers such as `env FOO=1`, and a segment in a plain spelling.
- A segment in the plain spelling is one simple command that starts nothing else: words, quotes, parameters, arithmetic,
  redirections, a heredoc with a quoted delimiter and a final comment. So its words are data of the wrapper, and no
  pattern reads them. Every command beside such a call is a segment of its own and is decided as before.
- Every other spelling of a call is decided as before this change. This holds above all for `$(...)`, backticks and process
  substitutions in the call or before it, because `expand_commands` does not return every command in them, such as
  `S=...; $S`. A managed run with one of these is still refused if a pattern matches it. The value can be put into a
  variable by a command of its own: `REV=$(git rev-parse HEAD); ... run -- <runner> "$REV"`.
- Two other designs failed in review. One searched the call for commands with a second reader of the shell grammar, and
  each text that it misread became exempt. The other let the patterns read only the nested parts, but such a part can
  also run what the other words of the call hand to it, such as `<<< '<runner>' > "$(bash)"`.
- `run` evaluates the wrapped command itself, so all of its checks stay in one place.
