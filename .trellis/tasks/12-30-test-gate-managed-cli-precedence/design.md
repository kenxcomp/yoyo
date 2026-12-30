# Design

- `classify_segment` and `decide_segment` ask `_classify_managed` before every pattern. It needs the wrapper at the exact
  script position, also behind wrappers such as `env FOO=1`, and a segment in the plain spelling of one simple command.
- The plain spelling is a short list of what `expand_commands` certainly reads as the shells do: words, quotes,
  parameters, redirections, a heredoc, a final comment, and `$(...)` or backticks with a simple content. Every command
  beside such a call is a segment of its own.
- No pattern reads the words of a plain call. The patterns still read each word with a `$(...)` or backticks, in the forms
  that they read of any other command, because `expand_commands` drops some commands in it, such as `S=...; $S`.
- Every other spelling is decided as before this change. That is the safe side for a process substitution, `$'...'`, a
  nested `$(...)` or a `case` in an argument. A managed run with one of these is still refused, and the plain spelling of
  it passes.
- The first versions exempted the words of every managed call and searched the rest for commands. That needed a second
  reader of the shell grammar. Each text that it misread became exempt, and the reviews kept finding such texts.
- `run` evaluates the wrapped command itself, so all of its checks stay in one place.
