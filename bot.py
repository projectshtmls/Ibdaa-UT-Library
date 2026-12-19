import os, re, asyncio, logging, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from telegram import InlineKeyboardButton as B, InlineKeyboardMarkup as M, Update
from telegram.ext import (Application, CommandHandler, CallbackQueryHandler,
                          MessageHandler, filters, ContextTypes)
from supabase import create_client
from dotenv import load_dotenv

load_dotenv()  # يقرأ ملف .env محلياً إن وُجد (على Render تُستخدم متغيرات الخدمة)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("ibdaa")



def need(name):
    v = os.environ.get(name, "").strip()
    if not v:
        raise SystemExit(f"خطأ: متغير البيئة {name} غير موجود. راجع ملف .env.example وملف README.md")
    return v


def parse_admins(raw):
    ids, bad = set(), []
    for p in re.split(r"[,\s;،]+", raw or ""):
        if not p: continue
        if p.isdigit() and int(p) > 0: ids.add(int(p))
        else: bad.append(p)
    return ids, bad


TOKEN = need("BOT_TOKEN")
ADMINS, _bad_ids = parse_admins(os.environ.get("ADMIN_IDS", ""))
if _bad_ids:
    log.warning("ADMIN_IDS يحتوي قيماً غير صالحة (يجب أن تكون أرقاماً فقط) وتم تجاهلها: %s", _bad_ids)
if not ADMINS:
    log.warning("لم يتم تحديد أي مشرف صالح في ADMIN_IDS. لوحة الإدارة معطلة تماماً حتى يُضبط المتغير.")
else:
    log.info("تم تحميل %d مشرف/مشرفين.", len(ADMINS))
SUPPORT = os.environ.get("SUPPORT_USERNAME", "")
db = create_client(need("SUPABASE_URL"), need("SUPABASE_SERVICE_KEY"))

PAGE = 8
TBL = {"sub": "subjects", "sec": "sections", "fil": "files", "cat": "categories"}
PARENT = {"sec": "subject_id", "fil": "section_id"}
DEFAULTS = ["📄 الملخصات", "📝 التسريبات", "📘 الكتاب", "📋 نماذج الاختبارات"]
# رابط منشور تيليجرام: t.me/قناة/رقم أو t.me/c/معرف/رقم
URL = re.compile(r"^https://(t\.me|telegram\.me)/(c/\d+|[A-Za-z0-9_]{4,})/\d+(/\d+)?(\?\S*)?$")
ADMIN_ACTIONS = {"adm", "addsub", "asl", "addsec", "secs", "files", "addfile", "stats",
                 "pk", "pq", "as", "af", "ag", "ps", "pf", "pg", "m", "e", "tg", "mv",
                 "dl", "dly", "ok", "skip",
                 "cats", "addcat", "cs", "mc", "mk", "fc", "asa"}
PICK_TITLES = {"as": "اختر المادة لإضافة قسم:", "ps": "اختر المادة:",
               "af": "اختر المادة:", "pf": "اختر المادة:"}
HOME = [B("🏠 الرئيسية", callback_data="home")]
BACK_ADM = [B("🔙 لوحة الإدارة", callback_data="adm")]
CANCEL = [B("❌ إلغاء", callback_data="adm")]
WELCOME = ("مرحباً بك في إبداء | مكتبة الطالب 🎓\n"
           "منصتك للوصول إلى الملخصات والكتب والتجميعات الدراسية لطلاب جامعة تبوك.")
# ----- الاشتراك الإجباري -----
REQUIRED_CHANNEL = "@TU_Tabuk"
CHANNEL_URL = "https://t.me/TU_Tabuk"
CHECK_CB = "chk"
SUB_TEXT = ("🔒 للاستفادة من البوت يجب الاشتراك أولاً في قناتنا:\n"
            f"{REQUIRED_CHANNEL}\n\n"
            "بعد الاشتراك اضغط على «✅ تحققت من الاشتراك».")
SUB_ERROR_TEXT = ("⚠️ تعذر التحقق من اشتراكك في القناة حالياً.\n"
                  "يرجى المحاولة مرة أخرى بعد قليل بالضغط على «✅ تحققت من الاشتراك».")
SUB_NOT_FOUND_ALERT = "❌ لم يتم العثور على اشتراكك في القناة بعد. اشترك ثم اضغط «تحققت من الاشتراك»."
SUB_ERROR_ALERT = "⚠️ تعذر التحقق حالياً، حاول مرة أخرى بعد قليل."


def run(f, *a, **k):
    """تنفيذ عمليات قاعدة البيانات في خيط منفصل حتى لا يتوقف البوت."""
    return asyncio.to_thread(f, *a, **k)


# ================= طبقة البيانات (متزامنة، تُستدعى عبر run) =================
def get(t, i):
    d = db.table(TBL[t]).select("*").eq("id", int(i)).limit(1).execute().data
    return d[0] if d else None


def lst(t, parent=None, admin=False):
    q = db.table(TBL[t]).select("*")
    if t in PARENT and parent is not None:
        q = q.eq(PARENT[t], int(parent))
    if not admin:
        q = q.eq("hidden", False)
    return q.order("sort_order").order("id").execute().data


def next_order(t, parent=None):
    return max([s["sort_order"] or 0 for s in lst(t, parent, True)], default=0) + 1


def cnt(t):
    return db.table(TBL[t]).select("id", count="exact").limit(1).execute().count


def section_counts(ids):
    if not ids: return {}
    rows = db.table("files").select("section_id").eq("hidden", False).in_("section_id", ids).execute().data
    out = {}
    for r in rows: out[r["section_id"]] = out.get(r["section_id"], 0) + 1
    return out


def latest_files():
    return (db.table("files")
            .select("name,url,hidden,created_at,sections(name,hidden,subjects(name,hidden))")
            .eq("hidden", False).order("created_at", desc=True).limit(40).execute().data)


def last_update():
    d = db.table("files").select("created_at").order("created_at", desc=True).limit(1).execute().data
    return d[0]["created_at"][:10] if d else None


def url_exists(cid, url, exclude=None):
    q = db.table("files").select("id").eq("section_id", int(cid)).eq("url", url)
    if exclude: q = q.neq("id", int(exclude))
    return bool(q.limit(1).execute().data)


def dependents(t, i):
    if t == "sub":
        ids = [s["id"] for s in db.table("sections").select("id").eq("subject_id", int(i)).execute().data]
        n = db.table("files").select("id", count="exact").in_("section_id", ids).limit(1).execute().count if ids else 0
        return len(ids), n
    if t == "sec":
        return 0, db.table("files").select("id", count="exact").eq("section_id", int(i)).limit(1).execute().count
    return 0, 0


class NotFound(Exception):
    """العنصر المطلوب لم يعد موجوداً في قاعدة البيانات."""


class CatNotEmpty(Exception):
    """التصنيف يحتوي على مقررات ولا يمكن حذفه قبل نقلها."""


def toggle(t, i):
    r = get(t, i)
    if not r: raise NotFound()
    res = db.table(TBL[t]).update({"hidden": not r["hidden"]}).eq("id", r["id"]).execute()
    if not res.data: raise NotFound()


def move(t, i, d):
    r = get(t, i)
    if not r: raise NotFound()
    items = lst_subs(r.get("category_id"), True) if t == "sub" else lst(t, r[PARENT[t]] if t in PARENT else None, True)
    ids = [s["id"] for s in items]
    j = ids.index(int(i)); n = j - 1 if d == "u" else j + 1
    if 0 <= n < len(ids):
        ids[j], ids[n] = ids[n], ids[j]
        for pos, x in enumerate(ids, 1):
            db.table(TBL[t]).update({"sort_order": pos}).eq("id", x).execute()


def delete_row(t, i):
    r = get(t, i)
    if not r: raise NotFound()
    if t == "cat" and cat_subject_count(r["id"]): raise CatNotEmpty()
    res = db.table(TBL[t]).delete().eq("id", r["id"]).execute()   # العناصر التابعة تُحذف عبر ON DELETE CASCADE
    if not res.data: raise RuntimeError("لم يتم حذف أي صف")
    return r


# ----- التصنيفات -----
def lst_subs(cat=None, admin=False):
    """مقررات تصنيف معيّن؛ cat=None تعني المقررات غير المصنفة."""
    q = db.table("subjects").select("*")
    q = q.is_("category_id", "null") if cat is None else q.eq("category_id", int(cat))
    if not admin:
        q = q.eq("hidden", False)
    return q.order("sort_order").order("id").execute().data


def cat_counts(admin=False):
    """عدد المقررات لكل تصنيف (المفتاح 0 = غير مصنف)."""
    q = db.table("subjects").select("category_id")
    if not admin:
        q = q.eq("hidden", False)
    out = {}
    for r in q.execute().data:
        k = r.get("category_id") or 0
        out[k] = out.get(k, 0) + 1
    return out


def cat_subject_count(cid):
    return db.table("subjects").select("id", count="exact").eq("category_id", int(cid)).limit(1).execute().count


def cat_name_exists(name, exclude=None):
    q = db.table("categories").select("id").eq("name", name)
    if exclude: q = q.neq("id", int(exclude))
    return bool(q.limit(1).execute().data)


def code_exists(code, exclude=None):
    q = db.table("subjects").select("id").eq("code", code)
    if exclude: q = q.neq("id", int(exclude))
    return bool(q.limit(1).execute().data)


def sub_ok(s):
    """هل المقرر ظاهر للطالب؟ (غير مخفي وتصنيفه غير مخفي)."""
    if not s or s["hidden"]: return False
    if s.get("category_id"):
        c = get("cat", s["category_id"])
        if c and c["hidden"]: return False
    return True


def set_category(sid, cid):
    s = get("sub", sid)
    if not s: raise NotFound()
    cid = int(cid) or None
    if cid and not get("cat", cid): raise NotFound()
    order = max([x["sort_order"] or 0 for x in lst_subs(cid, True)], default=0) + 1
    res = db.table("subjects").update({"category_id": cid, "sort_order": order}).eq("id", s["id"]).execute()
    if not res.data: raise NotFound()


def save_flow(f):
    k = f["kind"]
    if k == "addcat":
        db.table("categories").insert({"name": f["name"], "sort_order": next_order("cat")}).execute()
    elif k == "addsub":
        row = {"name": f["name"], "code": f.get("code") or None, "sort_order": next_order("sub")}
        if f.get("cat"):
            if not get("cat", f["cat"]): raise NotFound()
            row["category_id"] = f["cat"]
        r = db.table("subjects").insert(row).execute().data[0]
        try:
            db.table("sections").insert([{"subject_id": r["id"], "name": n, "sort_order": j}
                                         for j, n in enumerate(DEFAULTS, 1)]).execute()
        except Exception:
            db.table("subjects").delete().eq("id", r["id"]).execute()   # تراجع كي لا تبقى مادة بلا أقسام
            raise
    elif k == "addsec":
        if not get("sub", f["sid"]): raise NotFound()
        db.table("sections").insert({"subject_id": f["sid"], "name": f["name"],
                                     "sort_order": next_order("sec", f["sid"])}).execute()
    elif k == "addfile":
        if not get("sec", f["cid"]): raise NotFound()
        db.table("files").insert({"section_id": f["cid"], "name": f["name"], "url": f["url"],
                                  "sort_order": next_order("fil", f["cid"])}).execute()
    elif k == "edit":
        if not get(f["t"], f["id"]): raise NotFound()
        val = f["value"]
        if f["field"] == "code" and val == "-": val = None
        res = db.table(TBL[f["t"]]).update({f["field"]: val}).eq("id", f["id"]).execute()
        if not res.data: raise NotFound()


# ================= أدوات العرض =================
def is_admin(uid): return uid in ADMINS


def norm(s):
    s = re.sub(r"[\u064B-\u0652\u0640]", "", s or "")
    s = re.sub("[أإآ]", "ا", s).replace("ة", "ه").replace("ى", "ي")
    return re.sub(r"\s+", "", s).lower()


def label(s):
    return f"{s['name']} ({s['code']})" if s.get("code") else s["name"]


def paginate(items, page, prefix):
    pages = max(1, -(-len(items) // PAGE))
    page = min(max(page, 0), pages - 1)
    chunk = items[page * PAGE:(page + 1) * PAGE]
    nav = []
    if page > 0: nav.append(B("◀️ السابق", callback_data=f"{prefix}:{page-1}"))
    if page < pages - 1: nav.append(B("التالي ▶️", callback_data=f"{prefix}:{page+1}"))
    return chunk, ([nav] if nav else [])


async def show(u, text, rows):
    kb = M(rows)
    q = u.callback_query
    if q:
        try: await q.edit_message_text(text, reply_markup=kb)
        except Exception as e:
            if "not modified" not in str(e).lower(): log.warning("edit failed: %s", e)
    else:
        await u.effective_message.reply_text(text, reply_markup=kb)


# ================= واجهة الطالب =================
def home_rows(admin):
    r = [[B("📚 تصفح المقررات", callback_data="sl:0")],
         [B("🔍 البحث عن مادة", callback_data="search")],
         [B("ℹ️ طريقة الاستخدام", callback_data="how")],
         [B("🆘 الدعم والمساعدة", callback_data="support")]]
    if admin: r.append([B("🛠 لوحة الإدارة", callback_data="adm")])
    return r


async def subjects_screen(u, page=0):
    items = await run(lst, "sub")
    if not items:
        return await show(u, "لا توجد مواد مضافة حالياً.", [HOME])
    chunk, nav = paginate(items, page, "sl")
    rows = [[B(label(s), callback_data=f"s:{s['id']}")] for s in chunk] + nav
    await show(u, "📚 اختر المادة:", rows + [[B("🔍 بحث", callback_data="search")], HOME])


async def categories_screen(u, page=0):
    cats = await run(lst, "cat")
    counts = await run(cat_counts)
    if not cats and not counts.get(0):
        return await show(u, "لا توجد تصنيفات مضافة حالياً.", [HOME])
    chunk, nav = paginate(cats, page, "sl")
    rows = [[B(f"{c['name']} ({counts.get(c['id'], 0)})", callback_data=f"ct:{c['id']}:0")] for c in chunk]
    if counts.get(0):
        rows.append([B(f"📦 مقررات غير مصنفة ({counts[0]})", callback_data="ct:0:0")])
    await show(u, "📚 تصفح المقررات\nاختر التصنيف:", rows + nav + [[B("🔍 بحث", callback_data="search")], HOME])


async def category_subjects_screen(u, cid, page=0):
    back = [B("🔙 التصنيفات", callback_data="sl:0")]
    if cid:
        c = await run(get, "cat", cid)
        if not c or c["hidden"]:
            return await show(u, "التصنيف غير متاح.", [back, HOME])
        title = c["name"]
    else:
        title = "مقررات غير مصنفة"
    items = await run(lst_subs, cid or None)
    if not items:
        return await show(u, f"🗂 {title}\n\nلا توجد مقررات في هذا التصنيف حتى الآن.", [back, HOME])
    chunk, nav = paginate(items, page, f"ct:{cid}")
    rows = [[B(label(x), callback_data=f"s:{x['id']}")] for x in chunk] + nav
    await show(u, f"🗂 {title}\nاختر المقرر:", rows + [[B("🔍 بحث", callback_data="search")], back, HOME])


async def sections_screen(u, sid):
    s = await run(get, "sub", sid)
    if not s or not await run(sub_ok, s):
        return await show(u, "المادة غير متاحة.", [[B("🔙 رجوع", callback_data="sl:0")], HOME])
    crumbs = [B("🔙 المقررات", callback_data=f"ct:{s.get('category_id') or 0}:0"),
              B("🗂 التصنيفات", callback_data="sl:0")]
    secs = await run(lst, "sec", sid)
    if not secs:
        return await show(u, "لا توجد أقسام لهذه المادة بعد.", [crumbs, HOME])
    counts = await run(section_counts, [x["id"] for x in secs])
    rows = [[B(f"{x['name']} ({counts.get(x['id'], 0)})", callback_data=f"c:{x['id']}:0")] for x in secs]
    await show(u, f"📘 {label(s)}\nاختر القسم:", rows + [crumbs, HOME])


async def files_screen(u, cid, page=0):
    sec = await run(get, "sec", cid)
    sub = await run(get, "sub", sec["subject_id"]) if sec else None
    if not sec or sec["hidden"] or not sub or not await run(sub_ok, sub):
        return await show(u, "القسم غير متاح.", [HOME])
    back = [B("🔙 رجوع للأقسام", callback_data=f"s:{sub['id']}")]
    crumbs = [B("📚 المقررات", callback_data=f"ct:{sub.get('category_id') or 0}:0"),
              B("🗂 التصنيفات", callback_data="sl:0")]
    files = await run(lst, "fil", cid)
    head = f"{sub['name']} › {sec['name']}"
    if not files:
        return await show(u, f"{head}\n\nلا توجد ملفات في هذا القسم حتى الآن.", [back, crumbs, HOME])
    chunk, nav = paginate(files, page, f"c:{cid}")
    rows = [[B(f["name"], url=f["url"])] for f in chunk] + nav + [back, crumbs, HOME]
    await show(u, f"{head}\nاضغط على الملف لفتح المنشور:", rows)


async def latest_screen(u):
    d = await run(latest_files)
    rows = []
    for f in d:
        sec = f.get("sections") or {}
        sub = sec.get("subjects") or {}
        if sec.get("hidden") or sub.get("hidden"): continue
        rows.append([B(f"{sub.get('name','')} › {sec.get('name','')} › {f['name']}"[:60], url=f["url"])])
        if len(rows) == 10: break
    if not rows:
        return await show(u, "لا توجد إضافات حتى الآن.", [HOME])
    lu = await run(last_update)
    await show(u, f"🆕 أحدث الإضافات\nآخر تحديث للمكتبة: {lu}", rows + [HOME])


async def do_search(u, text):
    q = norm(text)
    subs = await run(lst, "sub")
    cmap = {c["id"]: c for c in await run(lst, "cat", None, True)}
    subs = [s for s in subs if not (s.get("category_id") and cmap.get(s["category_id"], {}).get("hidden"))]
    res = [s for s in subs if q and (q in norm(s["name"]) or q in norm(s.get("code")))]
    again = [B("🔍 بحث جديد", callback_data="search")]
    if not res:
        return await show(u, "لم يتم العثور على نتائج. جرّب كلمة أخرى.", [again, HOME])
    lines = []
    for s in res[:10]:
        c = cmap.get(s.get("category_id"))
        lines.append(f"• {s['name']}" + (f" — الرمز: {s['code']}" if s.get("code") else "")
                     + f"\n   🗂 التصنيف: {c['name'] if c else 'غير مصنف'}")
    rows = [[B(label(s), callback_data=f"s:{s['id']}")] for s in res[:10]]
    await show(u, "🔍 نتائج البحث:\n\n" + "\n".join(lines), rows + [again, HOME])


# ================= واجهة المشرف =================
async def admin_panel(u):
    await show(u, "🛠 لوحة الإدارة", [
        [B("🗂 إدارة التصنيفات", callback_data="cats:0")],
        [B("➕ إضافة مادة", callback_data="addsub"), B("📚 إدارة المواد", callback_data="asl:0")],
        [B("➕ إضافة قسم", callback_data="addsec"), B("📂 إدارة الأقسام", callback_data="secs")],
        [B("➕ إضافة ملف أو رابط", callback_data="addfile"), B("🗂️ إدارة الملفات", callback_data="files")],
        [B("🆕 أحدث الإضافات", callback_data="latest"), B("📊 الإحصائيات", callback_data="stats")],
        [B("👁 واجهة الطالب", callback_data="home")]])


async def pick_subject(u, prefix, page=0):
    subs = await run(lst, "sub", None, True)
    if not subs:
        return await show(u, "لا توجد مواد. أضف مادة أولاً.", [BACK_ADM])
    chunk, nav = paginate(subs, page, f"pk:{prefix}")
    rows = [[B(("🙈 " if s["hidden"] else "") + label(s), callback_data=f"{prefix}:{s['id']}" + (":0" if prefix == "ps" else ""))] for s in chunk]
    await show(u, PICK_TITLES[prefix], rows + nav + [BACK_ADM])


async def pick_section(u, sid, prefix, page=0):
    secs = await run(lst, "sec", sid, True)
    back = [B("🔙 رجوع", callback_data="addfile" if prefix == "ag" else "files")]
    if not secs:
        return await show(u, "لا توجد أقسام لهذه المادة.", [back])
    chunk, nav = paginate(secs, page, f"pq:{prefix}:{sid}")
    rows = [[B(("🙈 " if x["hidden"] else "") + x["name"], callback_data=f"{prefix}:{x['id']}" + (":0" if prefix == "pg" else ""))] for x in chunk]
    await show(u, "اختر القسم:", rows + nav + [back])


def back_cb(t, r):
    if t == "cat": return "cats:0"
    if t == "sub": return f"cs:{r.get('category_id') or 0}:0"
    if t == "sec": return f"ps:{r['subject_id']}:0"
    return f"pg:{r['section_id']}:0"


async def manage(u, t, i):
    r = await run(get, t, i)
    if not r:
        return await show(u, "العنصر غير موجود.", [BACK_ADM])
    info = r["name"]
    if t == "sub" and r.get("code"): info += f"\nالرمز: {r['code']}"
    if t == "sub":
        c = await run(get, "cat", r["category_id"]) if r.get("category_id") else None
        info += "\nالتصنيف: " + (c["name"] if c else "غير مصنف")
    if t == "cat":
        n = await run(cat_subject_count, r["id"])
        info += f"\nعدد المقررات: {n}"
    if t == "fil": info += f"\nالرابط: {r['url']}"
    info += "\nالحالة: " + ("🙈 مخفي" if r["hidden"] else "👁 ظاهر")
    rows = [[B("✏️ تعديل الاسم", callback_data=f"e:{t}:{i}:name")]]
    if t == "sub": rows.append([B("✏️ تعديل الرمز", callback_data=f"e:{t}:{i}:code")])
    if t == "sub": rows.append([B("🗂 تغيير التصنيف", callback_data=f"mc:{i}")])
    if t == "cat": rows.append([B("📚 مقررات التصنيف", callback_data=f"cs:{i}:0")])
    if t == "fil": rows.append([B("✏️ تعديل الرابط", callback_data=f"e:{t}:{i}:url")])
    if t == "sec": rows.append([B("🗂️ ملفات القسم", callback_data=f"pg:{i}:0")])
    rows += [[B("👁 إظهار" if r["hidden"] else "🙈 إخفاء", callback_data=f"tg:{t}:{i}")],
             [B("⬆️ أعلى", callback_data=f"mv:{t}:{i}:u"), B("⬇️ أسفل", callback_data=f"mv:{t}:{i}:d")],
             [B("🗑 حذف", callback_data=f"dl:{t}:{i}")],
             [B("🔙 رجوع", callback_data=back_cb(t, r))]]
    await show(u, info, rows)


async def preview(u, f):
    k = f["kind"]
    if k == "addsub":
        cn = "غير مصنف"
        if f.get("cat"):
            c = await run(get, "cat", f["cat"])
            if c: cn = c["name"]
        txt = f"📋 معاينة المادة:\nالاسم: {f['name']}\nالرمز: {f.get('code') or '—'}\nالتصنيف: {cn}"
    elif k == "addcat":
        txt = f"📋 معاينة التصنيف:\nالاسم: {f['name']}"
    elif k == "addsec":
        txt = f"📋 معاينة القسم:\nالاسم: {f['name']}"
    elif k == "addfile":
        txt = f"📋 معاينة الملف:\nالاسم: {f['name']}\nالرابط: {f['url']}"
        if "/c/" in f["url"]:
            txt += "\n⚠️ رابط قناة خاصة: يفتح فقط للأعضاء المنضمين للقناة."
    else:
        txt = f"📋 القيمة الجديدة:\n{f['value']}"
    await show(u, txt + "\n\nهل تريد الحفظ؟",
               [[B("✅ تأكيد", callback_data="ok"), B("❌ إلغاء", callback_data="adm")]])


async def ask_cat(u, f):
    cats = await run(lst, "cat", None, True)
    rows = [[B(("🙈 " if x["hidden"] else "") + x["name"], callback_data=f"fc:{x['id']}")] for x in cats]
    rows.append([B("📦 بدون تصنيف", callback_data="fc:0")])
    await show(u, "🗂 اختر تصنيف المقرر:", rows + [CANCEL])


async def after_code(u, f):
    if f.get("precat"):                          # أُضيف المقرر من داخل تصنيف محدد
        f["step"] = "confirm"
        return await preview(u, f)
    f["step"] = "cat"
    await ask_cat(u, f)


async def cat_not_empty(u, cid):
    n = await run(cat_subject_count, cid)
    await show(u, f"⚠️ لا يمكن حذف التصنيف لأنه يحتوي على {n} مقرر.\nانقل المقررات إلى تصنيف آخر أولاً ثم أعد المحاولة.",
               [[B("📚 عرض مقررات التصنيف", callback_data=f"cs:{cid}:0")],
                [B("🔙 رجوع", callback_data=f"m:cat:{cid}")]])


async def confirm(u, c):
    f = c.user_data.get("flow")
    if not f or f.get("step") != "confirm":
        return                                  # منع التكرار عند الضغط المتكرر
    f["step"] = "saving"
    try:
        await run(save_flow, f)
    except NotFound:
        c.user_data.pop("flow", None)
        return await show(u, "⚠️ العنصر المطلوب لم يعد موجوداً (ربما حُذف). لم يتم الحفظ.", [BACK_ADM])
    except Exception as e:
        log.exception("save failed")
        dup = "23505" in str(e) or "duplicate" in str(e).lower()
        if dup and (f["kind"] == "addcat" or (f["kind"] == "edit" and f.get("t") == "cat")):
            f["step"] = "name" if f["kind"] == "addcat" else "value"
            return await show(u, "⚠️ يوجد تصنيف بهذا الاسم مسبقاً. أرسل اسماً آخر:", [CANCEL])
        if "23505" in str(e) or "duplicate" in str(e).lower():
            f["step"] = "url" if f["kind"] == "addfile" else "value"
            return await show(u, "⚠️ هذا الرابط مضاف مسبقاً في هذا القسم. أرسل رابطاً آخر:", [CANCEL])
        f["step"] = "confirm"                   # نُبقي البيانات لإعادة المحاولة
        return await show(u, "⚠️ تعذر الحفظ ولم يتم تنفيذ العملية. البيانات محفوظة مؤقتاً، حاول مرة أخرى.",
                          [[B("🔁 إعادة المحاولة", callback_data="ok")], CANCEL])
    c.user_data.pop("flow", None)
    await show(u, "✅ تم الحفظ بنجاح.", [BACK_ADM])


# ================= الاشتراك الإجباري =================
def sub_rows():
    return [[B("📢 الاشتراك في القناة", url=CHANNEL_URL)],
            [B("✅ تحققت من الاشتراك", callback_data=CHECK_CB)]]


async def is_subscribed(bot, uid):
    """True إن كان المستخدم عضواً في القناة، False إن لم يكن. أي خطأ من تيليجرام يُرفع كاستثناء (لا يُسمح بالتجاوز)."""
    m = await bot.get_chat_member(chat_id=REQUIRED_CHANNEL, user_id=uid)
    if m.status in ("creator", "administrator", "member"):
        return True
    if m.status == "restricted":
        return getattr(m, "is_member", False) is True
    return False


async def sub_gate(u, c):
    """يُرجع True إذا يُسمح للمستخدم بالمتابعة؛ وإلا يعرض رسالة الاشتراك ويُرجع False."""
    user = u.effective_user
    if user is None: return False
    if is_admin(user.id): return True            # المشرفون مستثنون من الشرط
    try:
        ok = await is_subscribed(c.bot, user.id)
    except Exception:
        log.exception("subscription check failed for user %s", user.id)
        await show(u, SUB_ERROR_TEXT, sub_rows())
        return False                             # عند الخطأ لا نسمح بالتجاوز
    if not ok:
        await show(u, SUB_TEXT, sub_rows())
        return False
    return True


async def on_check(u, c):
    """زر «تحققت من الاشتراك»: يعمل دائماً حتى لو لم يكن الطالب مشتركاً بعد."""
    q = u.callback_query
    uid = q.from_user.id
    admin = is_admin(uid)
    ok = True
    if not admin:
        try:
            ok = await is_subscribed(c.bot, uid)
        except Exception:
            log.exception("subscription re-check failed for user %s", uid)
            try: await q.answer(SUB_ERROR_ALERT, show_alert=True)
            except Exception: pass
            return await show(u, SUB_ERROR_TEXT, sub_rows())
    if not ok:
        try: await q.answer(SUB_NOT_FOUND_ALERT, show_alert=True)
        except Exception: pass
        return await show(u, SUB_TEXT, sub_rows())
    try: await q.answer()
    except Exception: pass
    c.user_data.clear()
    if admin:
        return await admin_panel(u)
    await show(u, WELCOME, home_rows(False))     # الواجهة الرئيسية مباشرة دون إعادة /start


# ================= المعالجات =================
async def start(u: Update, c: ContextTypes.DEFAULT_TYPE):
    c.user_data.clear()
    if is_admin(u.effective_user.id):
        return await admin_panel(u)
    if not await sub_gate(u, c): return
    await show(u, WELCOME, home_rows(False))


async def on_text(u: Update, c: ContextTypes.DEFAULT_TYPE):
    try:
        if not await sub_gate(u, c): return
        t = u.message.text.strip()
        f = c.user_data.get("flow")
        if f and is_admin(u.effective_user.id):
            return await flow_step(u, f, t)
        await do_search(u, t)
    except Exception:
        log.exception("text handler failed")
        await u.effective_message.reply_text("⚠️ حدث خطأ غير متوقع، حاول مرة أخرى.")


async def flow_step(u, f, t):
    k, s = f["kind"], f["step"]
    if s in ("confirm", "saving", "cat"): return
    if k == "addsub" and s == "name":
        f.update(name=t, step="code")
        return await show(u, "أرسل رمز المادة (اختياري):", [[B("⏭ تخطي", callback_data="skip")], CANCEL])
    if k == "addsub" and s == "code":
        if await run(code_exists, t):
            return await show(u, "⚠️ رمز المقرر مستخدم مسبقاً لمقرر آخر. أرسل رمزاً آخر أو تخطَّ:",
                              [[B("⏭ تخطي", callback_data="skip")], CANCEL])
        f["code"] = t
        return await after_code(u, f)
    elif k == "addcat":
        if await run(cat_name_exists, t):
            return await show(u, "⚠️ يوجد تصنيف بهذا الاسم مسبقاً. أرسل اسماً آخر:", [CANCEL])
        f.update(name=t, step="confirm")
    elif k == "addsec" and s == "name":
        f.update(name=t, step="confirm")
    elif k == "addfile" and s == "name":
        f.update(name=t, step="url")
        return await show(u, "أرسل رابط منشور تيليجرام\n(مثل https://t.me/channel/123):", [CANCEL])
    elif k == "addfile" and s == "url":
        if not URL.match(t):
            return await show(u, "⚠️ ليس رابط منشور تيليجرام صالحاً. الشكل المطلوب:\nhttps://t.me/channel/123\nأعد الإرسال:", [CANCEL])
        if await run(url_exists, f["cid"], t):
            return await show(u, "⚠️ هذا الرابط مضاف مسبقاً في هذا القسم. أرسل رابطاً آخر:", [CANCEL])
        f.update(url=t, step="confirm")
    elif k == "edit":
        if f["field"] == "url":
            if not URL.match(t):
                return await show(u, "⚠️ رابط غير صالح. أعد الإرسال:", [CANCEL])
            r = await run(get, "fil", f["id"])
            if r and await run(url_exists, r["section_id"], t, f["id"]):
                return await show(u, "⚠️ الرابط مضاف مسبقاً في هذا القسم. أرسل رابطاً آخر:", [CANCEL])
        if f["t"] == "cat" and f["field"] == "name" and await run(cat_name_exists, t, f["id"]):
            return await show(u, "⚠️ يوجد تصنيف بهذا الاسم مسبقاً. أرسل اسماً آخر:", [CANCEL])
        if f["t"] == "sub" and f["field"] == "code" and t != "-" and await run(code_exists, t, f["id"]):
            return await show(u, "⚠️ رمز المقرر مستخدم مسبقاً لمقرر آخر. أرسل رمزاً آخر:", [CANCEL])
        f.update(value=t, step="confirm")
    await preview(u, f)


async def on_cb(u: Update, c: ContextTypes.DEFAULT_TYPE):
    q = u.callback_query
    if q.data == CHECK_CB:
        try:
            return await on_check(u, c)
        except Exception:
            log.exception("check handler failed")
            return
    try: await q.answer()
    except Exception: pass
    try:
        if not await sub_gate(u, c): return
        await route(u, c)
    except NotFound:
        await show(u, "⚠️ العنصر غير موجود أو حُذف مسبقاً.",
                   [BACK_ADM if is_admin(q.from_user.id) else HOME])
    except Exception:
        log.exception("callback failed: %s", q.data)
        await show(u, "⚠️ حدث خطأ، حاول مرة أخرى.",
                   [BACK_ADM if is_admin(q.from_user.id) else HOME])


async def route(u, c):
    q = u.callback_query
    a = q.data.split(":")
    k = a[0]
    admin = is_admin(q.from_user.id)
    if k in ADMIN_ACTIONS and not admin:
        log.warning("محاولة وصول غير مصرح بها لإجراء إداري %s من المستخدم %s", k, q.from_user.id)
        return                                   # حماية كل أوامر الإدارة بما فيها adm
    ud = c.user_data

    # ----- الطالب -----
    if k == "home":
        ud.clear(); return await show(u, WELCOME, home_rows(admin))
    if k == "sl": return await categories_screen(u, int(a[1]))
    if k == "ct": return await category_subjects_screen(u, int(a[1]), int(a[2]))
    if k == "s": return await sections_screen(u, a[1])
    if k == "c": return await files_screen(u, a[1], int(a[2]))
    if k == "latest":
        if not admin: return                     # الميزة مخفية عن الطلاب (أزرار قديمة)؛ تبقى للمشرف
        return await latest_screen(u)
    if k == "search":
        return await show(u, "🔍 اكتب اسم المادة أو رمزها وأرسله:", [HOME])
    if k == "how":
        return await show(u, "ℹ️ تصفح المواد ثم اختر القسم واضغط على الملف ليفتح منشوره في القناة. "
                             "ويمكنك كتابة اسم المادة أو رمزها في أي وقت للبحث.", [HOME])
    if k == "support":
        return await show(u, "🆘 للدعم والمساعدة تواصل مع الإدارة" + (f": {SUPPORT}" if SUPPORT else "."), [HOME])

    # ----- المشرف -----
    if k == "adm":
        ud.pop("flow", None); return await admin_panel(u)
    if k == "addsub":
        f = {"kind": "addsub", "step": "name"}
        if len(a) > 1:                           # إضافة مقرر من داخل تصنيف محدد
            f["cat"] = int(a[1]) or None
            f["precat"] = True
            if f["cat"] and not await run(get, "cat", f["cat"]): raise NotFound()
        ud["flow"] = f
        return await show(u, "أرسل اسم المادة:", [CANCEL])
    if k == "skip":
        f = ud.get("flow")
        if f and f["kind"] == "addsub" and f["step"] == "code":
            f["code"] = ""; return await after_code(u, f)
        return
    if k == "asl":
        cats = await run(lst, "cat", None, True)
        counts = await run(cat_counts, True)
        rows = [[B(("🙈 " if x["hidden"] else "") + f"{x['name']} ({counts.get(x['id'], 0)})",
                   callback_data=f"cs:{x['id']}:0")] for x in cats]
        rows.append([B(f"📦 غير مصنف ({counts.get(0, 0)})", callback_data="cs:0:0")])
        rows.append([B("📋 كل المقررات", callback_data="asa:0")])
        return await show(u, "📚 إدارة المواد — اختر التصنيف:", rows + [BACK_ADM])
    if k == "asa":
        chunk, nav = paginate(await run(lst, "sub", None, True), int(a[1]), "asa")
        rows = [[B(("🙈 " if s["hidden"] else "") + label(s), callback_data=f"m:sub:{s['id']}")] for s in chunk]
        return await show(u, "📋 كل المقررات:", rows + nav + [[B("🔙 رجوع", callback_data="asl:0")], BACK_ADM])
    if k == "cs":
        cid, page = int(a[1]), int(a[2])
        title = "غير مصنف"
        if cid:
            cat = await run(get, "cat", cid)
            if not cat: raise NotFound()
            title = cat["name"]
        chunk, nav = paginate(await run(lst_subs, cid or None, True), page, f"cs:{cid}")
        rows = [[B(("🙈 " if s["hidden"] else "") + label(s), callback_data=f"m:sub:{s['id']}")] for s in chunk]
        rows.append([B("➕ إضافة مقرر هنا", callback_data=f"addsub:{cid}")])
        head = f"📚 مقررات التصنيف: {title}" + ("" if chunk else "\nلا توجد مقررات في هذا التصنيف.")
        return await show(u, head, rows + nav + [[B("🔙 رجوع", callback_data="asl:0")], BACK_ADM])
    if k == "cats":
        cats = await run(lst, "cat", None, True)
        counts = await run(cat_counts, True)
        chunk, nav = paginate(cats, int(a[1]) if len(a) > 1 else 0, "cats")
        rows = [[B(("🙈 " if x["hidden"] else "") + f"{x['name']} ({counts.get(x['id'], 0)})",
                   callback_data=f"m:cat:{x['id']}")] for x in chunk]
        rows.append([B("➕ إضافة تصنيف", callback_data="addcat")])
        return await show(u, "🗂 إدارة التصنيفات:", rows + nav + [BACK_ADM])
    if k == "addcat":
        ud["flow"] = {"kind": "addcat", "step": "name"}
        return await show(u, "أرسل اسم التصنيف:", [CANCEL])
    if k == "mc":
        sub = await run(get, "sub", a[1])
        if not sub: raise NotFound()
        cats = await run(lst, "cat", None, True)
        rows = [[B(("🙈 " if x["hidden"] else "") + x["name"] + (" ✅" if x["id"] == sub.get("category_id") else ""),
                   callback_data=f"mk:{sub['id']}:{x['id']}")] for x in cats]
        rows.append([B("📦 بدون تصنيف", callback_data=f"mk:{sub['id']}:0")])
        rows.append([B("🔙 رجوع", callback_data=f"m:sub:{sub['id']}")])
        return await show(u, f"🗂 اختر التصنيف الجديد للمقرر:\n{label(sub)}", rows)
    if k == "mk":
        await run(set_category, a[1], a[2]); return await manage(u, "sub", a[1])
    if k == "fc":
        f = ud.get("flow")
        if f and f["kind"] == "addsub" and f["step"] == "cat":
            cid = int(a[1])
            if cid and not await run(get, "cat", cid): raise NotFound()
            f.update(cat=cid or None, step="confirm")
            return await preview(u, f)
        return
    if k == "addsec": return await pick_subject(u, "as")
    if k == "secs": return await pick_subject(u, "ps")
    if k == "addfile": return await pick_subject(u, "af")
    if k == "files": return await pick_subject(u, "pf")
    if k == "pk": return await pick_subject(u, a[1], int(a[2]))
    if k == "pq": return await pick_section(u, a[2], a[1], int(a[3]))
    if k == "as":
        ud["flow"] = {"kind": "addsec", "step": "name", "sid": int(a[1])}
        return await show(u, "أرسل اسم القسم:", [CANCEL])
    if k == "ps":
        sid, page = a[1], int(a[2])
        chunk, nav = paginate(await run(lst, "sec", sid, True), page, f"ps:{sid}")
        rows = [[B(("🙈 " if x["hidden"] else "") + x["name"], callback_data=f"m:sec:{x['id']}")] for x in chunk]
        return await show(u, "📂 أقسام المادة:", rows + nav + [[B("🔙 رجوع", callback_data="secs")]])
    if k == "af": return await pick_section(u, a[1], "ag")
    if k == "pf": return await pick_section(u, a[1], "pg")
    if k == "ag":
        ud["flow"] = {"kind": "addfile", "step": "name", "cid": int(a[1])}
        return await show(u, "أرسل اسم الملف:", [CANCEL])
    if k == "pg":
        cid, page = a[1], int(a[2])
        sec = await run(get, "sec", cid)
        chunk, nav = paginate(await run(lst, "fil", cid, True), page, f"pg:{cid}")
        rows = [[B(("🙈 " if x["hidden"] else "") + x["name"], callback_data=f"m:fil:{x['id']}")] for x in chunk]
        back = [B("🔙 رجوع", callback_data=f"pf:{sec['subject_id']}" if sec else "files")]
        return await show(u, "🗂️ ملفات القسم:", rows + nav + [back])
    if k == "m": return await manage(u, a[1], a[2])
    if k == "e":
        if not await run(get, a[1], a[2]): raise NotFound()
        ud["flow"] = {"kind": "edit", "step": "value", "t": a[1], "id": int(a[2]), "field": a[3]}
        hint = " (أرسل - لحذف الرمز)" if a[3] == "code" else ""
        return await show(u, f"أرسل القيمة الجديدة{hint}:", [CANCEL])
    if k == "tg":
        await run(toggle, a[1], a[2]); return await manage(u, a[1], a[2])
    if k == "mv":
        await run(move, a[1], a[2], a[3]); return await manage(u, a[1], a[2])
    if k == "dl":
        if not await run(get, a[1], a[2]): raise NotFound()
        if a[1] == "cat" and await run(cat_subject_count, a[2]):
            return await cat_not_empty(u, a[2])
        ns, nf = await run(dependents, a[1], a[2])
        extra = ""
        if a[1] == "sub": extra = f"\nسيُحذف معها {ns} قسم و{nf} ملف/رابط."
        if a[1] == "sec": extra = f"\nسيُحذف معه {nf} ملف/رابط."
        return await show(u, "⚠️ هل أنت متأكد من الحذف؟ لا يمكن التراجع." + extra,
                          [[B("✅ نعم، احذف", callback_data=f"dly:{a[1]}:{a[2]}"),
                            B("❌ لا", callback_data=f"m:{a[1]}:{a[2]}")]])
    if k == "dly":
        try:
            r = await run(delete_row, a[1], a[2])
        except CatNotEmpty:
            return await cat_not_empty(u, a[2])
        dest = back_cb(a[1], r) if r else "adm"
        return await show(u, "🗑 تم الحذف.", [[B("🔙 رجوع", callback_data=dest)]])
    if k == "ok": return await confirm(u, c)
    if k == "stats":
        ns, nc, nf = await run(cnt, "sub"), await run(cnt, "sec"), await run(cnt, "fil")
        lu = await run(last_update)
        return await show(u, f"📊 إحصائيات المكتبة\nالمواد: {ns}\nالأقسام: {nc}\n"
                             f"الملفات والروابط: {nf}\nآخر تحديث: {lu or '—'}", [BACK_ADM])


async def on_error(u, c):
    log.error("unhandled error", exc_info=c.error)


class HealthHandler(BaseHTTPRequestHandler):
    """خادم فحص بسيط لخدمة Render؛ لا يغير اتصال البوت بتيليجرام."""

    def do_GET(self):
        if self.path == "/health":
            body = b"OK"
            self.send_response(200)
        else:
            body = b"Not Found"
            self.send_response(404)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass  # منع رسائل فحص Render المتكررة من إغراق سجل البوت


def start_health_server():
    port = int(os.environ.get("PORT", "10000"))
    server = ThreadingHTTPServer(("0.0.0.0", port), HealthHandler)
    thread = threading.Thread(target=server.serve_forever, name="health-server", daemon=True)
    thread.start()
    log.info("خادم فحص HTTP يعمل على 0.0.0.0:%d (المسار /health).", port)
    return server, thread


def main():
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler(["start", "admin"], start))
    app.add_handler(CallbackQueryHandler(on_cb))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.add_error_handler(on_error)

    health_server, health_thread = start_health_server()
    try:
        app.run_polling()
    finally:
        # يعمل run_polling على إيقاف البوت عند إشارات الإنهاء، ثم نغلق خادم HTTP بانتظام.
        health_server.shutdown()
        health_server.server_close()
        health_thread.join()
        log.info("تم إغلاق خادم فحص HTTP.")


if __name__ == "__main__":
    main()
