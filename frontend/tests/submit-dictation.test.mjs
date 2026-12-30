import assert from "node:assert/strict"
import test from "node:test"
import { submitDictation } from "../src/features/terminal/submit-dictation.ts"

function connection() {
  const writes = []
  return {
    readyState: WebSocket.OPEN,
    writes,
    send(data) {
      writes.push(typeof data === "string" ? data : new TextDecoder().decode(data))
    },
  }
}

test("bracketed dictation sends one separate Enter after the paste", async () => {
  const socket = connection()
  const submission = submitDictation(socket, "Check café\nthen report.\n", true)
  const paste = "\x1b[200~Check café\rthen report.\x1b[201~"
  assert.deepEqual(socket.writes, [paste])
  assert.equal(await submission, "sent")
  assert.deepEqual(socket.writes, [paste, "\r"])
})

test("plain dictation cannot submit each transcribed line separately", async () => {
  const socket = connection()
  await submitDictation(socket, "Check\r\nthe build.\r", false)
  assert.deepEqual(socket.writes, ["Check the build.", "\r"])
})

test("disconnect between paste and submit cancels Enter", async () => {
  const socket = connection()
  const submission = submitDictation(socket, "test", false)
  socket.readyState = WebSocket.CLOSED
  assert.equal(await submission, "interrupted")
  assert.equal(await submitDictation(socket, "again", false), "offline")
  assert.deepEqual(socket.writes, ["test"])
})
