"""AI 코멘트의 마크다운을 화면·메일에 그릴 수 있는 블록으로 나눈다.

코멘트 프롬프트가 마크다운으로 쓰여 있어 모델도 마크다운으로 답한다(## 제목, - 목록, 1. 목록,
**굵게**). 메일과 대시보드가 이를 글자 그대로 보여 "##", "**" 가 고객사에 그대로 나가던 것을
고친다. 저장된 코멘트 20건에서 쓰인 문법이 이 넷뿐이라 그것만 다룬다 — 나머지는 글자 그대로.

HTML 을 만들지 않고 블록만 돌려준다: 그리는 쪽(Jinja autoescape · React)이 글자를 이스케이프하므로
코멘트에 섞인 태그는 글자로 보인다.

프론트 lib/commentMarkup.ts 가 **같은 규칙**이다 — 바꾸면 같이. 두 언어의 정규식은 유니코드
처리가 달라(\\d·\\s·. ·strip 의 범위) 공백은 [ \\t], 숫자는 [0-9] 로만 쓰고, 정규식은 되돌아가기가
없는 모양으로만 쓴다(코멘트는 사람이 고치고 엑셀에서도 들어온다 — 긴 공백 줄에 멈추지 않게).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

_HEADING = re.compile(r"#{1,6}[ \t]")
_BULLET = re.compile(r"[ \t]*[-*•][ \t]+")
_ORDERED = re.compile(r"[ \t]*([0-9]{1,3})[.)][ \t]+")
_RULE = re.compile(r"[ \t]*(?:-[ \t]*){3,}|[ \t]*(?:\*[ \t]*){3,}|[ \t]*(?:_[ \t]*){3,}")
# ***굵게*** 도 굵게 — 안쪽 글자는 * 로 시작하거나 끝나지 않는다
_BOLD = re.compile(r"\*\*\*?([^*](?:[^\n]*?[^*])?)\*?\*\*")
_WS = " \t"


@dataclass(frozen=True, slots=True)
class Span:
    text: str
    bold: bool = False


@dataclass(slots=True)
class Block:
    kind: Literal["heading", "paragraph", "bullets", "numbers"]
    # heading·paragraph 는 줄 하나 이상(문단 안 줄바꿈 유지), 목록은 항목 하나가 한 줄
    lines: list[list[Span]] = field(default_factory=list)
    start: int = 1  # numbers 의 첫 번호


def spans(text: str) -> list[Span]:
    """**굵게** 만 나눈다. 짝이 없는 ** 는 글자 그대로."""
    out: list[Span] = []
    pos = 0
    for m in _BOLD.finditer(text):
        if m.start() > pos:
            out.append(Span(text[pos : m.start()]))
        out.append(Span(m.group(1), bold=True))
        pos = m.end()
    if pos < len(text):
        out.append(Span(text[pos:]))
    return out


def _heading_text(rest: str) -> str:
    """'## 제목 ##' 의 '제목' — 끝의 #은 앞에 공백이 있을 때만 닫는 표시로 본다('C#' 은 그대로)."""
    text = rest.strip(_WS)
    bare = text.rstrip("#")
    if bare != text and (not bare or bare[-1] in _WS):
        text = bare.rstrip(_WS)
    return text


def _item(pattern: re.Pattern[str], line: str) -> re.Match[str] | None:
    """목록 표시. 내용이 숫자로 시작하면 목록이 아니라 글로 본다 — '11. 1.~11. 30. 기간',
    '3. 4분기', '- 22.25% 감소' 처럼 날짜·분기·음수로 시작하는 문장을 목록으로 읽으면 번호나
    음수 부호가 사라져 뜻이 바뀐다. 글로 두면 기호가 남을 뿐이다."""
    m = pattern.match(line)
    if m is None or m.end() == len(line) or line[m.end()] in "0123456789":
        return None
    return m


def comment_blocks(text: str | None) -> list[Block]:
    # 만드는 동안은 줄을 글자로 들고 있다가 끝에서 spans 로 — 목록 항목이 줄바꿈으로 이어질 때
    # 두 줄에 걸친 **굵게** 도 짝을 찾게
    raw_blocks: list[tuple[str, list[str], int]] = []
    current: tuple[str, list[str], int] | None = None
    for raw in (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.rstrip(_WS)
        if not line or _RULE.fullmatch(line):
            current = None
            continue
        if _HEADING.match(line):
            raw_blocks.append(("heading", [_heading_text(line.lstrip("#"))], 1))
            current = None
        elif m := _item(_BULLET, line):
            if current is None or current[0] != "bullets":
                current = ("bullets", [], 1)
                raw_blocks.append(current)
            current[1].append(line[m.end() :])
        elif m := _item(_ORDERED, line):
            if current is None or current[0] != "numbers":
                current = ("numbers", [], int(m.group(1)))
                raw_blocks.append(current)
            current[1].append(line[m.end() :])
        elif current is not None and current[0] == "paragraph":
            current[1].append(line.strip(_WS))
        elif current is not None and line[0] in _WS:
            # 들여 쓴 줄만 목록 항목의 이어지는 줄 — 들여쓰지 않은 줄은 목록 뒤 새 문단
            current[1][-1] += " " + line.strip(_WS)
        else:
            current = ("paragraph", [line.strip(_WS)], 1)
            raw_blocks.append(current)
    return [Block(kind, [spans(t) for t in lines], start) for kind, lines, start in raw_blocks]  # type: ignore[arg-type]
