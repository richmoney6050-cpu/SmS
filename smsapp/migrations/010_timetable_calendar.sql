CREATE TABLE timetable_periods (
  id         INTEGER PRIMARY KEY,
  label      TEXT NOT NULL,
  start_time TEXT NOT NULL,
  end_time   TEXT NOT NULL,
  is_break   INTEGER NOT NULL DEFAULT 0 CHECK (is_break IN (0,1)),
  sort_order INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE timetable_slots (
  id         INTEGER PRIMARY KEY,
  class_id   INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
  weekday    INTEGER NOT NULL CHECK (weekday BETWEEN 1 AND 7),
  period_id  INTEGER NOT NULL REFERENCES timetable_periods(id) ON DELETE CASCADE,
  subject_id INTEGER NOT NULL REFERENCES subjects(id),
  teacher_id INTEGER REFERENCES teachers(id),
  room       TEXT,
  UNIQUE (class_id, weekday, period_id)
);
-- A teacher can only be in one place at a time.
CREATE UNIQUE INDEX uq_slot_teacher_time ON timetable_slots(teacher_id, weekday, period_id) WHERE teacher_id IS NOT NULL;
CREATE TABLE calendar_events (
  id          INTEGER PRIMARY KEY,
  title       TEXT NOT NULL,
  description TEXT,
  kind        TEXT NOT NULL DEFAULT 'event' CHECK (kind IN ('event','holiday','exam','meeting','deadline')),
  start_date  TEXT NOT NULL,
  end_date    TEXT NOT NULL,
  created_by  INTEGER REFERENCES users(id),
  created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE INDEX idx_calendar_start ON calendar_events(start_date);
