"""Batch execution and deferred review. No uncertain message is retried."""
from dataclasses import dataclass, field
from uuid import uuid4

from wechat_driver import DraftReviewNeeded, MatchError, NotSentError, PendingSend
from logic import normalize


@dataclass
class BatchIssue:
    name: str
    kind: str
    content: object
    status: str
    reason: str
    attempted: bool = False
    preview: object = field(default=None, repr=False)
    id: str = field(default_factory=lambda: uuid4().hex)


def run_batch(driver, targets, kinds, control, record, progress=lambda message: None, issues=None,
              search_queries=None, unique_queries=None):
    if issues is None:
        issues = []

    def add_issue(name, kind, content, status, reason, attempted=False, preview=None):
        issue = BatchIssue(name, kind, content, status, reason, attempted, preview)
        issues.append(issue)
        record(name, kind, status, reason, issue.id)
        return issue

    def remaining_contacts(start):
        for other in targets[start:]:
            add_issue(other, "contact", None, "未处理", "批次提前停止，尚未处理此联系人。")

    def remaining_messages(name, start, reason):
        for rest_kind, rest_content in kinds[start:]:
            add_issue(name, rest_kind, rest_content, "未点击发送", reason)

    for i, name in enumerate(targets, 1):
        try:
            control.checkpoint()
        except Exception:
            remaining_contacts(i-1)
            raise
        progress(f"正在处理 {i}/{len(targets)}，待核实 {len(issues)} 项")
        try:
            if search_queries is None:
                driver.open_exact(name)
            elif unique_queries is None:
                driver.open_exact(name, query=search_queries[normalize(name)])
            else:
                driver.open_exact(name, query=search_queries[normalize(name)],
                                  keyword_unique=normalize(name) in unique_queries)
        except MatchError as exc:
            add_issue(name, "contact", None, "跳过，未点击发送", str(exc))
            continue
        except Exception as exc:
            add_issue(name, "contact", None, "未处理", str(exc))
            remaining_contacts(i)
            raise
        for j, (kind, content) in enumerate(kinds):
            try:
                baseline = driver.prepare(name, kind, content)
            except DraftReviewNeeded as exc:
                add_issue(name, kind, content, "未点击发送", str(exc), preview=exc.preview)
                remaining_messages(name, j+1, "前一项草稿需要核实，已跳过本联系人剩余消息。")
                break
            except Exception as exc:
                add_issue(name, kind, content, "未点击发送", str(exc))
                remaining_messages(name, j+1, "批次提前停止，尚未发送。")
                remaining_contacts(i)
                raise
            # Persist intent before the irreversible click.
            record(name, kind, "准备点击发送", "")
            try:
                confirmation = driver.submit(baseline, name, kind, content)
            except DraftReviewNeeded as exc:
                add_issue(name, kind, content, "未点击发送", str(exc), preview=exc.preview)
                remaining_messages(name, j+1, "前一项草稿需要核实，已跳过本联系人剩余消息。")
                break
            except NotSentError as exc:
                add_issue(name, kind, content, "未点击发送", str(exc))
                remaining_messages(name, j+1, "批次提前停止，尚未发送。")
                remaining_contacts(i)
                raise
            except Exception as exc:
                add_issue(name, kind, content, "状态不明，需人工核实", str(exc), attempted=True)
                remaining_messages(name, j+1, "上一条状态不明，批次已停止。")
                remaining_contacts(i)
                raise
            if isinstance(confirmation, PendingSend):
                add_issue(name, kind, content, "状态不明，需人工核实", confirmation.reason,
                          attempted=True, preview=confirmation.preview)
                if not confirmation.draft_empty:
                    remaining_messages(name, j+1, "上一条输入区未确认清空，已跳过本联系人剩余消息。")
                    break
                continue
            if confirmation == "人工确认":
                record(name, kind, "人工确认已发送，输入区已清空", "")
                continue
            if confirmation in {"已确认新文字气泡", "已确认新图片气泡"}:
                record(name, kind, confirmation, "下一条发送前会再次核对输入区。")
                continue
            if confirmation != "自动确认":
                add_issue(name, kind, content, "状态不明，需人工核实", "发送结果未返回有效确认。", attempted=True)
                remaining_messages(name, j+1, "上一条状态不明，批次已停止。")
                remaining_contacts(i)
                raise RuntimeError("发送结果未返回有效确认。")
            record(name, kind, "已确认新消息气泡，输入区已清空", "")
        try:
            control.wait(2)
        except Exception:
            remaining_contacts(i)
            raise
    return issues
