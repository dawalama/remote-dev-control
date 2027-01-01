import assert from "node:assert/strict"
import test from "node:test"
import xterm from "@xterm/xterm"
import { readSelectionSnapshot, readTerminalLog } from "../src/features/terminal/read-terminal-log.ts"

async function render(input, cols = 60, rows = 10) {
  const terminal = new xterm.Terminal({ cols, rows })
  try {
    await new Promise(done => terminal.write(input, done))
    return readTerminalLog(terminal.buffer.active)
  } finally {
    terminal.dispose()
  }
}

test("preserves spaces across soft wraps and real breaks across scrollback", async () => {
  const text = "I’d recommend publishing the tested documentation improvements."
  for (const width of [14, 25, 42]) {
    assert.equal(await render(text + "\r\n  next line", width, 3), text + "\n  next line")
  }
})

test("applies incremental redraws, saved cursor and absolute column changes", async () => {
  const input = "I’ll commit\x1b[1Conly\x1b[1Cthe\x1b[1Cguide" +
    "\x1b7\x1b[4;1H• Reviewing approval request (24s • esc to interrupt)" +
    "\x1b8 and stylesheet.\r\n\x1b[10GDone"
  assert.equal(await render(input), "I’ll commit only the guide and stylesheet.\n         Done")
})

test("only reads current alternate screen and omits controls", async () => {
  const input = "prior screen\x1b[?1049h\x1b[H\x1b[2J" +
    "──────────────\r\n› lets do it\r\n• All checks passed.\r\n? for shortcuts\r\n›"
  assert.equal(await render(input), "› lets do it\n• All checks passed.")
})

test("preserves code examples and ignores interactive choices", async () => {
  const input = "Approve?\r\n❯ 1. Yes\r\n  2. No\r\nEnter to confirm · Esc to cancel\r\n" +
    "1. Result\r\n~~~\r\n? for shortcuts\r\n~~~"
  assert.equal(await render(input), "Approve?\n1. Result\n~~~\n? for shortcuts\n~~~")
})

test("drops only the padding before a wide wrap", async () => {
  for (const text of ["abcd界123", "abc 界123", "界界界", "abcde 界"]) {
    assert.equal(await render(text, 5), text)
  }
})

test("keeps explanatory prose and masks concealed cells", async () => {
  assert.equal(await render("Enter to confirm your changes."), "Enter to confirm your changes.")
  assert.equal(await render("a\x1b[8mtest\x1b[28mb"), "a    b")
})


test("selection preserves prompts and blanks, joins soft wraps and masks hidden text", async () => {
  const term = new xterm.Terminal({ cols: 10, rows: 3 })
  try {
    await new Promise(done => term.write("start\r\n\r\n› test long command\r\na\x1b[8mtest\x1b[28mb", done))
    const bottom = readSelectionSnapshot(term.buffer.active)
    assert.equal(bottom.before + bottom.current, "start\n\n› test long command\na    b")
    assert.equal(bottom.atBottom, true)
    term.scrollToTop()
    const top = readSelectionSnapshot(term.buffer.active)
    assert.equal(top.atBottom, false)
    assert.equal(top.before, "")
    assert.equal(top.current, bottom.before + bottom.current)
  } finally {
    term.dispose()
  }
})
