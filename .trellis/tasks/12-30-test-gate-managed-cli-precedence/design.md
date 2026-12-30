# Design

- `classify_segment` and `decide_segment` ask `_is_plain_managed_call` before every pattern. It needs the wrapper at the
  exact script position, also behind wrappers such as `env FOO=1`, and a segment in the plain spelling of one simple command.
- The plain spelling is a short list of what `expand_commands` certainly reads as the shells do: words, quotes,
  parameters, redirections, a heredoc, a final comment, and `$(...)` or backticks with a simple content. Every command
  beside such a call, or in its `$(...)`, is a segment of its own, so nothing is hidden when the segment is exempt.
- Every other spelling is decided as before this change, so the patterns read all of its text. That is the safe side for a
  process substitution, `$'...'`, a nested `$(...)`, a `case` in an argument or a comment with a quote. A managed run with
  one of these is still refused, and the plain spelling of it passes.
- The first versions exempted the words of every managed call and searched the rest for commands. That needed a second
  reader of the shell grammar. Each text that it misread became exempt, and the reviews kept finding such texts.
- `run` evaluates the wrapped command itself, so all of its checks stay in one place.
