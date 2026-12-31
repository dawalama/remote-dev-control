"""Reconstruct plain log lines from a PTY history page, without executing escapes."""

import re
import unicodedata
from collections.abc import Iterator

# Consume control strings (including hyperlinks and window titles) before CSI.
# An incomplete sequence at the end of a streaming buffer is not printable text.
_TOKEN = re.compile(
    r"\x1b(?:[\]PX^_].*?(?:\x07|\x1b\\|\Z)|\[[0-?]*[ -/]*(?:[@-~]|\Z)|[ -/]*[@-~])"
    r"|[\x00-\x1f\x7f]|[^\x00-\x1f\x7f]+", re.DOTALL
)
# Match whole UI rows, never keywords embedded in an answer or a command.
_SPINNER = re.compile(r"^\s*[\u2800-\u28ff](?:\s+|$)")
_BORDER = re.compile(r"[╭┌╰└]?[─━]{3,}[╮┐╯┘]?")
_CONTROLS = re.compile(
    r"[❯›»>▌▍█]|"
    r"\? (?:for|to show) shortcuts|"
    r"(?:esc to (?:cancel|interrupt|exit)|enter to (?:confirm|select)|"
    r"↑↓ to (?:navigate|select)|ctrl\+[a-z] to (?:expand|toggle|interrupt))(?:\s+[·•∙].*)?|"
    r"[⏵▶►]*\s*(?:accept edits|bypass permissions|plan mode)(?: on)?\s*\(shift\+tab to cycle\)|"
    r"(?:[^│]{1,100}\s+[·•]\s+)?\d{1,3}% context left(?:\s+[·•].*)?|"
    r"[✻✽✶✢✳·•*]?\s*[\w -]+(?:…|\.{3})?\s*\([^)]*\besc to interrupt\b[^)]*\)",
    re.IGNORECASE,
)
_CHOICE = re.compile(r"([❯›>]\s*)?\d{1,2}[.)]\s+.+")
_MENU_HINT = re.compile(r"(?:enter to (?:confirm|select)|↑↓ to (?:navigate|select))\b", re.I)


def _reading_lines(rows: list[list[str]]) -> Iterator[tuple[str, bool]]:
    """Remove terminal controls while preserving commands, answers and literal examples."""
    fence = None
    choices: list[str] = []
    selected = False
    for row in rows:
        line = "".join(row).rstrip()
        label = line.strip()
        if fence:
            yield line, True
            if label == fence:
                fence = None
            continue

        # A numbered list is a menu only with a selection and a keyboard hint.
        choice = _CHOICE.fullmatch(label)
        if choice:
            choices.append(line)
            selected |= bool(choice[1])
            continue
        if choices:
            if not (selected and _MENU_HINT.match(label)):
                for item in choices:
                    yield item, False
            choices.clear()
            selected = False

        if label.startswith(("```", "~~~")):
            fence = label[:3]
            yield line, True
            continue
        if _BORDER.fullmatch(label):
            continue
        if label.startswith("│") and label.endswith("│") and label.count("│") == 2:
            label = label[1:-1].strip()
            line = label
        if len(label) <= 256 and _CONTROLS.fullmatch(label):
            continue
        yield line, False
    for item in choices:
        yield item, False


def _distance(value: str) -> int:
    # Never allocate from an unbounded terminal-supplied cursor position.
    return max(1, min(int(value[:5]), 1024)) if value.isdecimal() else 1


def _concealed(args: list[str], hidden: bool) -> bool:
    """Track SGR conceal without mistaking color components for attributes."""
    codes = iter(args)
    for code in codes:
        if ":" in code:
            continue  # Colon-delimited color and underline subparameters.
        code = code.lstrip("0")
        if code in ("38", "48", "58"):
            mode = next(codes, None)
            for _ in range(3 if mode == "2" else 1 if mode == "5" else 0):
                next(codes, None)
        elif code == "8":
            hidden = True
        elif code in ("", "28"):
            hidden = False
    return hidden


def _render_rows(text: str, height: int) -> Iterator[list[list[str]]]:
    rows: list[list[str]] = [[]]
    y = x = top = 0
    hidden = False
    padding = len(text) * 2 + 1024
    height = max(1, min(height, 512))
    for match in _TOKEN.finditer(text.replace("\r\n", "\n")):
        token = match[0]
        if token == "\n":
            y += 1
            top = max(top, y - height + 1)
            x = 0
        elif token == "\r":
            x = 0
        elif token == "\b":
            x = max(0, x - 1)
        elif token == "\t":
            x += 8 - x % 8
        elif token.startswith("\x1b["):
            op = token[-1]
            args = token[2:-1].split(";")
            if op == "m":
                hidden = _concealed(args, hidden)
                continue
            n = _distance(args[0])
            if op in "CG":
                x = x + n if op == "C" else n - 1
            elif op == "D":
                x = max(0, x - n)
            elif op in "AB":
                y = max(top, y - n) if op == "A" else min(top + height - 1, y + n)
            elif op in "Hf":
                y = top + min(n, height) - 1
                x = _distance(args[1]) - 1 if len(args) > 1 else 0
            elif op == "J" and (args[0] == "2" or (args[0] in ("", "0") and y == top and x == 0)):
                # A clear starts a new frame, not a new transcript.
                yield rows
                rows = []
                y -= top
                top = 0
            elif op in "KJ" and y < len(rows):
                if args[0] == "2" and op == "K":
                    rows[y].clear()
                elif args[0] in ("", "0"):
                    del rows[y][x:]
                    if op == "J":
                        del rows[y + 1:]
                elif args[0] == "1" and op == "K":
                    count = min(x + 1, len(rows[y]))
                    rows[y][:count] = [" "] * count
        elif token[0] >= " " and token != "\x7f":
            if y >= len(rows):
                rows.extend([] for _ in range(y - len(rows) + 1))
            row = rows[y]
            if x > len(row):
                gap = min(x - len(row), padding)
                row.extend([" "] * gap)
                padding -= gap
                x = len(row)
            if token.isascii() and x == len(row):
                row.extend(" " * len(token) if hidden else token)
                x += len(token)
                continue
            for char in token:
                if x and unicodedata.combining(char):
                    if not hidden:
                        row[x - 1] += char
                    continue
                width = 2 if unicodedata.east_asian_width(char) in "WF" else 1
                if x < len(row) and row[x] == "":
                    row[x - 1] = " "
                if x + width < len(row) and row[x + width] == "":
                    row[x + width] = " "
                if hidden:
                    row[x:x + width] = [" "] * width
                else:
                    row[x:x + width] = [char] if width == 1 else [char, ""]
                x += width
    yield rows


def _clean_frame(rows: list[list[str]]) -> list[str]:
    out: list[str] = []
    previous_spinner = False
    for line, literal in _reading_lines(rows):
        if literal:
            out.append(line)
            previous_spinner = False
            continue
        if not line:
            if out and out[-1]:
                out.append("")
            previous_spinner = False
            continue
        spinner = _SPINNER.match(line)
        if spinner:
            line = line[spinner.end():]
            if not line:
                continue
            if previous_spinner and line.startswith(out[-1].rstrip(".")):
                out[-1] = line
                continue
        previous_spinner = bool(spinner)
        if not out or line != out[-1]:
            out.append(line)
    while out and not out[-1]:
        out.pop()
    return out


def clean_terminal_log(text: str, height: int = 24) -> str:
    transcript: list[str] = []
    for rows in _render_rows(text, height):
        frame = _clean_frame(rows)
        if not frame:
            continue
        # Apps often repaint the previous screen before appending a reply.
        overlap = min(len(transcript), len(frame), height)
        while overlap > 0 and transcript[-overlap:] != frame[:overlap]:
            overlap -= 1
        if transcript and not overlap:
            transcript.append("")
        transcript.extend(frame[overlap:])
    return "\n".join(transcript)
