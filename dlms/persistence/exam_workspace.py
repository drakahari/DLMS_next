'''Durable identity for web and Desktop browser Exam submissions.'''

import re


COLUMNS = {"exam_workspace": {"id", "generation", "replaced"}}


def migrate(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS exam_workspace (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        generation TEXT NOT NULL,
        replaced INTEGER NOT NULL DEFAULT 0
    )''')
    conn.execute("INSERT OR IGNORE INTO exam_workspace VALUES (1, lower(hex(randomblob(16))), 0)")


def state(cur):
    return cur.execute("SELECT generation, replaced FROM exam_workspace WHERE id = 1").fetchone()


def valid_rows(rows):
    return (len(rows) == 1 and len(rows[0]) == 3 and type(rows[0][0]) is int and rows[0][0] == 1
            and isinstance(rows[0][1], str) and re.fullmatch("[0-9a-f]{32}", rows[0][1]) is not None
            and type(rows[0][2]) is int and rows[0][2] in (0, 1))


def validate(conn):
    rows = conn.execute("SELECT id, generation, replaced FROM exam_workspace").fetchall()
    if not valid_rows(rows):
        raise RuntimeError("DLMS Exam workspace state is incomplete or invalid. Restore a verified backup.")


def replace(conn):
    # The replacement and its identity belong to the same promoted snapshot.
    conn.execute("UPDATE exam_workspace SET generation = lower(hex(randomblob(16))), replaced = 1 WHERE id = 1")


def accepts(cur, supplied):
    generation, replaced = state(cur)
    # Older players were previously accepted without a generation. That cannot
    # establish safety after a restore or clear; refreshed players have a token.
    return supplied == generation or (supplied is None and not replaced)
