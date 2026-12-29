"""Build a running order from the comments of a Word script.

Teams mark music in Google Docs comments and download the script as DOCX. Each
comment is read in the order of the sentence it is attached to, and compared
with the names and numbers in the show folder. Anything uncertain is left for
the operator to decide; the script itself is only read.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
import re
import unicodedata

from PySide6.QtWidgets import QComboBox, QDialog, QVBoxLayout, QWidget

from backend import AppError
from i18n import tr
from scene_library import BGM, SFX, cue_number
from ui_theme import (BACKGROUND, CATEGORY_TINTS, Button, Card, CheckBox, Rows, arrange, breakable, column, font, label,
                      pick_file, row)


@dataclass(frozen=True)
class ScriptComment:
    text: str
    quote: str                # The words the comment is attached to, or their paragraph.
    anchor: tuple[int, int]   # Character range, to recognise replies in one thread.


@dataclass
class CueMention:
    comment: ScriptComment
    tracks: list[Path] = field(default_factory=list)  # One when certain; otherwise candidates.
    stops: bool = False       # The comment ends this cue rather than starting it.


# Reading

def read_comments(path: Path) -> list[ScriptComment]:
    """Comments in script order. Raises AppError for anything but a readable DOCX."""
    path = Path(path)
    if path.suffix.lower() != ".docx":
        raise AppError(tr("댓글은 Word(.docx) 대본에서만 읽을 수 있습니다.\nGoogle Docs에서는 파일 → 다운로드 → Microsoft Word로 저장하세요."))
    try:
        from docx import Document
        from docx.oxml.ns import qn
        document = Document(str(path))
        texts = {str(comment.comment_id): comment.text.strip() for comment in document.comments}
        starts: dict[str, int] = {}
        ends: dict[str, int] = {}
        paragraphs: dict[str, tuple[int, int]] = {}
        chunks: list[str] = []
        offset = 0

        def add(text: str) -> None:
            nonlocal offset
            chunks.append(text)
            offset += len(text)

        paragraph_start, open_ids = 0, []
        for node in document.element.body.iter():
            identifier = node.get(qn("w:id")) if isinstance(node.tag, str) else None
            if node.tag == qn("w:p"):
                for key in open_ids:
                    paragraphs[key] = (paragraph_start, offset)
                open_ids = []
                add("\n")
                paragraph_start = offset
            elif node.tag == qn("w:t"):
                add(node.text or "")
            elif node.tag in (qn("w:tab"), qn("w:br")):
                add(" ")
            elif node.tag == qn("w:commentRangeStart"):
                # Text boxes store their content twice; the first copy counts.
                if starts.setdefault(identifier, offset) == offset:
                    open_ids.append(identifier)
            elif node.tag == qn("w:commentRangeEnd"):
                ends.setdefault(identifier, offset)
            elif node.tag == qn("w:commentReference") and identifier not in starts:
                starts[identifier] = ends[identifier] = offset
                open_ids.append(identifier)
        for key in open_ids:
            paragraphs[key] = (paragraph_start, offset)
    except AppError:
        raise
    except Exception as exc:
        raise AppError(tr("DOCX를 읽을 수 없습니다: {error}", error=exc)) from exc
    body = "".join(chunks)
    result = []
    for identifier, start in sorted(starts.items(), key=lambda item: item[1]):  # Stable for one position.
        if texts.get(identifier):
            end = max(start, ends.get(identifier, start))
            quote = body[start:end].strip() or body[slice(*paragraphs.get(identifier, (start, end)))].strip()
            result.append(ScriptComment(texts[identifier], " ".join(quote.split()), (start, end)))
    # Comments on headers or footnotes have no place in the body; keep them last.
    result += [ScriptComment(text, "", (offset, offset)) for identifier, text in texts.items()
               if text and identifier not in starts]
    return result


# Matching

_BGM_WORDS = r"bgm|브금|비지엠|배경\s*음악|배경음|음악"
_SFX_WORDS = r"sfx|se|효과음|이펙트"
_WORD = rf"(?<![a-z0-9])(?:(?P<bgm>{_BGM_WORDS})|(?P<sfx>{_SFX_WORDS}))"
_NUMBER = r"(?P<number>[0-9]+(?:\.[0-9]+)?)(?![0-9])(?!\.[0-9])"
_DURATION = r"(?!\s*(?:초|분(?!위)|%|번째|회))"  # "BGM 3초 뒤" is a time, not cue 3.
_NUMBER_AFTER = _WORD + r"\s*(?:no\.?|[#_:\-])?\s*" + _NUMBER + _DURATION
_NUMBER_BEFORE = r"(?<![0-9.])" + _NUMBER + r"\s*번\s*" + _WORD
_REFERENCES = (re.compile(_NUMBER_AFTER), re.compile(_NUMBER_BEFORE))
_SOUND_HINT = re.compile(_WORD + r"(?![a-z])|\.(?:mp3|wav|m4a|flac|ogg)\b")
_STOP_WORDS = r"정지|멈|끄|꺼|끝|종료|페이드\s*아웃|(?<![a-z])(?:off|out|stop|fade\s*out)(?![a-z])"
_START_WORDS = r"시작|재생|틀|다시|페이드\s*인|(?<![a-z])(?:on|in|play|start|go|fade\s*in)(?![a-z])"
_STOP, _START = re.compile(_STOP_WORDS), re.compile(_START_WORDS)
_PREFIX = re.compile(r"^(?:bgm|sfx|se)?\s*[0-9]+(?:\.[0-9]+)?(?=[_\s\-.]|$)[_\s\-.]*|^(?:bgm|sfx|se)[_\s\-]+")
_GAP_WORD = "번"


def _normal(text: str) -> str:
    """One spelling for Hangul typed on any system, full-width digits and letter case."""
    return unicodedata.normalize("NFKC", text).casefold()


def _compact(text: str) -> tuple[str, list[int]]:
    """Letters and digits only, so ``bgm3_비 오는 날`` equals ``BGM3 비오는날``."""
    kept = [index for index, char in enumerate(text)
            if char.isalnum() or (char == "." and text[index - 1:index].isdigit() and text[index + 1:index + 2].isdigit())]
    return "".join(text[index] for index in kept), kept


def _hangul(char: str) -> bool:
    return "가" <= char <= "힣"


@dataclass
class _Found:
    start: int
    end: int
    tracks: set[Path]
    category: str | None = None  # Set for a number such as "BGM 3".


class CueMatcher:
    """Finds the show's cues in free text."""

    def __init__(self, folder: Path, tracks: list[Path], category: Callable[[Path], str | None]) -> None:
        self.tracks, self.category = tracks, category
        self.names: dict[str, set[Path]] = {}
        for path in tracks:
            stem = _normal(path.stem)
            title = _PREFIX.sub("", stem)
            if not any(char.isalpha() for char in title) or re.fullmatch(_BGM_WORDS + "|" + _SFX_WORDS, title.strip()):
                continue  # "bgm3" alone is found by its number; "2" or "음악" would match anything.
            nested = _normal(path.relative_to(folder).with_suffix("").as_posix())
            for name in {stem, title, nested}:
                self.names.setdefault(_compact(name)[0], set()).add(path)

    def _named(self, text: str) -> list[_Found]:
        compact, positions = _compact(text)
        found = []
        for name, tracks in self.names.items():
            index = compact.find(name)
            while index >= 0:
                start, end = positions[index], positions[index + len(name) - 1] + 1
                before, after = text[start - 1:start], text[end:end + 1]
                # Korean attaches particles to a title; anything else must end the word.
                whole = not after.isalnum() or (len(name) > 1 and _hangul(after))
                if name[-1].isdigit() and after == "." and text[end + 1:end + 2].isdigit():
                    whole = False
                if whole and not before.isalnum():
                    found.append(_Found(start, end, tracks))
                index = compact.find(name, index + 1)
        chosen: list[_Found] = []
        for item in sorted(found, key=lambda item: item.start - item.end):  # Longest names first.
            if all(item.end <= other.start or other.end <= item.start for other in chosen):
                chosen.append(item)
        return chosen

    def _numbered(self, category: str, number: Decimal) -> set[Path]:
        tracks = {path for path in self.tracks if cue_number(path, category) == number}
        if category == SFX:
            # Before v1.0 effects were also saved as "bgm…", in an effects folder.
            return tracks or {path for path in self.tracks if cue_number(path, BGM) == number and self.category(path) == SFX}
        return {path for path in tracks if self.category(path) != SFX} or tracks

    def find(self, text: str) -> list[_Found]:
        """Cues mentioned in one normalised text, in order. Empty or several tracks need a decision."""
        found = self._named(text)
        for pattern in _REFERENCES:
            for match in pattern.finditer(text):
                if all(match.end() <= item.start or item.end <= match.start() for item in found):
                    category = BGM if match["bgm"] else SFX
                    found.append(_Found(match.start(), match.end(), self._numbered(category, Decimal(match["number"])), category))
        found.sort(key=lambda item: item.start)
        merged: list[_Found] = []
        for item in found:
            previous = merged[-1] if merged else None
            if previous and self._same_cue(previous, item, text):
                common = previous.tracks & item.tracks
                numbered = previous if previous.category else item
                named = item if numbered is previous else previous
                # A number without a file leaves the title to decide; a contradiction is asked about.
                previous.tracks = common or (previous.tracks | item.tracks if numbered.tracks else named.tracks)
                previous.end, previous.category = item.end, None
            elif not (previous and len(item.tracks) == 1 and previous.tracks == item.tracks):
                merged.append(item)
        return merged

    def _same_cue(self, first: _Found, second: _Found, text: str) -> bool:
        """Whether "BGM 3 오프닝" or "오프닝 (BGM 3)" names one cue twice."""
        if (first.category is None) == (second.category is None):
            return False
        gap = text[first.end:second.start].replace(_GAP_WORD, "", 1)
        if len(gap) > 4 or any(char.isalnum() or char in ",/+&\n" for char in gap):
            return False
        if first.tracks & second.tracks:
            return True
        number, name = (first, second) if first.category else (second, first)
        return first is number and any(self.category(path) in (None, number.category) for path in name.tracks)


def find_mentions(comments: list[ScriptComment], matcher: CueMatcher) -> tuple[list[CueMention], int]:
    """Cue mentions in script order, and how many comments are not about sound."""
    mentions: list[CueMention] = []
    unrelated = 0
    threads: dict[tuple[int, int], set[Path]] = {}
    for comment in comments:
        text = _normal(comment.text)
        found = matcher.find(text)
        if not found:
            if _SOUND_HINT.search(text):
                mentions.append(CueMention(comment))
            else:
                unrelated += 1
            continue
        seen = threads.setdefault(comment.anchor, set())
        earlier = set(seen)
        for index, item in enumerate(found):
            if len(item.tracks) == 1 and item.tracks <= earlier:
                continue  # A reply that repeats the cue of its own thread.
            seen |= item.tracks if len(item.tracks) == 1 else set()
            following = found[index + 1].start if index + 1 < len(found) else len(text)
            around = text[item.end:following]
            if index == 0 and not _STOP.search(around) and not _START.search(around):
                around = text[:item.start]
            mentions.append(CueMention(comment, sorted(item.tracks), bool(_STOP.search(around)) and not _START.search(around)))
    return mentions, unrelated


# Review

class _MentionRow(Card):
    """One mention: ticked when it is certain, waiting for a choice when it is not."""

    def __init__(self, mention: CueMention, folder: Path, tracks: list[Path], category: str | None,
                 changed: Callable[[], None]) -> None:
        super().__init__(CATEGORY_TINTS[category], 6)
        certain = len(mention.tracks) == 1
        self._paths = mention.tracks or tracks
        self.tick = CheckBox("", certain and not mention.stops, changed)
        quote = mention.comment.quote or tr("본문 위치 없음")
        note = " ".join(mention.comment.text.split())
        self.choice: QComboBox | None = None
        if certain:
            name = label(breakable(self._name(folder, self._paths[0])), bold=True, wrap=True)
        else:
            name = self.choice = QComboBox()
            name.setFont(font(12))
            name.setFixedHeight(30)
            name.setPlaceholderText(tr("음원 선택…"))
            name.addItems([self._name(folder, path) for path in self._paths])
            name.setCurrentIndex(-1)
            name.activated.connect(self._pick)
            self.tick.setEnabled(False)
        name.setFixedWidth(240)
        texts = column(label(f"“{quote[:80]}{'…' if len(quote) > 80 else ''}”", size=12, muted=True, wrap=True),
                       label(f"{note[:120]}{'…' if len(note) > 120 else ''}", wrap=True), spacing=3)
        self.setLayout(row(self.tick, (texts, 1), name, margins=(10, 8, 10, 8), spacing=8))

    @staticmethod
    def _name(folder: Path, path: Path) -> str:
        return path.relative_to(folder).as_posix()

    def _pick(self, _index: int) -> None:
        self.tick.setEnabled(True)
        self.tick.setChecked(True)

    @property
    def picked(self) -> Path | None:
        if not self.tick.isChecked():
            return None
        return self._paths[0 if self.choice is None else self.choice.currentIndex()]


class CommentOrderDialog(QDialog):
    """Shows what was found and applies only what the operator leaves ticked."""

    def __init__(self, order, path: Path) -> None:
        comments = read_comments(path)  # An unreadable script leaves no window behind.
        super().__init__(order)
        self.order = order
        self.folder, self.tracks = order.folder, list(order.tracks)
        self.setWindowTitle(tr("Word 댓글로 대본순 채우기"))
        self.resize(760, 620)
        self.setMinimumSize(560, 380)
        self.name_label = label(bold=True, wrap=True)
        self.summary_label = label(muted=True, size=12, wrap=True)
        self.list = Rows()
        self.apply_button = Button("", self._apply, accent=True)
        self.rows: list[_MentionRow] = []
        arrange(QVBoxLayout(self), row((self.name_label, 1), Button(tr("다른 대본…"), self._choose, compact=True)), self.summary_label,
                (Card(BACKGROUND, layout=column(self.list)), 1), self.apply_button, margins=(16, 14, 16, 12), spacing=8)
        self._show(path, comments)

    def _choose(self) -> None:
        path = ask_script(self)
        if path is not None:
            try:
                self._show(path, read_comments(path))
            except AppError as exc:
                self.summary_label.setText(str(exc))

    def _show(self, path: Path, comments: list[ScriptComment]) -> None:
        category = self.order.panel.deck.category
        mentions, unrelated = find_mentions(comments, CueMatcher(self.folder, self.tracks, category))
        self.name_label.setText(breakable(Path(path).name))
        self.list.clear()
        self.rows = [_MentionRow(mention, self.folder, self.tracks,
                                 category(mention.tracks[0]) if len(mention.tracks) == 1 else None, self._count) for mention in mentions]
        for shown in self.rows:
            self.list.rows.addWidget(shown)
        unsure = sum(len(mention.tracks) != 1 for mention in mentions)
        stops = sum(mention.stops for mention in mentions)
        lines = [tr("댓글 {total}개 중 음원 언급 {count}건을 대본 순서로 찾았습니다.", total=len(comments), count=len(mentions))]
        if unsure:
            lines.append(tr("{count}건은 음원을 정할 수 없어 선택이 필요합니다.", count=unsure))
        if stops:
            lines.append(tr("정지로 보이는 {count}건은 체크를 꺼 두었습니다.", count=stops))
        if unrelated:
            lines.append(tr("음원 언급이 없는 댓글 {count}개는 제외했습니다.", count=unrelated))
        self.summary_label.setText(" ".join(lines))
        if not mentions:
            self.list.rows.addWidget(label(tr("음원 폴더의 이름이나 번호가 들어간 댓글이 없습니다."), muted=True, wrap=True))
        self._count()

    def picked(self) -> list[Path]:
        return [shown.picked for shown in self.rows if shown.picked is not None]

    def _count(self) -> None:
        count = len(self.picked())
        self.apply_button.setText(tr("대본순에 적용 ({count}개)", count=count))
        self.apply_button.setEnabled(bool(count))

    def _apply(self) -> None:
        if (self.order.folder != self.folder or self.order.tracks != self.tracks  # Another show was opened meanwhile.
                or self.order.replace_with(self.picked(), parent=self)):
            self.close()


def ask_script(parent: QWidget) -> Path | None:
    return pick_file(parent, tr("댓글이 있는 Word 대본"), [(tr("Word 문서"), "*.docx")])
