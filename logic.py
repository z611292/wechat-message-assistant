"""Pure functions used by the contact picker and batch planner."""
from dataclasses import dataclass, replace
import re
import unicodedata


def normalize(value: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value)).casefold()


def keyword_related(query: str, text: str) -> bool:
    """Match a keyword with at most one OCR insertion, deletion or substitution."""
    key, value = normalize(query), normalize(text)
    if not key or not value:
        return False
    if key in value:
        return True
    if len(key) < 3:
        return False
    # Free leading and trailing characters allow a match inside a display name.
    previous = [0] * (len(value) + 1)
    for i, char in enumerate(key, 1):
        current = [i]
        for j, other in enumerate(value, 1):
            current.append(min(previous[j]+1, current[j-1]+1, previous[j-1]+(char != other)))
        previous = current
    return min(previous) <= 1


def parse_names(text: str) -> list[str]:
    result, seen = [], set()
    for line in text.splitlines():
        name = line.strip()
        key = normalize(name)
        if key and key not in seen:
            seen.add(key)
            result.append(name)
    return result


@dataclass(frozen=True)
class Box:
    text: str
    score: float
    x: float
    y: float
    right: float
    bottom: float
    section: str = ""

    @property
    def cy(self):
        return (self.y + self.bottom) / 2


HEADINGS = {
    "联系人", "群聊", "群聊名称", "聊天记录", "公众号", "小程序", "功能",
    "搜一搜", "搜索网络结果", "收藏", "最近使用", "最近搜索", "更多",
    "搜索网络", "相关搜索", "企业微信", "企业微信联系人", "标签", "最常使用",
}
END_MARKERS = ("查看更多", "查看全部", "更多联系人", "显示更多", "全部联系人")


@dataclass
class SearchResult:
    candidates: list[Box]
    complete: bool
    reason: str


def join_name_fragments(boxes: list[Box], scale: float) -> list[Box]:
    """Join adjacent OCR pieces of a highlighted name on the same line."""
    lines = []
    for b in sorted(boxes, key=lambda item: item.cy):
        line = next((line for line in lines if abs(line[0].cy-b.cy) <= 5*scale), None)
        if line is None:
            lines.append([b])
        else:
            line.append(b)
    result = []
    for line in lines:
        joined = []
        for b in sorted(line, key=lambda item: item.x):
            if joined and -2*scale <= b.x-joined[-1].right <= 10*scale:
                a = joined[-1]
                joined[-1] = Box(a.text+b.text, min(a.score, b.score), a.x,
                                 min(a.y, b.y), b.right, max(a.bottom, b.bottom))
            else:
                joined.append(b)
        result.extend(joined)
    return result


def parse_contacts(boxes: list[Box], query: str = "", scale: float = 1) -> SearchResult:
    """Only accept text between a recognized contacts heading and next section.

    Unknown layout, low confidence and visible truncation never imply uniqueness.
    Coordinates are relative to the screenshot crop.
    """
    ordered = sorted(boxes, key=lambda b: (b.cy, b.x))
    # WeChat lists its built-in File Transfer Assistant under 功能.
    def heading(b):
        return b.x <= 45*scale and b.score >= .80 and (
            normalize(b.text) in HEADINGS or
            any(m in normalize(b.text) for m in END_MARKERS))

    if normalize(query) == "文件传输助手":
        functions = [b for b in ordered if heading(b) and normalize(b.text) == "功能"]
        if len(functions) == 1:
            top = functions[0].bottom
            end = min((b.y for b in ordered if b.y > top and heading(b)),
                      default=float("inf"))
            helper = [b for b in ordered if top <= b.y < end and b.x >= 30 and
                      b.x <= 130*scale and b.score >= .80 and
                      normalize(b.text) == "文件传输助手"]
            if len(helper) == 1:
                return SearchResult(helper, True, "文件传输助手")
    headers = [b for b in ordered if heading(b) and normalize(b.text) == "联系人"]
    recent = [b for b in ordered if heading(b) and
              normalize(b.text) in {"最近使用", "最常使用"}]
    if len(headers) > 1 or (not headers and not recent):
        return SearchResult([], False, "未识别到唯一的联系人分区")
    names, uncertain, truncated = [], False, False
    for header in sorted(headers + recent, key=lambda b: b.y):
        top = header.bottom
        end = min((b.y for b in ordered if b.y > top and heading(b)), default=float("inf"))
        limit = min(end, top+450*scale) if end == float("inf") else end
        section = join_name_fragments([b for b in ordered if top <= b.y < limit], scale)
        truncated |= any(any(m in normalize(b.text) for m in END_MARKERS) or
                         normalize(b.text) == "更多" for b in ordered
                         if top <= b.y <= end + 2)
        uncertain |= any(b.score < .80 and 35*scale <= b.x <= 130*scale for b in section)
        names.extend(replace(b, section=normalize(header.text)) for b in section
                     if b.score >= .80 and normalize(b.text) not in HEADINGS
                     and 35*scale <= b.x <= 130*scale)
    matching = [b for b in names if keyword_related(query, b.text)]
    if query and not matching:
        return SearchResult(names[:3], False, "显示名称需手动确认")
    if matching:
        key = normalize(query)
        names = sorted(matching, key=lambda b: (
            0 if normalize(b.text) == key else 1 if normalize(b.text).startswith(key) else
            2 if key in normalize(b.text) else 3,
            b.cy))
    return SearchResult(names, bool(names) and not truncated and not uncertain,
                        "结果可能不完整" if truncated else "结果文字识别不清" if uncertain else
                        ("已识别" if names else "未识别到联系人"))


def exact_candidates(result: SearchResult, name: str) -> list[Box]:
    return [b for b in result.candidates if normalize(b.text) == normalize(name)]


def resolve_selected_contact(result: SearchResult, name: str, query: str,
                             keyword_unique: bool) -> Box | None:
    """Allow OCR differences outside a keyword only for a unique search."""
    if not result.complete:
        return None
    exact = exact_candidates(result, name)
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        return None
    key = normalize(query)
    if not keyword_unique or not key or not keyword_related(key, name):
        return None
    if len(result.candidates) == 1:
        candidate = result.candidates[0]
        if candidate.score >= .85 and keyword_related(key, candidate.text):
            return candidate
    return None


def unique_targets(names: list[str]) -> list[str]:
    return parse_names("\n".join(names))
