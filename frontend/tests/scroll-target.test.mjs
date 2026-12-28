import assert from "node:assert/strict"
import test from "node:test"
import { scrollTarget } from "../src/features/terminal/scroll-target.ts"

test("mouse tracking cannot steal local scrollback", () => {
  for (const source of ["button", "swipe"]) {
    assert.equal(scrollTarget({ type: "normal", baseY: 50 }, "vt200", source), "history")
  }
})

test("large arrows page full-screen apps even when wheel input is ignored", () => {
  const alternate = { type: "alternate", baseY: 0 }
  for (const tracking of ["none", "x10", "vt200", "drag", "any"]) {
    assert.equal(scrollTarget(alternate, tracking, "button"), "page")
  }
  assert.equal(scrollTarget(alternate, "vt200", "swipe"), "wheel")
  assert.equal(scrollTarget(alternate, "none", "swipe"), "page")
})

test("an empty shell never receives page keys from the scroll buttons", () => {
  assert.equal(scrollTarget({ type: "normal", baseY: 0 }, "none", "button"), "history")
})

test("inline agents can page without a mouse protocol or alternate buffer", () => {
  for (const source of ["button", "swipe"]) {
    assert.equal(scrollTarget({ type: "normal", baseY: 0 }, "none", source, true), "page")
    assert.equal(scrollTarget({ type: "normal", baseY: 5 }, "none", source, true), "history")
  }
})
