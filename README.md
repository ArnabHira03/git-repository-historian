<p><picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/ArnabHira03/ArnabHira03/river/historian-banner-dark.svg"><img src="https://raw.githubusercontent.com/ArnabHira03/ArnabHira03/river/historian-banner-light.svg" width="100%" alt="Historian"></picture></p>

Ask a Git repository why something is the way it is, and get an answer that cites its commits.

Historian reads the commit history of a repository on your computer, finds the commits that bear on your question, and checks every commit it cites against Git. A small model running locally through [Ollama](https://ollama.com) writes the explanation. It only accepts an Ollama address on your own computer.

## Requirements

- Python 3.11 or newer and [uv](https://docs.astral.sh/uv/)
- Git
- Ollama with the `qwen3.5:4b` model, unless you use `--no-model`

## Try it

```
git clone https://github.com/ArnabHira03/git-repository-historian
cd git-repository-historian
ollama pull qwen3.5:4b
uv run git-repository-historian ask "Why was widget polling replaced?" -C ~/code/Steady
```

`-C` is the top folder of the repository you are asking about. Add `--no-model` to see the key commits without an explanation:

```
C3   cc6bd7539f  2026-12-06  Phase 3: multiple lists in the CLI and widget, with per-list tick credit
C4   02bed02bbe  2026-12-07  Phase 4 revised: replace widget polling with a deflisten watcher
C5   6c7fb76850  2026-12-07  Merge pull request #2 from ArnabHira03/fix/deflisten
```

## Commands

| Command | What it does |
|---|---|
| `ask` | Answers a question about the history, citing commits |
| `evidence` | Lists the commits that bear on a question, and how each was found |
| `analyse ownership` | Shows who has worked on a file or folder |
| `analyse cochange` | Finds files that change together |
| `analyse events` | Finds significant events, such as large changes and reverts |
| `index` | Builds or updates the search index. `--status` shows it and `--delete` removes it |
| `inspect` | Shows the state of a repository and its history |

A shallow or partial clone gives incomplete answers, and Historian says so. Run `git fetch --unshallow` first if you can.
