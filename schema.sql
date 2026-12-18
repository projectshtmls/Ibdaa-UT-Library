-- إبداء | مكتبة الطالب — قاعدة بيانات Supabase
-- يمكن تنفيذ الملف أكثر من مرة بأمان.

create table if not exists subjects (
  id bigint generated always as identity primary key,
  name text not null check (length(trim(name)) > 0),
  code text,
  hidden boolean not null default false,
  sort_order int not null default 0,
  created_at timestamptz not null default now()
);

create table if not exists sections (
  id bigint generated always as identity primary key,
  subject_id bigint not null references subjects(id) on delete cascade,
  name text not null check (length(trim(name)) > 0),
  hidden boolean not null default false,
  sort_order int not null default 0,
  created_at timestamptz not null default now()
);

create table if not exists files (
  id bigint generated always as identity primary key,
  section_id bigint not null references sections(id) on delete cascade,
  name text not null check (length(trim(name)) > 0),
  url text not null,
  hidden boolean not null default false,
  sort_order int not null default 0,
  created_at timestamptz not null default now()
);

-- فهارس
create index if not exists sections_subject_id_idx on sections(subject_id);
create index if not exists files_section_id_idx on files(section_id);
create index if not exists files_created_at_idx on files(created_at desc);
create index if not exists subjects_sort_idx on subjects(sort_order, id);

-- منع تكرار الرابط داخل القسم نفسه
create unique index if not exists files_section_url_uniq on files(section_id, url);

-- تفعيل RLS بدون سياسات: لا يصل للبيانات إلا البوت عبر مفتاح service_role
alter table subjects enable row level security;
alter table sections enable row level security;
alter table files enable row level security;
