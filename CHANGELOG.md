# Changelog

## Unreleased

- `scaffold` no longer reports drift when only a `uses:` pin and its version comment changed, so `scaffold --set finish` runs after a Dependabot bump; a bumped pin is kept. The boot `.gitignore` now ignores everything in `.ossemble/` except `state.json`.
- A new repository's README hero is now a screenshot of its site, written by readmerlin; a repository with no site has no hero yet. The build runbook no longer runs figurehead, and a scaffold from a scope holds no figurehead file or step. figurehead is frozen from 2026-12-19: nothing new uses it.
- New rule DOC-010: a README hero, when present, is the readmerlin site screenshot or an existing figurehead hero with its `.hero.json` spec beside it. A repository with no hero passes. DOC-007 now recommends a hero only for a repository with a site.
- DOC-010 now reads a logo SVG at the top of a README as no hero, resolves a hero path that starts with `/` from the repository root, and decodes `%20`-style escapes in the path. It fails only a hero image that is not a file in the repository.
