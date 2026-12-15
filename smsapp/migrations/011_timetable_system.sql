-- no-foreign-keys
-- Timetable system: rooms, versioned timetable sets, teacher availability, exam schedules, publication history.
CREATE TABLE rooms (
  id        INTEGER PRIMARY KEY,
  name      TEXT NOT NULL UNIQUE COLLATE NOCASE,
  kind      TEXT NOT NULL DEFAULT 'classroom' CHECK (kind IN ('classroom','lab','hall','field','other')),
  capacity  INTEGER CHECK (capacity IS NULL OR capacity > 0),
  is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0,1))
);

CREATE TABLE timetable_sets (
  id           INTEGER PRIMARY KEY,
  term_id      INTEGER REFERENCES academic_terms(id) ON DELETE SET NULL,
  name         TEXT NOT NULL,
  status       TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','published','archived')),
  version      INTEGER NOT NULL DEFAULT 0,
  published_at TEXT,
  published_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
  created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  updated_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
-- Only one live (published) timetable per term (and one with no term).
CREATE UNIQUE INDEX uq_ttset_published ON timetable_sets(IFNULL(term_id, 0)) WHERE status = 'published';

-- Existing lessons become the live timetable, so nothing already entered is lost.
INSERT INTO timetable_sets(term_id, name, status, version, published_at)
  SELECT (SELECT id FROM academic_terms WHERE is_current = 1), 'Current timetable', 'published', 1, strftime('%Y-%m-%dT%H:%M:%SZ','now')
  WHERE EXISTS (SELECT 1 FROM timetable_slots);

ALTER TABLE timetable_periods ADD COLUMN kind TEXT NOT NULL DEFAULT 'lesson' CHECK (kind IN ('lesson','break','lunch','assembly','activity'));
UPDATE timetable_periods SET kind = 'break' WHERE is_break = 1;

CREATE TABLE timetable_slots_new (
  id         INTEGER PRIMARY KEY,
  set_id     INTEGER NOT NULL REFERENCES timetable_sets(id) ON DELETE CASCADE,
  class_id   INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
  weekday    INTEGER NOT NULL CHECK (weekday BETWEEN 1 AND 7),
  period_id  INTEGER NOT NULL REFERENCES timetable_periods(id) ON DELETE CASCADE,
  subject_id INTEGER NOT NULL REFERENCES subjects(id),
  teacher_id INTEGER REFERENCES teachers(id),
  room       TEXT,
  room_id    INTEGER REFERENCES rooms(id) ON DELETE SET NULL,
  UNIQUE (set_id, class_id, weekday, period_id)
);
INSERT INTO timetable_slots_new(id, set_id, class_id, weekday, period_id, subject_id, teacher_id, room)
  SELECT id, (SELECT id FROM timetable_sets ORDER BY id LIMIT 1), class_id, weekday, period_id, subject_id, teacher_id, room FROM timetable_slots;
DROP TABLE timetable_slots;
ALTER TABLE timetable_slots_new RENAME TO timetable_slots;
CREATE UNIQUE INDEX uq_slot_teacher_time ON timetable_slots(set_id, teacher_id, weekday, period_id) WHERE teacher_id IS NOT NULL;
CREATE UNIQUE INDEX uq_slot_room_time ON timetable_slots(set_id, room_id, weekday, period_id) WHERE room_id IS NOT NULL;
CREATE INDEX ix_slot_class ON timetable_slots(class_id);

-- A row means the teacher is NOT available in that period.
CREATE TABLE teacher_unavailability (
  id         INTEGER PRIMARY KEY,
  teacher_id INTEGER NOT NULL REFERENCES teachers(id) ON DELETE CASCADE,
  weekday    INTEGER NOT NULL CHECK (weekday BETWEEN 1 AND 7),
  period_id  INTEGER NOT NULL REFERENCES timetable_periods(id) ON DELETE CASCADE,
  UNIQUE (teacher_id, weekday, period_id)
);

ALTER TABLE class_subjects ADD COLUMN lessons_per_week INTEGER NOT NULL DEFAULT 0 CHECK (lessons_per_week BETWEEN 0 AND 20);

CREATE TABLE exam_schedules (
  id           INTEGER PRIMARY KEY,
  name         TEXT NOT NULL,
  year_id      INTEGER REFERENCES academic_years(id) ON DELETE SET NULL,
  term_id      INTEGER REFERENCES academic_terms(id) ON DELETE SET NULL,
  exam_type    TEXT NOT NULL CHECK (exam_type IN ('mid_semester','end_of_term','mock','class_test','mid_term_assessment','final','resit')),
  status       TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','published','archived')),
  version      INTEGER NOT NULL DEFAULT 0,
  published_at TEXT,
  published_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
  created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  updated_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

CREATE TABLE exam_papers (
  id            INTEGER PRIMARY KEY,
  schedule_id   INTEGER NOT NULL REFERENCES exam_schedules(id) ON DELETE CASCADE,
  class_id      INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
  subject_id    INTEGER NOT NULL REFERENCES subjects(id),
  exam_date     TEXT NOT NULL,
  start_time    TEXT NOT NULL,
  end_time      TEXT NOT NULL,
  duration_min  INTEGER NOT NULL CHECK (duration_min > 0),
  room_id       INTEGER REFERENCES rooms(id) ON DELETE SET NULL,
  invigilator_id INTEGER REFERENCES teachers(id) ON DELETE SET NULL,
  instructions  TEXT,
  UNIQUE (schedule_id, class_id, subject_id),
  CHECK (end_time > start_time)
);
CREATE INDEX ix_exam_papers_date ON exam_papers(exam_date);

CREATE TABLE timetable_publications (
  id       INTEGER PRIMARY KEY,
  kind     TEXT NOT NULL CHECK (kind IN ('class','exam')),
  ref_id   INTEGER NOT NULL,
  version  INTEGER NOT NULL,
  action   TEXT NOT NULL CHECK (action IN ('published','updated','unpublished','archived')),
  user_id  INTEGER REFERENCES users(id) ON DELETE SET NULL,
  note     TEXT,
  at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE INDEX ix_pub_ref ON timetable_publications(kind, ref_id);

-- Event notices (published, changed, reassigned, conflicts). Staff see all; a teacher sees only notices addressed to them.
CREATE TABLE timetable_notices (
  id         INTEGER PRIMARY KEY,
  kind       TEXT NOT NULL,
  title      TEXT NOT NULL,
  message    TEXT NOT NULL,
  teacher_id INTEGER REFERENCES teachers(id) ON DELETE CASCADE,
  created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE INDEX ix_ttnotice_teacher ON timetable_notices(teacher_id);
