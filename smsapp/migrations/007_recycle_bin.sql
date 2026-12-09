-- Recycle bin: a deleted student is kept (with attendance, marks and other linked rows) as a JSON snapshot so a
-- mistaken deletion can be undone. Additive only.
CREATE TABLE recycle_bin (
  id          INTEGER PRIMARY KEY,
  entity      TEXT NOT NULL,
  entity_id   INTEGER NOT NULL,
  label       TEXT NOT NULL,
  payload     TEXT NOT NULL,
  deleted_by  INTEGER,
  deleted_at  TEXT NOT NULL,
  restored_at TEXT
);
