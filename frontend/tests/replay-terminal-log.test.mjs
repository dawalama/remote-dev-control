import assert from "node:assert/strict"
import test from "node:test"
import xterm from "@xterm/xterm"
import { replayTerminalLog } from "../src/features/terminal/replay-terminal-log.ts"

const render = text => replayTerminalLog(new xterm.Terminal({
  cols: 40, rows: 4, scrollback: 500, allowProposedApi: true,
}), text)

test("xterm history includes earlier screens without sending a response to a PTY", async () => {
  const text = await render("first\r\nsecond\x1b[2J\x1b[Hthird\x1b[6n")
  assert.equal(text, "first\nsecond\n\nthird")
})

test("xterm handles cursor restores, soft wraps and progress replacements", async () => {
  assert.equal(await render("summary\x1b7\x1b[3;1Hesc to cancel\x1b8 continues"), "summary continues")
  const sentence = "This response is long enough to wrap across more than one line."
  assert.equal(await render("1%\r100%\r\n" + sentence), "100%\n" + sentence)
})

test("alternate screen output survives returning to the shell", async () => {
  const text = await render("shell\x1b[?1049h\x1b[Hreply\x1b[?1049l\r\nnext")
  assert.equal(text.match(/shell/g)?.length, 1)
  assert.match(text, /shell[\s\S]*reply[\s\S]*next/)
})

test("replay preserves scrollback before and after a clear", async () => {
  const lines = Array.from({length: 50}, (_, i) => "line " + i)
  const text = await render(lines.join("\r\n") + "\x1b[2J\x1b[Hmore")
  assert.deepEqual(text.split("\n").filter(Boolean), [...lines, "more"])
})

test("explicit scroll up preserves lines discarded by the terminal", async () => {
  assert.equal(await render("one\r\ntwo\r\nthree\r\nfour\x1b[S\x1b[4;1Hfive"), "one\ntwo\nthree\nfour\nfive")
})
