// Sending mouse input can snap xterm to the bottom of the local buffer.
// Prefer local history when available, including when the app tracks the mouse.
export function scrollTarget(
  buffer: { type: "normal" | "alternate"; baseY: number },
  mouseTrackingMode: string,
  source: "button" | "swipe",
  appHandlesPaging = false,
) {
  if (buffer.type === "normal" && buffer.baseY > 0) return "history"
  if (mouseTrackingMode !== "none" && mouseTrackingMode !== "x10") {
    return source === "button" ? "page" : "wheel"
  }
  return buffer.type === "alternate" || appHandlesPaging ? "page" : "history"
}
