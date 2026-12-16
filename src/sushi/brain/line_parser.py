"""Minimal one-command-per-line Action DSL and streaming `LineParser`."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from sushi.body.modes import DesktopAction

_SCROLL_DIRECTIONS = frozenset({"up", "down", "left", "right"})
_ESCAPE_MAP = {
    '"': '"',
    "\\": "\\",
    "n": "\n",
    "t": "\t",
    "r": "\r",
}


class CommandKind(StrEnum):
    """Canonical 15-command Action DSL emitted by the Planner Brain."""

    CLICK_ID = "click_id"
    DOUBLE_CLICK_ID = "double_click_id"
    RIGHT_CLICK_ID = "right_click_id"
    CLICK = "click"
    DOUBLE_CLICK = "double_click"
    TYPE_ID = "type_id"
    TYPE = "type"
    KEY = "key"
    SCROLL = "scroll"
    ZOOM = "zoom"
    WAIT_UI = "wait_ui"
    GUIDE_ID = "guide_id"
    GUIDE = "guide"
    ASK = "ask"
    DONE = "done"


class LineParseError(ValueError):
    """Raised on malformed syntax, bad argument types, or out-of-bounds DSL coordinates."""

    def __init__(self, reason: str, *, line: str = "", line_number: int = 0) -> None:
        self.reason = reason
        self.line = line
        self.line_number = line_number
        prefix = f"Line {line_number}: " if line_number > 0 else ""
        super().__init__(f"{prefix}{reason}")


@dataclass(frozen=True, slots=True)
class ParsedCommand:
    """Validated Action DSL command emitted as soon as its terminating newline arrives."""

    kind: CommandKind
    raw_line: str
    line_number: int
    target_id: int | None = None
    x: int | None = None
    y: int | None = None
    width: int | None = None
    height: int | None = None
    text: str = ""
    keys: str = ""
    direction: str = ""
    amount: int = 0
    timeout_ms: int = 0

    def to_desktop_action(self, *, session_id: str = "default") -> DesktopAction | None:
        """Convert UI/guide DSL commands to `DesktopAction`; returns `None` for meta-commands."""
        if self.kind == CommandKind.CLICK_ID:
            return DesktopAction(
                action_type="click",
                target_id=self.target_id,
                button="left",
                session_id=session_id,
            )
        if self.kind == CommandKind.DOUBLE_CLICK_ID:
            return DesktopAction(
                action_type="double_click",
                target_id=self.target_id,
                button="left",
                session_id=session_id,
            )
        if self.kind == CommandKind.RIGHT_CLICK_ID:
            return DesktopAction(
                action_type="click",
                target_id=self.target_id,
                button="right",
                session_id=session_id,
            )
        if self.kind == CommandKind.CLICK:
            assert self.x is not None and self.y is not None
            return DesktopAction(
                action_type="click",
                vision_coords=(self.x, self.y),
                button="left",
                session_id=session_id,
            )
        if self.kind == CommandKind.DOUBLE_CLICK:
            assert self.x is not None and self.y is not None
            return DesktopAction(
                action_type="double_click",
                vision_coords=(self.x, self.y),
                button="left",
                session_id=session_id,
            )
        if self.kind == CommandKind.TYPE_ID:
            return DesktopAction(
                action_type="type",
                target_id=self.target_id,
                value=self.text,
                session_id=session_id,
            )
        if self.kind == CommandKind.TYPE:
            return DesktopAction(
                action_type="type",
                value=self.text,
                session_id=session_id,
            )
        if self.kind == CommandKind.KEY:
            return DesktopAction(
                action_type="hotkey",
                keys=self.keys,
                session_id=session_id,
            )
        if self.kind == CommandKind.SCROLL:
            return DesktopAction(
                action_type="scroll",
                direction=self.direction,
                amount=self.amount,
                session_id=session_id,
            )
        if self.kind == CommandKind.GUIDE_ID:
            return DesktopAction(
                action_type="click",
                target_id=self.target_id,
                label=self.text,
                session_id=session_id,
            )
        if self.kind == CommandKind.GUIDE:
            assert self.x is not None and self.y is not None
            return DesktopAction(
                action_type="click",
                vision_coords=(self.x, self.y),
                label=self.text,
                session_id=session_id,
            )
        return None


@dataclass(frozen=True, slots=True)
class _Token:
    value: str
    quoted: bool


def _tokenize_line(line: str, *, line_number: int) -> list[_Token]:
    tokens: list[_Token] = []
    idx = 0
    n = len(line)
    while idx < n:
        ch = line[idx]
        if ch.isspace():
            idx += 1
            continue
        if ch == "#" or (ch == "/" and idx + 1 < n and line[idx + 1] == "/"):
            break
        if ch == '"':
            idx += 1
            buf: list[str] = []
            closed = False
            while idx < n:
                cur = line[idx]
                if cur == "\\":
                    idx += 1
                    if idx >= n:
                        raise LineParseError(
                            "Unterminated escape sequence in string literal.",
                            line=line,
                            line_number=line_number,
                        )
                    esc = line[idx]
                    buf.append(_ESCAPE_MAP.get(esc, esc))
                    idx += 1
                    continue
                if cur == '"':
                    closed = True
                    idx += 1
                    break
                buf.append(cur)
                idx += 1
            if not closed:
                raise LineParseError(
                    "Unterminated string literal.",
                    line=line,
                    line_number=line_number,
                )
            if idx < n and not line[idx].isspace() and line[idx] != "#":
                raise LineParseError(
                    "Unexpected trailing characters after closing quote.",
                    line=line,
                    line_number=line_number,
                )
            tokens.append(_Token(value="".join(buf), quoted=True))
            continue

        start = idx
        while idx < n and not line[idx].isspace():
            if line[idx] == '"':
                raise LineParseError(
                    "Unexpected quote inside unquoted token.",
                    line=line,
                    line_number=line_number,
                )
            if line[idx] == "#":
                break
            idx += 1
        tokens.append(_Token(value=line[start:idx], quoted=False))
    return tokens


class LineParser:
    """Incremental line-buffered DSL parser validating syntax and frame bounds."""

    def __init__(self, *, frame_width: int = 1920, frame_height: int = 1080) -> None:
        self.update_frame_bounds(frame_width, frame_height)
        self._buffer = ""
        self._line_number = 0

    @property
    def frame_width(self) -> int:
        return self._frame_width

    @property
    def frame_height(self) -> int:
        return self._frame_height

    def update_frame_bounds(self, width: int, height: int) -> None:
        """Update desktop pixel bounds used for `click`/`double_click`/`guide`/`zoom` checks."""
        if width <= 0 or height <= 0:
            raise ValueError("frame_width and frame_height must be positive integers.")
        self._frame_width = int(width)
        self._frame_height = int(height)

    def reset(self) -> None:
        """Discard any incomplete buffered line after stream cancellation."""
        self._buffer = ""

    def feed(self, chunk: str) -> list[ParsedCommand]:
        """Consume streamed text chunk and immediately parse all newline-terminated lines."""
        if not chunk:
            return []
        self._buffer += chunk
        parsed: list[ParsedCommand] = []
        while "\n" in self._buffer:
            raw_line, rest = self._buffer.split("\n", 1)
            self._buffer = rest
            if raw_line.endswith("\r"):
                raw_line = raw_line[:-1]
            self._line_number += 1
            cmd = self._parse_single_line(raw_line, self._line_number)
            if cmd is not None:
                parsed.append(cmd)
        return parsed

    def flush(self) -> list[ParsedCommand]:
        """Parse any trailing unterminated line at stream end and clear the buffer."""
        if not self._buffer:
            return []
        trailing = self._buffer.rstrip("\r")
        self._buffer = ""
        self._line_number += 1
        cmd = self._parse_single_line(trailing, self._line_number)
        return [cmd] if cmd is not None else []

    def _parse_int(
        self,
        tok: _Token,
        *,
        name: str,
        line: str,
        line_number: int,
        min_val: int | None = None,
        max_val: int | None = None,
    ) -> int:
        if tok.quoted:
            raise LineParseError(
                f"Argument '{name}' must be an unquoted integer.",
                line=line,
                line_number=line_number,
            )
        try:
            val = int(tok.value)
        except ValueError as exc:
            raise LineParseError(
                f"Argument '{name}' must be an integer, got '{tok.value}'.",
                line=line,
                line_number=line_number,
            ) from exc
        if min_val is not None and val < min_val:
            if min_val == 1:
                raise LineParseError(
                    f"Argument '{name}' must be a positive integer (>= 1), got {val}.",
                    line=line,
                    line_number=line_number,
                )
            raise LineParseError(
                f"Argument '{name}'={val} is out of bounds (min {min_val}).",
                line=line,
                line_number=line_number,
            )
        if max_val is not None and val > max_val:
            raise LineParseError(
                f"Argument '{name}'={val} is out of bounds (max {max_val}).",
                line=line,
                line_number=line_number,
            )
        return val

    def _require_quoted(self, tok: _Token, *, name: str, line: str, line_number: int) -> str:
        if not tok.quoted:
            raise LineParseError(
                f"Argument '{name}' must be a double-quoted string.",
                line=line,
                line_number=line_number,
            )
        if not tok.value:
            raise LineParseError(
                f"Argument '{name}' cannot be an empty string.",
                line=line,
                line_number=line_number,
            )
        return tok.value

    def _check_arity(
        self,
        tokens: list[_Token],
        expected: int,
        *,
        cmd_name: str,
        line: str,
        line_number: int,
    ) -> None:
        if len(tokens) - 1 != expected:
            raise LineParseError(
                f"Command '{cmd_name}' expects {expected} argument(s), got {len(tokens) - 1}.",
                line=line,
                line_number=line_number,
            )

    def _parse_single_line(self, raw_line: str, line_number: int) -> ParsedCommand | None:
        tokens = _tokenize_line(raw_line, line_number=line_number)
        if not tokens:
            return None
        head = tokens[0]
        if head.quoted:
            raise LineParseError(
                "Command verb cannot be quoted.",
                line=raw_line,
                line_number=line_number,
            )
        verb = head.value.lower()
        try:
            kind = CommandKind(verb)
        except ValueError as exc:
            raise LineParseError(
                f"Unknown DSL command '{head.value}'.",
                line=raw_line,
                line_number=line_number,
            ) from exc

        if kind in {
            CommandKind.CLICK_ID,
            CommandKind.DOUBLE_CLICK_ID,
            CommandKind.RIGHT_CLICK_ID,
        }:
            self._check_arity(tokens, 1, cmd_name=verb, line=raw_line, line_number=line_number)
            tid = self._parse_int(
                tokens[1], name="id", line=raw_line, line_number=line_number, min_val=1
            )
            return ParsedCommand(
                kind=kind, raw_line=raw_line, line_number=line_number, target_id=tid
            )

        if kind in {CommandKind.CLICK, CommandKind.DOUBLE_CLICK}:
            self._check_arity(tokens, 2, cmd_name=verb, line=raw_line, line_number=line_number)
            x = self._parse_int(
                tokens[1],
                name="x",
                line=raw_line,
                line_number=line_number,
                min_val=0,
                max_val=self._frame_width - 1,
            )
            y = self._parse_int(
                tokens[2],
                name="y",
                line=raw_line,
                line_number=line_number,
                min_val=0,
                max_val=self._frame_height - 1,
            )
            return ParsedCommand(
                kind=kind, raw_line=raw_line, line_number=line_number, x=x, y=y
            )

        if kind == CommandKind.TYPE_ID:
            self._check_arity(tokens, 2, cmd_name=verb, line=raw_line, line_number=line_number)
            tid = self._parse_int(
                tokens[1], name="id", line=raw_line, line_number=line_number, min_val=1
            )
            text = self._require_quoted(
                tokens[2], name="text", line=raw_line, line_number=line_number
            )
            return ParsedCommand(
                kind=kind, raw_line=raw_line, line_number=line_number, target_id=tid, text=text
            )

        if kind == CommandKind.TYPE:
            self._check_arity(tokens, 1, cmd_name=verb, line=raw_line, line_number=line_number)
            text = self._require_quoted(
                tokens[1], name="text", line=raw_line, line_number=line_number
            )
            return ParsedCommand(kind=kind, raw_line=raw_line, line_number=line_number, text=text)

        if kind == CommandKind.KEY:
            self._check_arity(tokens, 1, cmd_name=verb, line=raw_line, line_number=line_number)
            if tokens[1].quoted:
                raise LineParseError(
                    "Command 'key' expects an unquoted combo like 'ctrl+k'.",
                    line=raw_line,
                    line_number=line_number,
                )
            combo = tokens[1].value.strip().lower()
            parts = combo.split("+")
            if not combo or any(not p for p in parts):
                raise LineParseError(
                    f"Invalid key combo '{tokens[1].value}'.",
                    line=raw_line,
                    line_number=line_number,
                )
            return ParsedCommand(
                kind=kind, raw_line=raw_line, line_number=line_number, keys=combo
            )

        if kind == CommandKind.SCROLL:
            self._check_arity(tokens, 2, cmd_name=verb, line=raw_line, line_number=line_number)
            direction = tokens[1].value.strip().lower()
            if tokens[1].quoted or direction not in _SCROLL_DIRECTIONS:
                raise LineParseError(
                    f"Invalid scroll direction '{tokens[1].value}'; "
                    "expected up, down, left, or right.",
                    line=raw_line,
                    line_number=line_number,
                )
            amount = self._parse_int(
                tokens[2],
                name="amount",
                line=raw_line,
                line_number=line_number,
                min_val=1,
                max_val=100,
            )
            return ParsedCommand(
                kind=kind,
                raw_line=raw_line,
                line_number=line_number,
                direction=direction,
                amount=amount,
            )

        if kind == CommandKind.ZOOM:
            self._check_arity(tokens, 4, cmd_name=verb, line=raw_line, line_number=line_number)
            x = self._parse_int(
                tokens[1],
                name="x",
                line=raw_line,
                line_number=line_number,
                min_val=0,
                max_val=self._frame_width - 1,
            )
            y = self._parse_int(
                tokens[2],
                name="y",
                line=raw_line,
                line_number=line_number,
                min_val=0,
                max_val=self._frame_height - 1,
            )
            w = self._parse_int(
                tokens[3],
                name="w",
                line=raw_line,
                line_number=line_number,
                min_val=1,
                max_val=self._frame_width,
            )
            h = self._parse_int(
                tokens[4],
                name="h",
                line=raw_line,
                line_number=line_number,
                min_val=1,
                max_val=self._frame_height,
            )
            if x + w > self._frame_width or y + h > self._frame_height:
                raise LineParseError(
                    f"Zoom rect ({x}, {y}, {w}, {h}) is out of bounds for "
                    f"{self._frame_width}x{self._frame_height}.",
                    line=raw_line,
                    line_number=line_number,
                )
            return ParsedCommand(
                kind=kind,
                raw_line=raw_line,
                line_number=line_number,
                x=x,
                y=y,
                width=w,
                height=h,
            )

        if kind == CommandKind.WAIT_UI:
            self._check_arity(tokens, 2, cmd_name=verb, line=raw_line, line_number=line_number)
            target_text = self._require_quoted(
                tokens[1], name="text_or_control", line=raw_line, line_number=line_number
            )
            timeout_ms = self._parse_int(
                tokens[2],
                name="timeout_ms",
                line=raw_line,
                line_number=line_number,
                min_val=1,
                max_val=60_000,
            )
            return ParsedCommand(
                kind=kind,
                raw_line=raw_line,
                line_number=line_number,
                text=target_text,
                timeout_ms=timeout_ms,
            )

        if kind == CommandKind.GUIDE_ID:
            self._check_arity(tokens, 2, cmd_name=verb, line=raw_line, line_number=line_number)
            tid = self._parse_int(
                tokens[1], name="id", line=raw_line, line_number=line_number, min_val=1
            )
            instr = self._require_quoted(
                tokens[2], name="instruction", line=raw_line, line_number=line_number
            )
            return ParsedCommand(
                kind=kind, raw_line=raw_line, line_number=line_number, target_id=tid, text=instr
            )

        if kind == CommandKind.GUIDE:
            self._check_arity(tokens, 3, cmd_name=verb, line=raw_line, line_number=line_number)
            x = self._parse_int(
                tokens[1],
                name="x",
                line=raw_line,
                line_number=line_number,
                min_val=0,
                max_val=self._frame_width - 1,
            )
            y = self._parse_int(
                tokens[2],
                name="y",
                line=raw_line,
                line_number=line_number,
                min_val=0,
                max_val=self._frame_height - 1,
            )
            instr = self._require_quoted(
                tokens[3], name="instruction", line=raw_line, line_number=line_number
            )
            return ParsedCommand(
                kind=kind, raw_line=raw_line, line_number=line_number, x=x, y=y, text=instr
            )

        # ASK or DONE
        self._check_arity(tokens, 1, cmd_name=verb, line=raw_line, line_number=line_number)
        msg = self._require_quoted(
            tokens[1], name="message", line=raw_line, line_number=line_number
        )
        return ParsedCommand(kind=kind, raw_line=raw_line, line_number=line_number, text=msg)


def format_dsl_guide() -> str:
    """Return compact prompt instruction defining the 15-command one-per-line Action DSL."""
    return (
        "Emit ONLY one DSL command per line (no prose or markdown):\n"
        "click_id <id>\n"
        "double_click_id <id>\n"
        "right_click_id <id>\n"
        "click <x> <y>\n"
        "double_click <x> <y>\n"
        'type_id <id> "<text>"\n'
        'type "<text>"\n'
        "key <combo>\n"
        "scroll <up|down|left|right> <amount>\n"
        "zoom <x> <y> <w> <h>\n"
        'wait_ui "<text_or_control>" <timeout_ms>\n'
        'guide_id <id> "<instruction>"\n'
        'guide <x> <y> "<instruction>"\n'
        'ask "<clarifying_question>"\n'
        'done "<human_summary>"'
    )


__all__ = [
    "CommandKind",
    "LineParseError",
    "LineParser",
    "ParsedCommand",
    "format_dsl_guide",
]
