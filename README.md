# gitcockpit

A terminal cockpit for your git repository, built with [Textual](https://textual.textualize.io/).
Browse commits, stage and commit changes, manage branches, explore files and track local issues.

## Install

```
pipx install gitcockpit      # once published
# or from a checkout:
pip install -e .
```

## Usage

```
gitcockpit [repo] [--no-issues] [--limit N]
python -m gitcockpit
```

Keys: `q` quit, `/` search, `r` refresh, `b` new branch, `d` delete branch, `p`/`P` pull/push,
`space` stage/unstage, `C` commit, `i` toggle issues, `n` new issue, `c` close/reopen issue.
