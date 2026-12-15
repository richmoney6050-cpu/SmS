-- Report card workflow: approval status, frozen versions, conduct ratings, promotion, verification codes.
CREATE TABLE report_card_status (
  id              INTEGER PRIMARY KEY,
  student_id      INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
  examination_id  INTEGER NOT NULL REFERENCES examinations(id) ON DELETE CASCADE,
  status          TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','awaiting_approval','approved','published','revised')),
  version         INTEGER NOT NULL DEFAULT 1,
  reference       TEXT NOT NULL UNIQUE,
  verify_code     TEXT NOT NULL UNIQUE,
  data_hash       TEXT NOT NULL,
  generated_at    TEXT NOT NULL,
  generated_by    INTEGER REFERENCES users(id) ON DELETE SET NULL,
  submitted_at    TEXT,
  submitted_by    INTEGER REFERENCES users(id) ON DELETE SET NULL,
  approved_at     TEXT,
  approved_by     INTEGER REFERENCES users(id) ON DELETE SET NULL,
  published_at    TEXT,
  stale           INTEGER NOT NULL DEFAULT 0 CHECK (stale IN (0,1)),
  UNIQUE (student_id, examination_id)
);

-- Every generated version is kept. The snapshot is the frozen content of that version.
CREATE TABLE report_card_versions (
  id             INTEGER PRIMARY KEY,
  student_id     INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
  examination_id INTEGER NOT NULL REFERENCES examinations(id) ON DELETE CASCADE,
  version        INTEGER NOT NULL,
  status         TEXT NOT NULL,
  snapshot       TEXT NOT NULL,
  data_hash      TEXT NOT NULL,
  created_at     TEXT NOT NULL,
  created_by     INTEGER REFERENCES users(id) ON DELETE SET NULL,
  approved_at    TEXT,
  approved_by    INTEGER REFERENCES users(id) ON DELETE SET NULL,
  UNIQUE (student_id, examination_id, version)
);

-- Conduct and skills are entered by teachers only. A missing row means "not rated".
CREATE TABLE report_conduct (
  id             INTEGER PRIMARY KEY,
  student_id     INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
  examination_id INTEGER NOT NULL REFERENCES examinations(id) ON DELETE CASCADE,
  trait          TEXT NOT NULL,
  rating         INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
  entered_by     INTEGER REFERENCES users(id) ON DELETE SET NULL,
  updated_at     TEXT NOT NULL,
  UNIQUE (student_id, examination_id, trait)
);

-- Promotion decision and next-term date are entered by staff and never inferred.
CREATE TABLE report_extras (
  student_id       INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
  examination_id   INTEGER NOT NULL REFERENCES examinations(id) ON DELETE CASCADE,
  promotion_status TEXT CHECK (promotion_status IS NULL OR promotion_status IN ('promoted','repeat','probation','graduated','pending')),
  promoted_to      TEXT,
  reopening_date   TEXT,
  updated_by       INTEGER REFERENCES users(id) ON DELETE SET NULL,
  updated_at       TEXT NOT NULL,
  PRIMARY KEY (student_id, examination_id)
);
