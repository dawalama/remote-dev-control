// Some terminal apps treat Enter in a paste burst as a literal newline.
// Keep the two writes on the original connection, including across reconnects.
export async function submitDictation(
  socket: WebSocket | null,
  draft: string,
  bracketedPaste: boolean,
): Promise<"sent" | "offline" | "interrupted"> {
  if (!socket || socket.readyState !== WebSocket.OPEN) return "offline"
  const text = draft.replaceAll("\x1b", "").replace(/[\r\n]+$/, "").replace(/\r\n?/g, "\n")
  if (!text.trim()) return "offline"
  const paste = bracketedPaste
    ? `\x1b[200~${text.replace(/\n/g, "\r")}\x1b[201~`
    : text.replace(/\n/g, " ")
  // Binary frames are always terminal input, even if the transcript is JSON.
  socket.send(new TextEncoder().encode(paste))
  await new Promise(resolve => setTimeout(resolve, 150))
  if (socket.readyState !== WebSocket.OPEN) return "interrupted"
  socket.send("\r")
  return "sent"
}
