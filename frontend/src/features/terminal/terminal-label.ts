import type { Terminal } from "@/stores/state-store"

const CLI_AGENT_PATTERNS: Array<{ match: RegExp; label: string; isAgent: boolean }> = [
  { match: /\bclaude\b/i, label: "claude", isAgent: true },
  { match: /\bcodex\b/i, label: "codex", isAgent: true },
  { match: /\bagy\b/i, label: "agy", isAgent: true },
  { match: /\bcursor[- ]?agent\b|\bagent\b/i, label: "cursor", isAgent: true },
  { match: /\bgemini\b/i, label: "gemini", isAgent: true },
  { match: /\baider\b/i, label: "aider", isAgent: true },
  { match: /(?:^|\/)(?:zsh|bash|sh|fish)\b/i, label: "shell", isAgent: false },
]

export function describeTerminalTab(terminal: Terminal): { label: string; isAgent: boolean } {
  const cmd = (terminal.command || "").trim()
  for (const pat of CLI_AGENT_PATTERNS) {
    if (pat.match.test(cmd)) {
      return { label: pat.label, isAgent: pat.isAgent }
    }
  }
  if (!cmd) return { label: "shell", isAgent: false }
  const firstToken = cmd.split(/\s+/)[0].split("/").pop() || "shell"
  return { label: firstToken.slice(0, 14), isAgent: false }
}
