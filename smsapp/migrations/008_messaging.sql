-- Parent communication: guardians (several per student), published results, and the message log. Additive only.
CREATE TABLE guardians (
  id                  INTEGER PRIMARY KEY,
  student_id          INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
  full_name           TEXT NOT NULL,
  relationship        TEXT NOT NULL DEFAULT 'Guardian',
  phone               TEXT NOT NULL DEFAULT '',
  whatsapp_phone      TEXT NOT NULL DEFAULT '',
  email               TEXT NOT NULL DEFAULT '',
  is_primary          INTEGER NOT NULL DEFAULT 0 CHECK (is_primary IN (0,1)),
  is_emergency        INTEGER NOT NULL DEFAULT 0 CHECK (is_emergency IN (0,1)),
  can_receive_results INTEGER NOT NULL DEFAULT 1 CHECK (can_receive_results IN (0,1)),
  created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  updated_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE INDEX ix_guardians_student ON guardians(student_id);
CREATE UNIQUE INDEX uq_guardian_primary ON guardians(student_id) WHERE is_primary = 1;

-- Existing single guardian of every student becomes that student's primary guardian (nothing is removed).
INSERT INTO guardians(student_id, full_name, relationship, phone, is_primary)
SELECT id, CASE WHEN guardian_name = '' THEN 'Parent/Guardian' ELSE guardian_name END, 'Guardian', guardian_contact, 1
FROM students WHERE guardian_name <> '' OR guardian_contact <> '';

-- Keep the primary guardian in step when code still writes students.guardian_name / guardian_contact.
CREATE TRIGGER trg_students_guardian_ins AFTER INSERT ON students
WHEN NEW.guardian_name <> '' OR NEW.guardian_contact <> ''
BEGIN
  INSERT OR IGNORE INTO guardians(student_id, full_name, relationship, phone, is_primary)
  VALUES (NEW.id, CASE WHEN NEW.guardian_name = '' THEN 'Parent/Guardian' ELSE NEW.guardian_name END, 'Guardian', NEW.guardian_contact, 1);
END;
CREATE TRIGGER trg_students_guardian_upd AFTER UPDATE OF guardian_name, guardian_contact ON students
WHEN NEW.guardian_name <> '' OR NEW.guardian_contact <> ''
BEGIN
  UPDATE guardians SET full_name = CASE WHEN NEW.guardian_name = '' THEN full_name ELSE NEW.guardian_name END,
         phone = NEW.guardian_contact, updated_at = strftime('%Y-%m-%dT%H:%M:%SZ','now')
   WHERE student_id = NEW.id AND is_primary = 1;
  INSERT OR IGNORE INTO guardians(student_id, full_name, relationship, phone, is_primary)
  SELECT NEW.id, CASE WHEN NEW.guardian_name = '' THEN 'Parent/Guardian' ELSE NEW.guardian_name END, 'Guardian', NEW.guardian_contact, 1
  WHERE NOT EXISTS (SELECT 1 FROM guardians WHERE student_id = NEW.id AND is_primary = 1);
END;

-- Results become visible to parents (and can be sent) only after a class's results are published for an examination.
CREATE TABLE exam_publications (
  id             INTEGER PRIMARY KEY,
  examination_id INTEGER NOT NULL REFERENCES examinations(id) ON DELETE CASCADE,
  class_id       INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
  published_by   INTEGER REFERENCES users(id) ON DELETE SET NULL,
  published_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  UNIQUE (examination_id, class_id)
);

CREATE TABLE messages (
  id             INTEGER PRIMARY KEY,
  examination_id INTEGER REFERENCES examinations(id) ON DELETE SET NULL,
  student_id     INTEGER REFERENCES students(id) ON DELETE SET NULL,
  guardian_id    INTEGER REFERENCES guardians(id) ON DELETE SET NULL,
  student_name   TEXT NOT NULL DEFAULT '',
  guardian_name  TEXT NOT NULL DEFAULT '',
  class_name     TEXT NOT NULL DEFAULT '',
  exam_name      TEXT NOT NULL DEFAULT '',
  channel        TEXT NOT NULL CHECK (channel IN ('sms','whatsapp')),
  to_phone       TEXT NOT NULL DEFAULT '',
  body           TEXT NOT NULL,
  status         TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','sending','sent','delivered','read','failed','invalid_number','missing_contact')),
  provider       TEXT NOT NULL DEFAULT '',
  provider_ref   TEXT,
  error          TEXT,
  attempts       INTEGER NOT NULL DEFAULT 0,
  created_by     INTEGER REFERENCES users(id) ON DELETE SET NULL,
  created_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  sent_at        TEXT,
  delivered_at   TEXT,
  read_at        TEXT,
  updated_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
-- One message per exam, student, guardian and channel: re-sending updates the same row, so nobody is texted twice by accident.
CREATE UNIQUE INDEX uq_message_once ON messages(examination_id, student_id, guardian_id, channel) WHERE examination_id IS NOT NULL;
CREATE INDEX ix_messages_status ON messages(status);
CREATE INDEX ix_messages_ref ON messages(provider, provider_ref);
