---
name: copilot-usage
description: Show DeepSeek API balance, GitHub Copilot remaining quota and Codex token speed in an interactive panel. Use when the user asks about 用量、余额、余量、额度、token 速度、usage、quota、balance, or token speed.
---

# Copilot Usage

Call the `usage_status` tool from the `copilot_usage` MCP server once. The tool opens the interactive usage dashboard panel.

Then summarize the result concisely in the user's language:

- DeepSeek balance and currency.
- GitHub Copilot plan, remaining premium quota, used/entitlement and reset date.
- Recent turn token speed, decode speed and time to first token.

Do not call other tools unless the user asks for something else.
