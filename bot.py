"""
Ibdaa UT Library — بوت تيليجرام لمكتبة الطالب (جامعة تبوك)

الهيكل: التصنيفات → المواد → الأقسام → الملفات (روابط منشورات تيليجرام)
قاعدة البيانات: Supabase (الجداول: categories, subjects, sections, files) — انظر schema.sql

متغيرات البيئة:
  BOT_TOKEN             (مطلوب)  توكن البوت من BotFather
  SUPABASE_URL          (مطلوب)  مثل https://xxxx.supabase.co
  SUPABASE_SERVICE_KEY  (مطلوب)  مفتاح service_role السري
  ADMIN_IDS             (مطلوب لتفعيل لوحة الإدارة) أرقام المشرفين مفصولة بفاصلة
  SUPPORT_USERNAME      (اختياري) مثل @username
  REQUIRED_CHANNEL      (اختياري) قناة الاشتراك الإجباري، الافتراضي @TU_Tabuk
  PORT                  (اختياري) منفذ خادم الفحص، الافتراضي 10000 (Render يضبطه تلقائياً)
"""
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
SUPPORT = os.environ.get("SUPPORT_USERNAME", "").strip()
db = create_client(need("SUPABASE_URL"), need("SUPABASE_SERVICE_KEY"))

# ----- ثوابت -----
PAGE = 8
MAX_NAME, MAX_FILE_NAME, MAX_CODE = 120, 200, 50          # تطابق قيود schema.sql
TBL = {"cat": "categories", "sub": "subjects", "sec": "sections", "fil": "files"}
PARENT = {"sub": "category_id", "sec": "subject_id", "fil": "section_id"}
EDITABLE = {"cat": {"name"}, "sub": {"name", "code"}, "sec": {"name"}, "fil": {"name", "url"}}
KIND_AR = {"cat": "التصنيف", "sub": "المادة", "sec": "القسم", "fil": "الملف"}
# رابط منشور تيليجرام: t.me/قناة/رقم أو t.me/c/معرف/رقم
URL = re.compile(r"^https://(t\.me|telegram\.me)/(c/\d+|[A-Za-z0-9_]{4,})/\d+(/\d+)?(\?\S*)?$")

STUDENT_ACTIONS = {"home", "sl", "ct", "s", "c", "search", "how", "support"}
ADMIN_ACTIONS = {"adm", "cats", "addcat", "asl", "cs", "addsub", "ps", "addsec", "pg", "addfile",
                 "m", "e", "tg", "mv", "dl", "dly", "mc", "mk", "ok", "skip", "latest", "stats",
                 "fsq", "fsr"}

HOME = [B("🏠 الرئيسية", callback_data="home")]
BACK_ADM = [B("🔙 لوحة الإدارة", callback_data="adm")]
WELCOME = ("مرحباً بك في إبداء | مكتبة الطالب 🎓\n"
           "منصتك للوصول إلى الملخصات والكتب والتجميعات الدراسية لطلاب جامعة تبوك.")

# ----- الاشتراك الإجباري -----
REQUIRED_CHANNEL = os.environ.get("REQUIRED_CHANNEL", "").strip() or "@TU_Tabuk"
if not REQUIRED_CHANNEL.startswith("@"):
    REQUIRED_CHANNEL = "@" + REQUIRED_CHANNEL
CHANNEL_URL = f"https://t.me/{REQUIRED_CHANNEL[1:]}"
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


class NotFound(Exception):
    """العنصر المطلوب لم يعد موجوداً في قاعدة البيانات."""


class CatNotEmpty(Exception):
    """التصنيف يحتوي على مقررات ولا يمكن حذفه قبل نقلها."""


def pg_code(e):
    c = getattr(e, "code", None)
    if c: return str(c)
    m = re.search(r"\b(23\d{3})\b", str(e))
    return m.group(1) if m else ""


def is_dup(e): return pg_code(e) == "23505"      # unique_violation
def is_fk(e): return pg_code(e) == "23503"       # foreign_key_violation


# ================= طبقة البيانات (متزامنة، تُستدعى عبر run) =================
def fetch_all(build):
    """جلب كل الصفوف على دفعات (حد PostgREST الافتراضي 1000 صف لكل طلب)."""
    out, start = [], 0
    while True:
        chunk = build().range(start, start + 999).execute().data
        out += chunk
        if len(chunk) < 1000:
            return out
        start += 1000


def get(t, i):
    cols = "*, categories(id,name,hidden)" if t == "sub" else "*"
    d = db.table(TBL[t]).select(cols).eq("id", int(i)).limit(1).execute().data
    return d[0] if d else None


def lst(t, parent=None, admin=False):
    """قائمة عناصر مرتبة. parent: معرّف الأب (تصنيف/مادة/قسم). admin=True يشمل المخفي."""
    q = db.table(TBL[t]).select("*")
    if t in PARENT and parent is not None:
        q = q.eq(PARENT[t], int(parent))
    if not admin:
        q = q.eq("hidden", False)
    return q.order("sort_order").order("id").execute().data


def cat_of(s):
    c = s.get("categories")
    if isinstance(c, list): c = c[0] if c else None
    return c


def sub_ok(s):
    """هل المقرر ظاهر للطالب؟ (غير مخفي وتصنيفه غير مخفي)."""
    if not s or s["hidden"]: return False
    c = cat_of(s)
    return bool(c) and not c["hidden"]


def all_subjects(admin=False):
    def build():
        q = db.table("subjects").select("*, categories(id,name,hidden)")
        if not admin: q = q.eq("hidden", False)
        return q.order("id")
    rows = fetch_all(build)
    return rows if admin else [s for s in rows if sub_ok(s)]


def cat_counts(admin=False):
    """عدد المقررات لكل تصنيف."""
    def build():
        q = db.table("subjects").select("id,category_id")
        if not admin: q = q.eq("hidden", False)
        return q.order("id")
    out = {}
    for r in fetch_all(build):
        out[r["category_id"]] = out.get(r["category_id"], 0) + 1
    return out


def section_counts(ids):
    if not ids: return {}
    def build():
        return (db.table("files").select("id,section_id").eq("hidden", False)
                .in_("section_id", ids).order("id"))
    out = {}
    for r in fetch_all(build):
        out[r["section_id"]] = out.get(r["section_id"], 0) + 1
    return out


def cnt(t):
    return db.table(TBL[t]).select("id", count="exact").limit(1).execute().count


def latest_files():
    rows = (db.table("files")
            .select("name,url,created_at,sections(name,hidden,subjects(name,hidden,categories(hidden)))")
            .eq("hidden", False).order("created_at", desc=True).limit(60).execute().data)
    out = []
    for f in rows:
        sec = f.get("sections") or {}
        sub = sec.get("subjects") or {}
        cat = sub.get("categories") or {}
        if sec.get("hidden") or sub.get("hidden") or cat.get("hidden"): continue
        out.append(f)
    return out


def last_update():
    d = db.table("files").select("created_at").order("created_at", desc=True).limit(1).execute().data
    return d[0]["created_at"][:10] if d else None


def exists(t, field, value, scope=None, exclude=None):
    """هل توجد قيمة مكررة؟ scope=(عمود، قيمة) لحصر البحث داخل أب معيّن."""
    q = db.table(TBL[t]).select("id").eq(field, value)
    if scope: q = q.eq(scope[0], scope[1])
    if exclude: q = q.neq("id", int(exclude))
    return bool(q.limit(1).execute().data)


def dependents(t, i):
    """(عدد الأقسام/المقررات التابعة، عدد الملفات) — لرسالة تأكيد الحذف."""
    i = int(i)
    if t == "cat":
        return cat_subject_count(i), 0
    if t == "sub":
        ids = [s["id"] for s in db.table("sections").select("id").eq("subject_id", i).execute().data]
        n = db.table("files").select("id", count="exact").in_("section_id", ids).limit(1).execute().count if ids else 0
        return len(ids), n
    if t == "sec":
        return 0, db.table("files").select("id", count="exact").eq("section_id", i).limit(1).execute().count
    return 0, 0


def cat_subject_count(cid):
    return db.table("subjects").select("id", count="exact").eq("category_id", int(cid)).limit(1).execute().count


def toggle(t, i):
    r = get(t, i)
    if not r: raise NotFound()
    res = db.table(TBL[t]).update({"hidden": not r["hidden"]}).eq("id", r["id"]).execute()
    if not res.data: raise NotFound()


def move(t, i, d):
    """تحريك عنصر خطوة لأعلى/لأسفل بين أشقائه، وإعادة ترقيم ما تغيّر فقط."""
    r = get(t, i)
    if not r: raise NotFound()
    items = lst(t, r[PARENT[t]] if t in PARENT else None, True)
    ids = [s["id"] for s in items]
    j = ids.index(int(i))
    n = j - 1 if d == "u" else j + 1
    if not 0 <= n < len(ids): return
    ids[j], ids[n] = ids[n], ids[j]
    old = {s["id"]: s["sort_order"] for s in items}
    for pos, x in enumerate(ids, 1):
        if old[x] != pos:
            db.table(TBL[t]).update({"sort_order": pos}).eq("id", x).execute()


def delete_row(t, i):
    r = get(t, i)
    if not r: raise NotFound()
    if t == "cat" and cat_subject_count(r["id"]): raise CatNotEmpty()
    try:
        res = db.table(TBL[t]).delete().eq("id", r["id"]).execute()   # التوابع تُحذف عبر ON DELETE CASCADE
    except Exception as e:
        if t == "cat" and is_fk(e): raise CatNotEmpty()
        raise
    if not res.data: raise RuntimeError("لم يتم حذف أي صف")
    return r


def set_category(sid, cid):
    """نقل مادة إلى تصنيف آخر (يضعها مشغّل قاعدة البيانات في آخر قائمة التصنيف الجديد)."""
    s = get("sub", sid)
    if not s: raise NotFound()
    if not get("cat", cid): raise NotFound()
    if s["category_id"] == int(cid): return
    try:
        res = db.table("subjects").update({"category_id": int(cid)}).eq("id", s["id"]).execute()
    except Exception as e:
        if is_fk(e): raise NotFound()
        raise
    if not res.data: raise NotFound()


def save_flow(f):
    """يحفظ العملية المؤكدة. يُرجع نصاً إضافياً اختيارياً يُعرض للمشرف."""
    k = f["kind"]
    if k == "addcat":
        db.table("categories").insert({"name": f["name"]}).execute()
    elif k == "addsub":
        if not get("cat", f["cat"]): raise NotFound()
        r = db.table("subjects").insert({"category_id": f["cat"], "name": f["name"],
                                         "code": f.get("code")}).execute().data[0]
        # الأقسام الافتراضية تُنشأ تلقائياً بمشغّل قاعدة البيانات (create_default_sections)
        secs = lst("sec", r["id"], True)
        return "الأقسام المنشأة تلقائياً: " + "، ".join(s["name"] for s in secs)
    elif k == "addsec":
        if not get("sub", f["sid"]): raise NotFound()
        db.table("sections").insert({"subject_id": f["sid"], "name": f["name"]}).execute()
    elif k == "addfile":
        if not get("sec", f["cid"]): raise NotFound()
        db.table("files").insert({"section_id": f["cid"], "name": f["name"], "url": f["url"]}).execute()
    elif k == "edit":
        if f["field"] not in EDITABLE.get(f["t"], ()): raise ValueError("حقل غير قابل للتعديل")
        if not get(f["t"], f["id"]): raise NotFound()
        res = db.table(TBL[f["t"]]).update({f["field"]: f["value"]}).eq("id", f["id"]).execute()
        if not res.data: raise NotFound()
    return None


# ================= أدوات العرض =================
def is_admin(uid): return uid in ADMINS


def norm(s):
    s = re.sub(r"[\u064B-\u0652\u0640]", "", s or "")
    s = re.sub("[أإآ]", "ا", s).replace("ة", "ه").replace("ى", "ي")
    return re.sub(r"\s+", "", s).lower()


def label(s):
    return f"{s['name']} ({s['code']})" if s.get("code") else s["name"]


def hid(x): return "🙈 " if x.get("hidden") else ""


def paginate(items, page, prefix, suffix=""):
    pages = max(1, -(-len(items) // PAGE))
    page = min(max(page, 0), pages - 1)
    chunk = items[page * PAGE:(page + 1) * PAGE]
    nav = []
    if page > 0: nav.append(B("◀️ السابق", callback_data=f"{prefix}:{page-1}{suffix}"))
    if page < pages - 1: nav.append(B("التالي ▶️", callback_data=f"{prefix}:{page+1}{suffix}"))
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


async def categories_screen(u, page=0):
    cats = await run(lst, "cat")
    if not cats:
        return await show(u, "لا توجد تصنيفات مضافة حالياً.", [HOME])
    counts = await run(cat_counts)
    chunk, nav = paginate(cats, page, "sl")
    rows = [[B(f"{c['name']} ({counts.get(c['id'], 0)})", callback_data=f"ct:{c['id']}:0")] for c in chunk]
    await show(u, "📚 تصفح المقررات\nاختر التصنيف:", rows + nav + [[B("🔍 بحث", callback_data="search")], HOME])


async def category_subjects_screen(u, cid, page=0):
    back = [B("🔙 التصنيفات", callback_data="sl:0")]
    c = await run(get, "cat", cid)
    if not c or c["hidden"]:
        return await show(u, "التصنيف غير متاح.", [back, HOME])
    items = await run(lst, "sub", cid)
    if not items:
        return await show(u, f"🗂 {c['name']}\n\nلا توجد مقررات في هذا التصنيف حتى الآن.", [back, HOME])
    chunk, nav = paginate(items, page, f"ct:{cid}")
    rows = [[B(label(x), callback_data=f"s:{x['id']}")] for x in chunk] + nav
    await show(u, f"🗂 {c['name']}\nاختر المقرر:", rows + [[B("🔍 بحث", callback_data="search")], back, HOME])


async def sections_screen(u, sid):
    s = await run(get, "sub", sid)
    if not s or not sub_ok(s):
        return await show(u, "المادة غير متاحة.", [[B("🔙 التصنيفات", callback_data="sl:0")], HOME])
    crumbs = [B("🔙 المقررات", callback_data=f"ct:{s['category_id']}:0"),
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
    if not sec or sec["hidden"] or not sub or not sub_ok(sub):
        return await show(u, "القسم غير متاح.", [HOME])
    back = [B("🔙 رجوع للأقسام", callback_data=f"s:{sub['id']}")]
    crumbs = [B("📚 المقررات", callback_data=f"ct:{sub['category_id']}:0"),
              B("🗂 التصنيفات", callback_data="sl:0")]
    files = await run(lst, "fil", cid)
    head = f"{sub['name']} › {sec['name']}"
    if not files:
        return await show(u, f"{head}\n\nلا توجد ملفات في هذا القسم حتى الآن.", [back, crumbs, HOME])
    chunk, nav = paginate(files, page, f"c:{cid}")
    rows = [[B(f["name"], url=f["url"])] for f in chunk] + nav + [back, crumbs, HOME]
    await show(u, f"{head}\nاضغط على الملف لفتح المنشور:", rows)


async def do_search(u, text, admin=False):
    q = norm(text)
    subs = await run(all_subjects, admin)
    res = [s for s in subs if q and (q in norm(s["name"]) or q in norm(s.get("code")))]
    again = [B("🔍 بحث جديد", callback_data="search")]
    if not res:
        return await show(u, "لم يتم العثور على نتائج. جرّب كلمة أخرى.", [BACK_ADM] if admin else [again, HOME])
    lines = []
    for s in res[:10]:
        c = cat_of(s)
        lines.append(f"• {hid(s) if admin else ''}{s['name']}" + (f" — الرمز: {s['code']}" if s.get("code") else "")
                     + f"\n   🗂 التصنيف: {c['name'] if c else '—'}")
    more = f"\n\n(عرض أول 10 من {len(res)} نتيجة — اكتب كلمة أدق)" if len(res) > 10 else ""
    cb = (lambda s: f"m:sub:{s['id']}") if admin else (lambda s: f"s:{s['id']}")
    rows = [[B(hid(s) + label(s) if admin else label(s), callback_data=cb(s))] for s in res[:10]]
    await show(u, "🔍 نتائج البحث:\n\n" + "\n".join(lines) + more, rows + ([BACK_ADM] if admin else [again, HOME]))


async def file_search_screen(u, ud, page=0):
    """نتائج البحث عن مقرر (اسم أو رمز، كاملاً أو جزءاً، في كل التصنيفات) لإضافة ملف إليه."""
    raw = ud.get("fq", "")
    q = norm(raw)
    again = [B("🔍 بحث جديد", callback_data="fsq")]
    back = [B("🔙 رجوع", callback_data="asl:0:f")]
    if not q:
        return await show(u, "🔍 لا توجد كلمة بحث. ابدأ بحثاً جديداً.", [again, back, BACK_ADM])
    subs = await run(all_subjects, True)
    res = [s for s in subs if q in norm(s["name"]) or q in norm(s.get("code"))]
    if not res:
        return await show(u, f"لم يتم العثور على مقررات تطابق «{raw}». جرّب كلمة أخرى.", [again, back, BACK_ADM])
    pages = max(1, -(-len(res) // PAGE))
    page = min(max(page, 0), pages - 1)
    ud["fpage"] = page
    chunk, nav = paginate(res, page, "fsr")
    lines = []
    for s in chunk:
        c = cat_of(s)
        lines.append(f"• {hid(s)}{s['name']}" + (f" — الرمز: {s['code']}" if s.get("code") else " — بلا رمز")
                     + f"\n   🗂 {c['name'] if c else '—'}")
    head = (f"🔍 نتائج «{raw}» — {len(res)} مقرر (صفحة {page + 1}/{pages})\n"
            "اختر المقرر لإضافة ملف فيه:\n\n")
    rows = [[B(hid(s) + label(s), callback_data=f"ps:{s['id']}:0:s")] for s in chunk]
    await show(u, head + "\n".join(lines), rows + nav + [again, back, BACK_ADM])


async def latest_screen(u):
    d = await run(latest_files)
    rows = []
    for f in d:
        sec = f.get("sections") or {}
        sub = sec.get("subjects") or {}
        rows.append([B(f"{sub.get('name', '')} › {sec.get('name', '')} › {f['name']}"[:60], url=f["url"])])
        if len(rows) == 10: break
    if not rows:
        return await show(u, "لا توجد إضافات حتى الآن.", [BACK_ADM])
    lu = await run(last_update)
    await show(u, f"🆕 أحدث الإضافات\nآخر تحديث للمكتبة: {lu}", rows + [BACK_ADM])


# ================= واجهة المشرف =================
async def admin_panel(u):
    await show(u, "🛠 لوحة الإدارة\n(أرسل اسم مادة أو رمزها في أي وقت للبحث عنها وإدارتها)", [
        [B("🗂 إدارة التصنيفات", callback_data="cats:0"), B("📚 إدارة المواد", callback_data="asl:0:m")],
        [B("➕ إضافة مادة", callback_data="asl:0:a"), B("➕ إضافة ملف", callback_data="asl:0:f")],
        [B("🆕 أحدث الإضافات", callback_data="latest"), B("📊 الإحصائيات", callback_data="stats")],
        [B("👁 واجهة الطالب", callback_data="home")]])


def back_cb(t, r):
    if t == "cat": return "cats:0"
    if t == "sub": return f"cs:{r['category_id']}:0:m"
    if t == "sec": return f"ps:{r['subject_id']}:0:m"
    return f"pg:{r['section_id']}:0"


async def manage(u, t, i):
    r = await run(get, t, i)
    if not r:
        return await show(u, "العنصر غير موجود.", [BACK_ADM])
    info = f"{KIND_AR[t]}: {r['name']}"
    if t == "sub":
        if r.get("code"): info += f"\nالرمز: {r['code']}"
        c = cat_of(r)
        info += "\nالتصنيف: " + (c["name"] if c else "—")
        ns, nf = await run(dependents, "sub", r["id"])
        info += f"\nالأقسام: {ns} — الملفات: {nf}"
    if t == "cat":
        info += f"\nعدد المقررات: {await run(cat_subject_count, r['id'])}"
    if t == "fil": info += f"\nالرابط: {r['url']}"
    info += "\nالحالة: " + ("🙈 مخفي" if r["hidden"] else "👁 ظاهر")
    rows = [[B("✏️ تعديل الاسم", callback_data=f"e:{t}:{i}:name")]]
    if t == "sub":
        rows.append([B("✏️ تعديل الرمز", callback_data=f"e:{t}:{i}:code")])
        rows.append([B("🗂 تغيير التصنيف", callback_data=f"mc:{i}")])
        rows.append([B("📂 أقسام المادة", callback_data=f"ps:{i}:0:m")])
    if t == "cat": rows.append([B("📚 مقررات التصنيف", callback_data=f"cs:{i}:0:m")])
    if t == "sec": rows.append([B("🗂️ ملفات القسم", callback_data=f"pg:{i}:0")])
    if t == "fil": rows.append([B("✏️ تعديل الرابط", callback_data=f"e:{t}:{i}:url")])
    rows += [[B("👁 إظهار" if r["hidden"] else "🙈 إخفاء", callback_data=f"tg:{t}:{i}")],
             [B("⬆️ أعلى", callback_data=f"mv:{t}:{i}:u"), B("⬇️ أسفل", callback_data=f"mv:{t}:{i}:d")],
             [B("🗑 حذف", callback_data=f"dl:{t}:{i}")],
             [B("🔙 رجوع", callback_data=back_cb(t, r))]]
    await show(u, info, rows)


def cancel_row(f):
    return [B("❌ إلغاء", callback_data=f.get("back", "adm"))]


async def preview(u, f):
    k = f["kind"]
    if k == "addsub":
        c = await run(get, "cat", f["cat"])
        txt = (f"📋 معاينة المادة:\nالاسم: {f['name']}\nالرمز: {f.get('code') or '—'}\n"
               f"التصنيف: {c['name'] if c else '—'}\n"
               "ستُنشأ لها تلقائياً الأقسام: الكتاب، الملخصات، التسريبات، أخرى")
    elif k == "addcat":
        txt = f"📋 معاينة التصنيف:\nالاسم: {f['name']}"
    elif k == "addsec":
        txt = f"📋 معاينة القسم:\nالاسم: {f['name']}"
    elif k == "addfile":
        txt = f"📋 معاينة الملف:\nالاسم: {f['name']}\nالرابط: {f['url']}"
        if "/c/" in f["url"]:
            txt += "\n⚠️ رابط قناة خاصة: يفتح فقط للأعضاء المنضمين للقناة."
    else:
        v = f["value"]
        txt = "📋 القيمة الجديدة:\n" + ("(حذف الرمز)" if v is None else v)
    await show(u, txt + "\n\nهل تريد الحفظ؟",
               [[B("✅ تأكيد", callback_data="ok"), cancel_row(f)[0]]])


async def confirm(u, c):
    f = c.user_data.get("flow")
    if not f or f.get("step") != "confirm":
        return                                  # منع التكرار عند الضغط المتكرر
    f["step"] = "saving"
    try:
        note = await run(save_flow, f)
    except NotFound:
        c.user_data.pop("flow", None)
        return await show(u, "⚠️ العنصر المطلوب لم يعد موجوداً (ربما حُذف). لم يتم الحفظ.", [BACK_ADM])
    except Exception as e:
        log.exception("save failed")
        if is_dup(e):
            step, msg = dup_info(f)
            f["step"] = step
            return await show(u, msg, [cancel_row(f)])
        if is_fk(e):
            c.user_data.pop("flow", None)
            return await show(u, "⚠️ العنصر المطلوب لم يعد موجوداً (ربما حُذف). لم يتم الحفظ.", [BACK_ADM])
        f["step"] = "confirm"                   # نُبقي البيانات لإعادة المحاولة
        return await show(u, "⚠️ تعذر الحفظ ولم يتم تنفيذ العملية. البيانات محفوظة مؤقتاً، حاول مرة أخرى.",
                          [[B("🔁 إعادة المحاولة", callback_data="ok")], cancel_row(f)])
    c.user_data.pop("flow", None)
    rows = []
    if f.get("again"): rows.append([B("➕ إضافة آخر", callback_data=f["again"])])
    rows.append([B("🔙 رجوع", callback_data=f.get("back", "adm"))])
    await show(u, "✅ تم الحفظ بنجاح." + (f"\n{note}" if note else ""), rows)


def dup_info(f):
    """(الخطوة التي نعود إليها، رسالة التكرار) عند فشل الحفظ بسبب قيد الفرادة."""
    k = f["kind"]
    if k == "addcat" or (k == "edit" and f["t"] == "cat"):
        return ("name" if k == "addcat" else "value"), "⚠️ يوجد تصنيف بهذا الاسم مسبقاً. أرسل اسماً آخر:"
    if k == "addsub" or (k == "edit" and f["t"] == "sub"):
        return ("code" if k == "addsub" else "value"), "⚠️ رمز المقرر مستخدم مسبقاً لمقرر آخر. أرسل رمزاً آخر:"
    if k == "addsec" or (k == "edit" and f["t"] == "sec"):
        return ("name" if k == "addsec" else "value"), "⚠️ يوجد قسم بهذا الاسم مسبقاً في هذه المادة. أرسل اسماً آخر:"
    return ("url" if k == "addfile" else "value"), "⚠️ هذا الرابط مضاف مسبقاً في هذا القسم. أرسل رابطاً آخر:"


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
        admin = is_admin(u.effective_user.id)
        f = c.user_data.get("flow")
        if f and admin:
            if f["kind"] == "fsearch":           # بحث عن مقرر لإضافة ملف
                c.user_data.pop("flow", None)
                c.user_data["fq"] = t[:100]
                return await file_search_screen(u, c.user_data, 0)
            return await flow_step(u, f, t)
        await do_search(u, t, admin)
    except Exception:
        log.exception("text handler failed")
        await u.effective_message.reply_text("⚠️ حدث خطأ غير متوقع، حاول مرة أخرى.")


async def flow_step(u, f, t):
    k, s = f["kind"], f["step"]
    if s not in ("name", "code", "url", "value"): return     # confirm/saving: نتجاهل النص
    t = re.sub(r"\s+", " ", t).strip()
    cx = [cancel_row(f)]

    async def bad(msg, extra=None):
        return await show(u, msg, ([extra] if extra else []) + cx)

    skip = [B("⏭ تخطي", callback_data="skip")]

    if k == "addcat":
        if not 1 <= len(t) <= MAX_NAME: return await bad(f"⚠️ الاسم يجب ألا يتجاوز {MAX_NAME} حرفاً. أعد الإرسال:")
        if await run(exists, "cat", "name", t): return await bad("⚠️ يوجد تصنيف بهذا الاسم مسبقاً. أرسل اسماً آخر:")
        f.update(name=t, step="confirm")
    elif k == "addsub" and s == "name":
        if not 1 <= len(t) <= MAX_NAME: return await bad(f"⚠️ الاسم يجب ألا يتجاوز {MAX_NAME} حرفاً. أعد الإرسال:")
        f.update(name=t, step="code")
        return await show(u, "أرسل رمز المادة (اختياري):", [skip] + cx)
    elif k == "addsub" and s == "code":
        code = t.upper()
        if not 1 <= len(code) <= MAX_CODE: return await bad(f"⚠️ الرمز يجب ألا يتجاوز {MAX_CODE} حرفاً. أعد الإرسال:", skip)
        if await run(exists, "sub", "code", code):
            return await bad("⚠️ رمز المقرر مستخدم مسبقاً لمقرر آخر. أرسل رمزاً آخر أو تخطَّ:", skip)
        f.update(code=code, step="confirm")
    elif k == "addsec":
        if not 1 <= len(t) <= MAX_NAME: return await bad(f"⚠️ الاسم يجب ألا يتجاوز {MAX_NAME} حرفاً. أعد الإرسال:")
        if await run(exists, "sec", "name", t, ("subject_id", f["sid"])):
            return await bad("⚠️ يوجد قسم بهذا الاسم مسبقاً في هذه المادة. أرسل اسماً آخر:")
        f.update(name=t, step="confirm")
    elif k == "addfile" and s == "name":
        if not 1 <= len(t) <= MAX_FILE_NAME: return await bad(f"⚠️ الاسم يجب ألا يتجاوز {MAX_FILE_NAME} حرفاً. أعد الإرسال:")
        f.update(name=t, step="url")
        return await show(u, "أرسل رابط منشور تيليجرام\n(مثل https://t.me/channel/123):", cx)
    elif k == "addfile" and s == "url":
        if not URL.match(t):
            return await bad("⚠️ ليس رابط منشور تيليجرام صالحاً. الشكل المطلوب:\nhttps://t.me/channel/123\nأعد الإرسال:")
        if await run(exists, "fil", "url", t, ("section_id", f["cid"])):
            return await bad("⚠️ هذا الرابط مضاف مسبقاً في هذا القسم. أرسل رابطاً آخر:")
        f.update(url=t, step="confirm")
    elif k == "edit":
        tt, fld, i = f["t"], f["field"], f["id"]
        if fld == "name":
            lim = MAX_FILE_NAME if tt == "fil" else MAX_NAME
            if not 1 <= len(t) <= lim: return await bad(f"⚠️ الاسم يجب ألا يتجاوز {lim} حرفاً. أعد الإرسال:")
            if tt == "cat" and await run(exists, "cat", "name", t, None, i):
                return await bad("⚠️ يوجد تصنيف بهذا الاسم مسبقاً. أرسل اسماً آخر:")
            if tt == "sec":
                r = await run(get, "sec", i)
                if not r: raise NotFound()
                if await run(exists, "sec", "name", t, ("subject_id", r["subject_id"]), i):
                    return await bad("⚠️ يوجد قسم بهذا الاسم مسبقاً في هذه المادة. أرسل اسماً آخر:")
            f.update(value=t, step="confirm")
        elif fld == "code":
            if t == "-":
                f.update(value=None, step="confirm")
            else:
                code = t.upper()
                if not 1 <= len(code) <= MAX_CODE: return await bad(f"⚠️ الرمز يجب ألا يتجاوز {MAX_CODE} حرفاً. أعد الإرسال:")
                if await run(exists, "sub", "code", code, None, i):
                    return await bad("⚠️ رمز المقرر مستخدم مسبقاً لمقرر آخر. أرسل رمزاً آخر:")
                f.update(value=code, step="confirm")
        elif fld == "url":
            if not URL.match(t): return await bad("⚠️ رابط غير صالح. أعد الإرسال:")
            r = await run(get, "fil", i)
            if not r: raise NotFound()
            if await run(exists, "fil", "url", t, ("section_id", r["section_id"]), i):
                return await bad("⚠️ الرابط مضاف مسبقاً في هذا القسم. أرسل رابطاً آخر:")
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
    if k not in STUDENT_ACTIONS and not (admin and k in ADMIN_ACTIONS):
        if k in ADMIN_ACTIONS:
            log.warning("محاولة وصول غير مصرح بها لإجراء إداري %s من المستخدم %s", k, q.from_user.id)
        return                                   # افتراضياً: أي إجراء غير معروف أو إداري لغير المشرف يُرفض
    ud = c.user_data
    if k not in ("ok", "skip"):
        ud.pop("flow", None)                     # أي تنقل يلغي العملية المعلّقة، فلا يلتقط نصٌّ لاحق كمدخل قديم

    # ----- الطالب -----
    if k == "home":
        ud.clear(); return await show(u, WELCOME, home_rows(admin))
    if k == "sl": return await categories_screen(u, int(a[1]))
    if k == "ct": return await category_subjects_screen(u, int(a[1]), int(a[2]))
    if k == "s": return await sections_screen(u, a[1])
    if k == "c": return await files_screen(u, a[1], int(a[2]))
    if k == "search":
        return await show(u, "🔍 اكتب اسم المادة أو رمزها وأرسله:", [HOME])
    if k == "how":
        return await show(u, "ℹ️ تصفح التصنيفات ثم اختر المادة والقسم واضغط على الملف ليفتح منشوره في القناة. "
                             "ويمكنك كتابة اسم المادة أو رمزها في أي وقت للبحث.", [HOME])
    if k == "support":
        return await show(u, "🆘 للدعم والمساعدة تواصل مع الإدارة" + (f": {SUPPORT}" if SUPPORT else "."), [HOME])

    # ----- المشرف: عام -----
    if k == "adm": return await admin_panel(u)
    if k == "latest": return await latest_screen(u)
    if k == "stats":
        nc, ns, nq, nf = [await run(cnt, t) for t in ("cat", "sub", "sec", "fil")]
        lu = await run(last_update)
        return await show(u, f"📊 إحصائيات المكتبة\nالتصنيفات: {nc}\nالمواد: {ns}\nالأقسام: {nq}\n"
                             f"الملفات والروابط: {nf}\nآخر تحديث: {lu or '—'}", [BACK_ADM])

    # ----- المشرف: التصنيفات -----
    if k == "cats":
        page = int(a[1]) if len(a) > 1 else 0
        cats = await run(lst, "cat", None, True)
        counts = await run(cat_counts, True)
        chunk, nav = paginate(cats, page, "cats")
        rows = [[B(f"{hid(x)}{x['name']} ({counts.get(x['id'], 0)})", callback_data=f"m:cat:{x['id']}")] for x in chunk]
        rows.append([B("➕ إضافة تصنيف", callback_data="addcat")])
        return await show(u, "🗂 إدارة التصنيفات:", rows + nav + [BACK_ADM])
    if k == "addcat":
        ud["flow"] = {"kind": "addcat", "step": "name", "back": "cats:0", "again": "addcat"}
        return await show(u, "أرسل اسم التصنيف:", [cancel_row(ud["flow"])])

    # ----- المشرف: اختيار تصنيف (m = إدارة، a = إضافة مادة، f = إضافة ملف) -----
    if k == "asl":
        page, mode = int(a[1]), (a[2] if len(a) > 2 else "m")
        cats = await run(lst, "cat", None, True)
        counts = await run(cat_counts, True)
        chunk, nav = paginate(cats, page, "asl", f":{mode}")
        target = {"m": "cs:{}:0:m", "f": "cs:{}:0:f", "a": "addsub:{}"}[mode]
        rows = [[B(f"{hid(x)}{x['name']} ({counts.get(x['id'], 0)})", callback_data=target.format(x["id"]))] for x in chunk]
        title = {"m": "📚 إدارة المواد — اختر التصنيف:", "a": "➕ إضافة مادة — اختر التصنيف:",
                 "f": "➕ إضافة ملف — اختر التصنيف ثم المادة ثم القسم:"}[mode]
        if mode == "f":
            rows.insert(0, [B("🔍 البحث عن مادة", callback_data="fsq")])
        return await show(u, title, rows + nav + [BACK_ADM])
    if k == "cs":
        cid, page, mode = int(a[1]), int(a[2]), (a[3] if len(a) > 3 else "m")
        cat = await run(get, "cat", cid)
        if not cat: raise NotFound()
        items = await run(lst, "sub", cid, True)
        chunk, nav = paginate(items, page, f"cs:{cid}", f":{mode}")
        rows = [[B(hid(s) + label(s), callback_data=(f"m:sub:{s['id']}" if mode == "m" else f"ps:{s['id']}:0:f"))]
                for s in chunk]
        if mode == "m": rows.append([B("➕ إضافة مادة هنا", callback_data=f"addsub:{cid}")])
        head = f"📚 مواد التصنيف: {cat['name']}" + ("" if chunk else "\nلا توجد مواد في هذا التصنيف.")
        return await show(u, head, rows + nav + [[B("🔙 رجوع", callback_data=f"asl:0:{mode}")], BACK_ADM])

    # ----- المشرف: البحث عن مقرر لإضافة ملف -----
    if k == "fsq":
        ud["flow"] = {"kind": "fsearch", "step": "query", "back": "asl:0:f"}
        return await show(u, "🔍 أرسل اسم المقرر أو رمزه (كاملاً أو جزءاً منه):", [cancel_row(ud["flow"])])
    if k == "fsr":
        return await file_search_screen(u, ud, int(a[1]))

    # ----- المشرف: المواد -----
    if k == "addsub":
        cid = int(a[1])
        if not await run(get, "cat", cid): raise NotFound()
        ud["flow"] = {"kind": "addsub", "step": "name", "cat": cid,
                      "back": f"cs:{cid}:0:m", "again": f"addsub:{cid}"}
        return await show(u, "أرسل اسم المادة:", [cancel_row(ud["flow"])])
    if k == "mc":
        sub = await run(get, "sub", a[1])
        if not sub: raise NotFound()
        cats = await run(lst, "cat", None, True)
        rows = [[B(hid(x) + x["name"] + (" ✅" if x["id"] == sub["category_id"] else ""),
                   callback_data=f"mk:{sub['id']}:{x['id']}")] for x in cats]
        rows.append([B("🔙 رجوع", callback_data=f"m:sub:{sub['id']}")])
        return await show(u, f"🗂 اختر التصنيف الجديد للمقرر:\n{label(sub)}", rows)
    if k == "mk":
        await run(set_category, a[1], a[2]); return await manage(u, "sub", a[1])

    # ----- المشرف: الأقسام -----
    if k == "ps":
        sid, page, mode = int(a[1]), int(a[2]), (a[3] if len(a) > 3 else "m")
        sub = await run(get, "sub", sid)
        if not sub: raise NotFound()
        secs = await run(lst, "sec", sid, True)
        chunk, nav = paginate(secs, page, f"ps:{sid}", f":{mode}")
        rows = [[B(hid(x) + x["name"], callback_data=(f"m:sec:{x['id']}" if mode == "m" else f"addfile:{x['id']}"))]
                for x in chunk]
        rows.append([B("➕ إضافة قسم", callback_data=f"addsec:{sid}")])
        back = {"m": f"m:sub:{sid}", "f": f"cs:{sub['category_id']}:0:f",
                "s": f"fsr:{ud.get('fpage', 0)}"}.get(mode, f"m:sub:{sid}")
        title = f"📂 أقسام المادة: {label(sub)}" + ("\nاختر القسم لإضافة ملف فيه:" if mode in ("f", "s") else "")
        return await show(u, title, rows + nav + [[B("🔙 رجوع", callback_data=back)]])
    if k == "addsec":
        sid = int(a[1])
        if not await run(get, "sub", sid): raise NotFound()
        ud["flow"] = {"kind": "addsec", "step": "name", "sid": sid,
                      "back": f"ps:{sid}:0:m", "again": f"addsec:{sid}"}
        return await show(u, "أرسل اسم القسم:", [cancel_row(ud["flow"])])

    # ----- المشرف: الملفات -----
    if k == "pg":
        cid, page = int(a[1]), int(a[2])
        sec = await run(get, "sec", cid)
        if not sec: raise NotFound()
        chunk, nav = paginate(await run(lst, "fil", cid, True), page, f"pg:{cid}")
        rows = [[B(hid(x) + x["name"], callback_data=f"m:fil:{x['id']}")] for x in chunk]
        rows.append([B("➕ إضافة ملف", callback_data=f"addfile:{cid}")])
        return await show(u, f"🗂️ ملفات القسم: {sec['name']}", rows + nav + [[B("🔙 رجوع", callback_data=f"m:sec:{cid}")]])
    if k == "addfile":
        cid = int(a[1])
        if not await run(get, "sec", cid): raise NotFound()
        ud["flow"] = {"kind": "addfile", "step": "name", "cid": cid,
                      "back": f"pg:{cid}:0", "again": f"addfile:{cid}"}
        return await show(u, "أرسل اسم الملف:", [cancel_row(ud["flow"])])

    # ----- المشرف: إدارة عنصر (تعديل / إخفاء / ترتيب / حذف) -----
    if k in ("m", "e", "tg", "mv", "dl", "dly") and a[1] not in TBL:
        return
    if k == "m": return await manage(u, a[1], a[2])
    if k == "e":
        t, i, field = a[1], int(a[2]), a[3]
        if field not in EDITABLE[t]: return
        if not await run(get, t, i): raise NotFound()
        ud["flow"] = {"kind": "edit", "step": "value", "t": t, "id": i, "field": field, "back": f"m:{t}:{i}"}
        hint = " (أرسل - لحذف الرمز)" if field == "code" else ""
        return await show(u, f"أرسل القيمة الجديدة{hint}:", [cancel_row(ud["flow"])])
    if k == "tg":
        await run(toggle, a[1], a[2]); return await manage(u, a[1], a[2])
    if k == "mv":
        await run(move, a[1], a[2], a[3]); return await manage(u, a[1], a[2])
    if k == "dl":
        t, i = a[1], a[2]
        if not await run(get, t, i): raise NotFound()
        n1, n2 = await run(dependents, t, i)
        if t == "cat" and n1:
            return await cat_not_empty(u, i, n1)
        extra = ""
        if t == "sub": extra = f"\nسيُحذف معها {n1} قسم و{n2} ملف/رابط."
        if t == "sec": extra = f"\nسيُحذف معه {n2} ملف/رابط."
        return await show(u, "⚠️ هل أنت متأكد من الحذف؟ لا يمكن التراجع." + extra,
                          [[B("✅ نعم، احذف", callback_data=f"dly:{t}:{i}"),
                            B("❌ لا", callback_data=f"m:{t}:{i}")]])
    if k == "dly":
        try:
            r = await run(delete_row, a[1], a[2])
        except CatNotEmpty:
            return await cat_not_empty(u, a[2], await run(cat_subject_count, a[2]))
        return await show(u, "🗑 تم الحذف.", [[B("🔙 رجوع", callback_data=back_cb(a[1], r))]])
    if k == "ok": return await confirm(u, c)
    if k == "skip":
        f = ud.get("flow")
        if f and f["kind"] == "addsub" and f["step"] == "code":
            f.update(code=None, step="confirm")
            return await preview(u, f)
        return


async def cat_not_empty(u, cid, n):
    await show(u, f"⚠️ لا يمكن حذف التصنيف لأنه يحتوي على {n} مقرر.\nانقل المقررات إلى تصنيف آخر أولاً ثم أعد المحاولة.",
               [[B("📚 عرض مقررات التصنيف", callback_data=f"cs:{cid}:0:m")],
                [B("🔙 رجوع", callback_data=f"m:cat:{cid}")]])


async def on_error(u, c):
    log.error("unhandled error", exc_info=c.error)


class HealthHandler(BaseHTTPRequestHandler):
    """خادم فحص بسيط لخدمة Render؛ لا يغير اتصال البوت بتيليجرام."""

    def _reply(self, head_only=False):
        ok = self.path == "/health"
        body = b"OK" if ok else b"Not Found"
        self.send_response(200 if ok else 404)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def do_GET(self): self._reply()
    def do_HEAD(self): self._reply(True)         # بعض خدمات المراقبة تستخدم HEAD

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
        app.run_polling(drop_pending_updates=True)
    finally:
        # يعمل run_polling على إيقاف البوت عند إشارات الإنهاء، ثم نغلق خادم HTTP بانتظام.
        health_server.shutdown()
        health_server.server_close()
        health_thread.join()
        log.info("تم إغلاق خادم فحص HTTP.")


if __name__ == "__main__":
    main()
