"""列出程式和模板裡所有 _('...') / _m('...') 包起來的英文，以及還沒有中文翻譯的句子。

用法：python tools/extract_strings.py          列出缺少翻譯的句子
     python tools/extract_strings.py --all    列出全部
tests/test_upgrade_features.py 也用這個函式檢查「每一句都有中文」。
"""
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PATTERN = re.compile(r"""\b_m?\(\s*(?P<q>['"])(?P<text>(?:\\.|(?!(?P=q)).)*?)(?P=q)\s*[,)]""", re.S)


def extract():
    found = set()
    files = list((ROOT / "app" / "templates").rglob("*.html")) + list((ROOT / "app").glob("*.py"))
    for path in files:
        for m in PATTERN.finditer(path.read_text(encoding="utf-8")):
            text = m.group("text").replace("\\'", "'").replace('\\"', '"')
            found.add(text)
    sys.path.insert(0, str(ROOT))
    from app.constants import CATEGORIES, LOCATIONS, STATUSES
    from app.activity import PRIORITIES
    from app import auth, reports, staff
    found.update(LOCATIONS + CATEGORIES + STATUSES + PRIORITIES + ["student", "staff"])
    found.update(reports.REQUIRED_MESSAGES.values())
    found.update([reports.PHOTO_TOO_MANY, reports.PHOTO_TOO_LARGE, reports.PHOTO_BAD_TYPE,
                  staff.NOTE_REQUIRED_MESSAGE, staff.INVALID_STATUS_MESSAGE, auth.LOCKED_MESSAGE,
                  auth.DISABLED_MESSAGE, auth.UNVERIFIED_MESSAGE, auth.RESEND_SENT_MESSAGE,
                  auth.FORGOT_SENT_MESSAGE])
    found.update(staff.SORTS.values())
    found.discard("")
    return found


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    from app.translations_zh import ZH
    keys = sorted(extract())
    show = keys if "--all" in sys.argv else [k for k in keys if k not in ZH]
    for k in show:
        print(repr(k))
    print(f"# {len(show)} of {len(keys)}", file=sys.stderr)
