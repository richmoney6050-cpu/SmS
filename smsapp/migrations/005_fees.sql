-- Fees & Dues Management. Purely additive: no existing table is changed or dropped.
-- All money is stored as whole pesewas (integer) so totals never suffer rounding errors.

CREATE TABLE fee_categories (
  id          INTEGER PRIMARY KEY,
  name        TEXT NOT NULL UNIQUE COLLATE NOCASE,
  description TEXT,
  is_active   INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0,1)),
  created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

-- A standard fee: category + year + term + class (class_id NULL means every class).
CREATE TABLE fee_structures (
  id           INTEGER PRIMARY KEY,
  category_id  INTEGER NOT NULL REFERENCES fee_categories(id) ON DELETE RESTRICT,
  year_id      INTEGER NOT NULL REFERENCES academic_years(id) ON DELETE RESTRICT,
  term_id      INTEGER NOT NULL REFERENCES academic_terms(id) ON DELETE RESTRICT,
  class_id     INTEGER REFERENCES classes(id) ON DELETE RESTRICT,
  amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
  due_date     TEXT,
  is_active    INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0,1)),
  created_by   INTEGER REFERENCES users(id) ON DELETE SET NULL,
  created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  updated_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE UNIQUE INDEX uq_fee_structure ON fee_structures(category_id, term_id, IFNULL(class_id, 0));

-- An extra, one-off charge with its own deadline (class or chosen students).
CREATE TABLE fee_dues (
  id           INTEGER PRIMARY KEY,
  title        TEXT NOT NULL,
  category_id  INTEGER REFERENCES fee_categories(id) ON DELETE RESTRICT,
  year_id      INTEGER NOT NULL REFERENCES academic_years(id) ON DELETE RESTRICT,
  term_id      INTEGER NOT NULL REFERENCES academic_terms(id) ON DELETE RESTRICT,
  amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
  due_date     TEXT,
  note         TEXT,
  is_active    INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0,1)),
  created_by   INTEGER REFERENCES users(id) ON DELETE SET NULL,
  created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

-- What one student actually owes. The amount is a snapshot: changing a fee structure later never rewrites it.
CREATE TABLE student_charges (
  id           INTEGER PRIMARY KEY,
  student_id   INTEGER NOT NULL REFERENCES students(id) ON DELETE RESTRICT,
  structure_id INTEGER REFERENCES fee_structures(id) ON DELETE RESTRICT,
  due_id       INTEGER REFERENCES fee_dues(id) ON DELETE RESTRICT,
  category_id  INTEGER REFERENCES fee_categories(id) ON DELETE RESTRICT,
  year_id      INTEGER NOT NULL REFERENCES academic_years(id) ON DELETE RESTRICT,
  term_id      INTEGER NOT NULL REFERENCES academic_terms(id) ON DELETE RESTRICT,
  class_id     INTEGER REFERENCES classes(id) ON DELETE RESTRICT,
  description  TEXT NOT NULL,
  amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
  due_date     TEXT,
  status       TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','cancelled')),
  cancel_reason TEXT,
  created_by   INTEGER REFERENCES users(id) ON DELETE SET NULL,
  created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  CHECK ((structure_id IS NOT NULL) + (due_id IS NOT NULL) <= 1)
);
CREATE UNIQUE INDEX uq_charge_structure ON student_charges(student_id, structure_id) WHERE structure_id IS NOT NULL AND status = 'active';
CREATE UNIQUE INDEX uq_charge_due ON student_charges(student_id, due_id) WHERE due_id IS NOT NULL AND status = 'active';
CREATE INDEX ix_charge_student ON student_charges(student_id, status);
CREATE INDEX ix_charge_scope ON student_charges(year_id, term_id, class_id);

-- Money received. Rows are never edited or deleted: a mistake is reversed, then re-entered.
CREATE TABLE payments (
  id             INTEGER PRIMARY KEY,
  receipt_no     TEXT NOT NULL UNIQUE,
  student_id     INTEGER NOT NULL REFERENCES students(id) ON DELETE RESTRICT,
  amount_cents   INTEGER NOT NULL CHECK (amount_cents > 0),
  method         TEXT NOT NULL CHECK (method IN ('cash','mtn_momo','telecel_cash','at_money','bank_transfer')),
  reference      TEXT,
  paid_on        TEXT NOT NULL,
  note           TEXT,
  year_id        INTEGER REFERENCES academic_years(id) ON DELETE RESTRICT,
  term_id        INTEGER REFERENCES academic_terms(id) ON DELETE RESTRICT,
  class_id       INTEGER REFERENCES classes(id) ON DELETE RESTRICT,
  balance_before_cents INTEGER NOT NULL,
  balance_after_cents  INTEGER NOT NULL,
  status         TEXT NOT NULL DEFAULT 'valid' CHECK (status IN ('valid','reversed')),
  idem_key       TEXT UNIQUE,
  recorded_by    INTEGER REFERENCES users(id) ON DELETE SET NULL,
  recorded_by_name TEXT NOT NULL,
  created_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE UNIQUE INDEX uq_payment_reference ON payments(method, reference COLLATE NOCASE) WHERE status = 'valid' AND reference IS NOT NULL;
CREATE INDEX ix_payment_student ON payments(student_id, status);
CREATE INDEX ix_payment_date ON payments(paid_on, status);

-- Which charge each valid payment settled. Rebuilt for the student after every change, so it always matches the books.
CREATE TABLE payment_allocations (
  id           INTEGER PRIMARY KEY,
  payment_id   INTEGER NOT NULL REFERENCES payments(id) ON DELETE CASCADE,
  charge_id    INTEGER NOT NULL REFERENCES student_charges(id) ON DELETE CASCADE,
  amount_cents INTEGER NOT NULL CHECK (amount_cents > 0)
);
CREATE INDEX ix_alloc_charge ON payment_allocations(charge_id);
CREATE INDEX ix_alloc_payment ON payment_allocations(payment_id);

-- Part of a valid payment that settled no charge. It stays on the student's account as credit.
CREATE TABLE student_credits (
  id           INTEGER PRIMARY KEY,
  student_id   INTEGER NOT NULL REFERENCES students(id) ON DELETE RESTRICT,
  payment_id   INTEGER NOT NULL UNIQUE REFERENCES payments(id) ON DELETE CASCADE,
  amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
  created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE INDEX ix_credit_student ON student_credits(student_id);

CREATE TABLE receipts (
  id          INTEGER PRIMARY KEY,
  receipt_no  TEXT NOT NULL UNIQUE,
  payment_id  INTEGER NOT NULL UNIQUE REFERENCES payments(id) ON DELETE RESTRICT,
  issued_by   INTEGER REFERENCES users(id) ON DELETE SET NULL,
  issued_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

CREATE TABLE payment_reversals (
  id          INTEGER PRIMARY KEY,
  payment_id  INTEGER NOT NULL UNIQUE REFERENCES payments(id) ON DELETE RESTRICT,
  reason      TEXT NOT NULL,
  reversed_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
  reversed_by_name TEXT NOT NULL,
  reversed_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

-- Discounts, waivers and scholarships reduce what one charge asks of the student.
CREATE TABLE fee_adjustments (
  id           INTEGER PRIMARY KEY,
  student_id   INTEGER NOT NULL REFERENCES students(id) ON DELETE RESTRICT,
  charge_id    INTEGER NOT NULL REFERENCES student_charges(id) ON DELETE RESTRICT,
  kind         TEXT NOT NULL CHECK (kind IN ('discount','waiver','scholarship')),
  amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
  reason       TEXT NOT NULL,
  status       TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','cancelled')),
  created_by   INTEGER REFERENCES users(id) ON DELETE SET NULL,
  created_by_name TEXT NOT NULL,
  created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  cancelled_at TEXT
);
CREATE INDEX ix_adj_charge ON fee_adjustments(charge_id, status);

CREATE TABLE fee_audit_logs (
  id          INTEGER PRIMARY KEY,
  user_id     INTEGER REFERENCES users(id) ON DELETE SET NULL,
  actor_name  TEXT NOT NULL,
  action      TEXT NOT NULL,
  entity_type TEXT,
  entity_id   TEXT,
  student_id  INTEGER REFERENCES students(id) ON DELETE SET NULL,
  details     TEXT,
  ip          TEXT,
  created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE INDEX ix_fee_audit_created ON fee_audit_logs(id);
CREATE INDEX ix_fee_audit_student ON fee_audit_logs(student_id);

CREATE TABLE fee_counters (
  name  TEXT PRIMARY KEY,
  value INTEGER NOT NULL
);

-- One row per active charge with what has been waived and settled so far.
CREATE VIEW v_charges AS
SELECT c.id AS charge_id, c.student_id, c.year_id, c.term_id, c.class_id, c.category_id, c.structure_id, c.due_id,
       c.description, c.due_date, c.amount_cents AS gross_cents,
       IFNULL((SELECT SUM(x.amount_cents) FROM fee_adjustments x WHERE x.charge_id = c.id AND x.status = 'active'), 0) AS waived_cents,
       IFNULL((SELECT SUM(a.amount_cents) FROM payment_allocations a WHERE a.charge_id = c.id), 0) AS paid_cents
FROM student_charges c WHERE c.status = 'active';

INSERT INTO fee_categories(name, description) VALUES
  ('Tuition Fees', 'Main termly school fees'),
  ('PTA Dues', 'Parent-Teacher Association dues'),
  ('ICT Fees', 'Computer lab and ICT'),
  ('Examination Fees', 'Examination and assessment costs'),
  ('Sports Fees', 'Sports and games'),
  ('Development Levies', 'School development levy'),
  ('Other Approved Charges', 'Any other charge approved by the school');
