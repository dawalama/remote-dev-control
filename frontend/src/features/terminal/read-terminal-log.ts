import type { IBuffer } from "@xterm/xterm"

// Read resolved cells, never raw repaint instructions. A trimmed soft wrap
// would turn "the " + "guide" into "theguide".
function* readLines(buffer: IBuffer, start = 0, endRow = buffer.length) {
  const cell = buffer.getNullCell()
  let line = ""
  for (let row = start; row < endRow; row++) {
    const current = buffer.getLine(row)
    if (!current) continue
    const next = buffer.getLine(row + 1)
    let end = current.length
    // A double-width glyph that did not fit leaves an empty final cell.
    // A real space has code 32, so it survives this check.
    if (next?.isWrapped && next.getCell(0, cell)?.getWidth() === 2 &&
        current.getCell(end - 1, cell)?.getCode() === 0) end--
    for (let col = 0; col < end; col++) {
      if (!current.getCell(col, cell) || !cell.getWidth()) continue
      line += cell.isInvisible() ? " ".repeat(cell.getWidth()) : cell.getChars() || " "
    }
    if (next?.isWrapped) continue

    yield { text: line.trimEnd(), row }
    line = ""
  }
}

// Preserve prompts, indentation and blank lines exactly as displayed. Unlike
// Log, selection must also include UI text the user may want to copy.
export function readSelectionSnapshot(buffer: IBuffer) {
  const lines: string[] = []
  let start = 0
  for (const { text, row } of readLines(buffer)) {
    lines.push(text)
    if (row < buffer.viewportY) start++
  }
  const before = lines.slice(0, start).join("\n")
  return {
    before: start ? before + "\n" : "",
    current: lines.slice(start).join("\n").trimEnd(),
    atBottom: buffer.viewportY === buffer.baseY,
  }
}

export type SelectionReader = () => ReturnType<typeof readSelectionSnapshot>

export function readTerminalLog(buffer: IBuffer, start = 0, end = buffer.length): string {
  const lines: string[] = []
  let fence = ""
  for (const line of readLines(buffer, start, end)) {
    let text = line.text
    let label = text.trim()
    if (fence || /^(?:```|~~~)/.test(label)) {
      lines.push(text)
      if (!fence) fence = label.slice(0, 3)
      else if (label === fence) fence = ""
      continue
    }

    if (/^(?:enter to (?:confirm|select)|↑↓ to (?:navigate|select))(?:\s+[·•∙].*)?$/i.test(label)) {
      let start = lines.length
      let selected = false
      while (start > 0 && /^\s*[❯›>]?\s*\d{1,2}[.)]\s+/.test(lines[start - 1])) {
        start--
        if (/^\s*[❯›>]/.test(lines[start])) selected = true
      }
      if (selected) lines.length = start
      continue
    }
    if (/^│[^│]*│$/.test(label)) {
      text = label.slice(1, -1).replace(/^ /, "").trimEnd()
      label = text.trim()
    }
    if (!label) {
      if (lines.length && lines.at(-1)) lines.push("")
      continue
    }
    if (/^(?:[❯›»>▌▍█]|[╭┌╰└]?[─━]{3,}[╮┐╯┘]?|\? (?:for|to show) shortcuts)$/i.test(label)) continue
    if (/^(?:esc to (?:cancel|interrupt|exit)|ctrl\+\w to (?:expand|toggle|interrupt))(?:\s+[·•∙].*)?$/i.test(label)) continue
    if (/^[✻✽✶✢✳·•*⠁-⣿].*\([^)]*esc to interrupt[^)]*\)$/i.test(label)) continue
    if (/^(?:[⏵▶►]*\s*(?:accept edits|bypass permissions|plan mode)(?: on)?\s*\(shift\+tab to cycle\)|(?:.{1,100}\s+[·•]\s+)?\d{1,3}% context left(?:\s+[·•].*)?)$/i.test(label)) continue
    const content = text.replace(/^\s*[⠁-⣿](?:\s+|$)/, "")
    if (content) lines.push(content)
  }
  return lines.join("\n").trimEnd()
}
