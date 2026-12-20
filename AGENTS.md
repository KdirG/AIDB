# Project Rules

## No Emojis
- Do not use emojis anywhere in this project — including UI text, toast notifications, chat messages, backend API messages, logs, comments, or documentation.
- Use clean plain text and UI icons (such as `lucide-react` icons in the frontend) instead of Unicode emojis.

## GitHub Operations via MCP
- When the user asks to push to GitHub (e.g., "githuba pushla", "push to github") or perform GitHub repository actions (pushing files, creating PRs, managing issues/branches), prefer the `github` MCP server tools (such as `push_files`, `create_or_update_file`, `create_pull_request`) directly instead of relying on `git push` over CLI.
