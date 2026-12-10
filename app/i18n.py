"""中英文切換。

程式和模板裡的文字一律寫英文，外面包一層 _()，例如 {{ _('Report a problem') }}。
語言是中文時，到 translations_zh.py 的 ZH 字典找對應的中文；找不到就顯示英文原文。

語言怎麼決定（依序）：
1. 網址帶 ?lang=zh 或 ?lang=en（導覽列的語言切換就是這樣，選了會記在 cookie）
2. cookie 裡記住的語言
3. 瀏覽器的語言設定（台灣的瀏覽器通常是 zh-TW，所以第一次打開就是中文）
4. 都沒有就用英文（自動化測試就是這種情況，所以測試比對的英文文字不受影響）
"""
from flask import g, has_request_context, request
from markupsafe import Markup

from .translations_zh import ZH

LANGS = ("en", "zh")
COOKIE = "lang"


def pick_language():
    lang = request.args.get("lang") or request.cookies.get(COOKIE)
    if lang in LANGS:
        return lang
    best = request.accept_languages.best_match(["en", "zh", "zh-TW", "zh-Hant", "zh-CN"])
    return "zh" if best and best.startswith("zh") else "en"


def current_lang():
    # 不在網頁請求裡（例如單元測試直接呼叫函式、背景工作）一律用英文
    if not has_request_context():
        return "en"
    return g.get("lang", "en")


def gettext(text, **values):
    if current_lang() == "zh":
        text = ZH.get(text, text)
    return text.format(**values) if values else text


def gettext_markup(text, **values):
    """翻譯含有 HTML（例如 <strong>）的句子；values 會先做 HTML escape。"""
    if current_lang() == "zh":
        text = ZH.get(text, text)
    return Markup(text).format(**values) if values else Markup(text)


def init_app(app):
    @app.before_request
    def set_language():
        g.lang = pick_language()

    @app.after_request
    def remember_language(resp):
        chosen = request.args.get("lang")
        if chosen in LANGS:
            resp.set_cookie(COOKIE, chosen, max_age=365 * 24 * 3600, samesite="Lax")
        return resp

    app.jinja_env.globals.update(_=gettext, _m=gettext_markup, current_lang=current_lang)
