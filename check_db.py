"""
فحص توافق Python مع قاعدة Supabase — شغّله مرة واحدة بعد تنفيذ schema.sql:

    python check_db.py

يتحقق من: وجود الجداول والأعمدة التي يستخدمها bot.py، العلاقات، التصنيفات الستة،
الأقسام التلقائية الأربعة، منع التكرار، حماية حذف التصنيف، النقل بين التصنيفات، والحذف المتسلسل.
ينشئ مادة اختبارية مؤقتة (الرمز ZZ-CHECK-TMP) ثم يحذفها دائماً في النهاية.
"""
import os, sys
from dotenv import load_dotenv
from supabase import create_client

load_dotenv()
url, key = os.environ.get("SUPABASE_URL", "").strip(), os.environ.get("SUPABASE_SERVICE_KEY", "").strip()
if not url or not key:
    sys.exit("خطأ: SUPABASE_URL و SUPABASE_SERVICE_KEY مطلوبان (ملف .env أو متغيرات البيئة).")
db = create_client(url, key)

COLUMNS = {
    "categories": "id,name,hidden,sort_order,created_at",
    "subjects": "id,category_id,name,code,hidden,sort_order,created_at",
    "sections": "id,subject_id,name,hidden,sort_order,created_at",
    "files": "id,section_id,name,url,hidden,sort_order,created_at",
}
EXPECTED_CATS = ["المقررات العامة والتحضيرية", "الحاسب وتقنية المعلومات", "الإدارة والأعمال",
                 "العلوم والرياضيات", "العلوم الصحية", "الشريعة والثقافة الإسلامية"]
EXPECTED_SECS = ["الكتاب", "الملخصات", "التسريبات", "أخرى"]
TMP_CODE = "ZZ-CHECK-TMP"
ok_all = True


def check(name, cond, detail=""):
    global ok_all
    ok_all &= bool(cond)
    print(("  ✓ " if cond else "  ✗ ") + name + ("" if cond else f"   ← {detail}"))


def code_of(e): return str(getattr(e, "code", "") or e)


print("1) الجداول والأعمدة")
for t, cols in COLUMNS.items():
    try:
        db.table(t).select(cols).limit(1).execute()
        check(f"{t}: {cols}", True)
    except Exception as e:
        check(f"{t}", False, e)

print("2) العلاقات (Embedding)")
for q, label in [("subjects", "*, categories(id,name,hidden)"),
                 ("files", "name,url,sections(name,hidden,subjects(name,hidden,categories(hidden)))")]:
    try:
        db.table(q).select(label).limit(1).execute()
        check(f"{q} → {label}", True)
    except Exception as e:
        check(f"{q} → {label}", False, e)

print("3) التصنيفات الستة")
cats = db.table("categories").select("id,name").order("sort_order").order("id").execute().data
check("الأسماء والترتيب مطابقان", [c["name"] for c in cats] == EXPECTED_CATS, [c["name"] for c in cats])

print("4) سلوك قاعدة البيانات (مادة اختبارية مؤقتة)")
tmp_id = None
try:
    if len(cats) >= 2:
        # تنظيف أي بقايا من تشغيل سابق متوقف
        db.table("subjects").delete().eq("code", TMP_CODE).execute()
        row = db.table("subjects").insert({"category_id": cats[0]["id"], "name": "مادة فحص مؤقتة",
                                           "code": TMP_CODE}).execute().data[0]
        tmp_id = row["id"]
        secs = db.table("sections").select("name,sort_order").eq("subject_id", tmp_id).order("sort_order").execute().data
        check("أُنشئت الأقسام الأربعة تلقائياً وبالترتيب", [s["name"] for s in secs] == EXPECTED_SECS, secs)
        check("أرقام الترتيب 1..4", [s["sort_order"] for s in secs] == [1, 2, 3, 4], secs)

        try:
            db.table("sections").insert({"subject_id": tmp_id, "name": "الكتاب"}).execute()
            check("منع تكرار القسم", False, "قُبل قسم مكرر!")
        except Exception as e:
            check("منع تكرار القسم", "23505" in code_of(e), e)

        try:
            db.table("subjects").insert({"category_id": cats[1]["id"], "name": "x", "code": TMP_CODE.lower()}).execute()
            check("منع تكرار رمز المقرر (غير حساس للحالة)", False, "قُبل رمز مكرر!")
        except Exception as e:
            check("منع تكرار رمز المقرر (غير حساس للحالة)", "23505" in code_of(e), e)

        try:
            db.table("categories").delete().eq("id", cats[0]["id"]).execute()
            check("منع حذف تصنيف يحتوي مواد", False, "حُذف التصنيف!")
        except Exception as e:
            check("منع حذف تصنيف يحتوي مواد", "23503" in code_of(e), e)

        db.table("subjects").update({"category_id": cats[1]["id"]}).eq("id", tmp_id).execute()
        moved = db.table("subjects").select("category_id").eq("id", tmp_id).execute().data[0]
        check("نقل المادة بين التصنيفات", moved["category_id"] == cats[1]["id"], moved)
    else:
        check("يلزم تصنيفان على الأقل", False, "نفّذ schema.sql أولاً")
finally:
    if tmp_id:
        db.table("subjects").delete().eq("id", tmp_id).execute()
        left = db.table("sections").select("id", count="exact").eq("subject_id", tmp_id).limit(1).execute().count
        check("الحذف المتسلسل: لا أقسام متبقية بعد حذف المادة", left == 0, left)

print("\n" + ("✅ كل الفحوص ناجحة — قاعدة البيانات متوافقة مع bot.py." if ok_all
              else "❌ بعض الفحوص فشلت. راجع الأسطر المعلّمة بـ ✗ وتأكد من تنفيذ schema.sql كاملاً."))
sys.exit(0 if ok_all else 1)
