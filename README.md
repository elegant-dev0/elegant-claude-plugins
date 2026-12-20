# Elegant Labs Claude Code plugins

A plugin marketplace for Elegant Labs. It holds one plugin, **elegant**, which brings **Code Preflight** (Preflight for short): a pre-push and pre-merge code review that checks every finding against the code before reporting it.

## Install

In Claude Code:

```
/plugin marketplace add elegant-dev0/elegant-claude-plugins
/plugin install elegant@elegant-labs
```

Or from a terminal: `claude plugin marketplace add elegant-dev0/elegant-claude-plugins`, then `claude plugin install elegant@elegant-labs`. Restart Claude Code afterwards.

To update later, run `claude plugin marketplace update elegant-labs` and then `claude plugin update elegant@elegant-labs`.

## What you need on your machine

- Claude Code, `git`, `python3` (standard library only), and `gh` logged in to GitHub.
- `bun`, for the probe checks in JavaScript and TypeScript repos.
- Optional, for stronger scans: `brew install gitleaks actionlint zizmor shellcheck`.
- For a project with a profile: the profile in `~/.claude/preflight/profiles/<name>/`, and the project's repos cloned side by side in one folder, so the review can compare across them. A team keeps its profiles in a private repo of its own and clones it there.

A full review takes about 15 to 20 minutes and uses about 2 to 3 million tokens. See [plugins/elegant/README.md](plugins/elegant/README.md) for how to use it.

## License

MIT. See [LICENSE](LICENSE). Bundled third-party material keeps its own MIT notice in `plugins/elegant/skills/preflight/THIRD_PARTY.md`.
