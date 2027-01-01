import type { Terminal } from "@xterm/xterm"
import { readTerminalLog } from "./read-terminal-log.ts"

// This terminal is never opened, connected to a socket, or given a data handler.
// xterm resolves cursor edits, width, styles and soft wraps before we read cells.
export async function replayTerminalLog(term: Terminal, raw: string): Promise<string> {
  const lines: string[] = []
  let normalStart = 0
  let suspended: string[] = []
  const capture = () => {
    const buffer = term.buffer.active
    const text = readTerminalLog(buffer, buffer.type === "normal" ? normalStart : 0)
    if (buffer.type === "normal") normalStart = buffer.baseY
    if (!text) return
    const frame = text.split("\n")
    if (buffer.type === "normal" && suspended.length) {
      // A full-screen app restores the shell it started from.
      if (suspended.every((line, i) => line === frame[i])) frame.splice(0, suspended.length)
      suspended = []
      if (!frame.length) return
    }
    let overlap = Math.min(lines.length, frame.length, term.rows)
    while (overlap && !frame.slice(0, overlap).every((line, i) => line === lines[lines.length - overlap + i])) {
      overlap--
    }
    if (lines.length && !overlap) lines.push("")
    for (let i = overlap; i < frame.length; i++) lines.push(frame[i])
  }
  try {
    // Archive a screen before xterm discards it. Returning false lets xterm
    // perform the operation normally, including switching back to the shell.
    term.parser.registerCsiHandler({ final: "J" }, ([mode]) => {
      const buffer = term.buffer.active
      if (mode === 2 || mode === 3 || (!mode && !buffer.cursorX && !buffer.cursorY)) capture()
      if (mode === 3) normalStart = 0
      return false
    })
    term.parser.registerCsiHandler({ final: "S" }, () => {
      capture()
      return false
    })
    for (const final of ["h", "l"]) {
      term.parser.registerCsiHandler({ prefix: "?", final }, params => {
        if (!params.some(mode => mode === 1049 || mode === 1047 || mode === 47)) return false
        const buffer = term.buffer.active
        if (final === "h" && buffer.type === "normal") {
          capture()
          suspended = readTerminalLog(buffer, buffer.baseY).split("\n")
        } else if (final === "l" && buffer.type === "alternate") capture()
        return false
      })
    }
    await new Promise<void>(resolve => term.write(raw, resolve))
    capture()
    return lines.join("\n")
  } finally {
    term.dispose()
  }
}
