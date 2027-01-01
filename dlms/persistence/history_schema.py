"""Schema 14 separates recorded question identity from its nullable live link.

A saved answer is a historical fact, even after its question is removed. Only
the new live pointer participates in current recommendations. Never infer
identity from identical text, a reused row number, or a deleted source.
"""
TABLES = {
    "study_responses": (
        "event_id TEXT PRIMARY KEY NOT NULL, session_id TEXT NOT NULL, "
        "sequence INTEGER NOT NULL CHECK(sequence > 0), question_id INTEGER NOT NULL, "
        "ordinal INTEGER NOT NULL, kind TEXT NOT NULL, was_correct INTEGER, "
        "payload_json TEXT NOT NULL, saved_at TEXT NOT NULL, "
        "UNIQUE(session_id, sequence)",
        ("event_id", "session_id", "sequence", "question_id", "ordinal", "kind", "was_correct", "payload_json", "saved_at"),
        "session_id", "study_sessions", "id",
    ),
    "study_legacy_responses": (
        "id INTEGER PRIMARY KEY, quiz_id INTEGER, question_id INTEGER, "
        "attempt_id TEXT, session_id TEXT, mode TEXT, was_correct INTEGER, response_json TEXT, occurred_at TEXT",
        ("id", "quiz_id", "question_id", "attempt_id", "session_id", "mode", "was_correct", "response_json", "occurred_at"),
        "quiz_id", "quizzes", "id",
    ),
    "attempt_answers": (
        "id INTEGER PRIMARY KEY AUTOINCREMENT, attempt_id TEXT NOT NULL, question_id INTEGER NOT NULL, "
        "selected_labels TEXT, was_correct INTEGER NOT NULL",
        ("id", "attempt_id", "question_id", "selected_labels", "was_correct"),
        "owner_attempt_id", "attempts", "id",
    ),
    "missed_questions": (
        "id INTEGER PRIMARY KEY AUTOINCREMENT, attempt_id TEXT NOT NULL, question_id INTEGER, "
        "correct_letters TEXT, question_text TEXT, choices_text TEXT, selected_letters TEXT, "
        "selected_text TEXT, correct_text TEXT, attempt_question_number INTEGER, "
        "question_type TEXT DEFAULT 'choice', response_json TEXT",
        ("id", "attempt_id", "question_id", "correct_letters", "question_text", "choices_text", "selected_letters",
         "selected_text", "correct_text", "attempt_question_number", "question_type", "response_json"),
        "owner_attempt_id", "attempts", "id",
    ),
}
INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_study_responses_question ON study_responses(question_id, session_id, sequence)",
    "CREATE INDEX IF NOT EXISTS idx_study_legacy_event ON study_legacy_responses(attempt_id)",
    "CREATE INDEX IF NOT EXISTS idx_answers_attempt ON attempt_answers(attempt_id)",
    "CREATE INDEX IF NOT EXISTS idx_answers_question ON attempt_answers(question_id)",
    "CREATE INDEX IF NOT EXISTS idx_missed_questions_attempt_number ON missed_questions(attempt_id, attempt_question_number)",
    *(f"CREATE INDEX IF NOT EXISTS idx_{name}_live_question ON {name}(live_question_id)" for name in TABLES),
    *(f"CREATE INDEX IF NOT EXISTS idx_{name}_owner_attempt ON {name}(owner_attempt_id)" for name in ("attempt_answers", "missed_questions")),
)
EXAM_TABLES = {"attempt_answers", "missed_questions"}
LIVE_INDEXES = {f"idx_{name}_live_question" for name in TABLES} | {f"idx_{name}_owner_attempt" for name in EXAM_TABLES}


def _columns(conn, table):
    return {row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')}


def _expected_columns(table, existing):
    columns = TABLES[table][1]
    # Some historical installations persisted an additional response snapshot.
    # It is part of the saved evidence and must survive unchanged too.
    if table == "attempt_answers" and "response_json" in existing:
        columns += ("response_json",)
    return columns


# Exact structural contracts for historical fact tables. Nullable grade/payload
# fields in legacy rows are intentional; required keys and sequence constraints
# are not optional merely because a restored table has the right column names.
_REQUIRED_NOT_NULL = {
    "study_responses": {"event_id", "session_id", "sequence", "question_id", "ordinal", "kind", "payload_json", "saved_at"},
    "study_legacy_responses": set(),
    "attempt_answers": {"attempt_id", "owner_attempt_id", "question_id", "was_correct"},
    # Some old no-FK snapshots outlived their deleted attempts. Their
    # original reference remains evidence, but their owner stays NULL.
    "missed_questions": {"attempt_id"},
}
# Canonical declared affinities matter: a TEXT grade converts an integer
# false to the truthy string "0". Do not accept a restored table with merely
# the right names, keys and indexes. Free-form legacy snapshots can still
# contain their original BLOB/text storage; these are not grading authority.
_INTEGER_COLUMNS = {
    "study_responses": {"sequence", "question_id", "live_question_id", "ordinal", "was_correct"},
    "study_legacy_responses": {"id", "quiz_id", "question_id", "live_question_id", "was_correct"},
    "attempt_answers": {"id", "question_id", "live_question_id", "was_correct"},
    "missed_questions": {"id", "question_id", "live_question_id", "attempt_question_number"},
}
_POSITIVE_IDENTITIES = {
    "study_responses": {"sequence", "question_id", "live_question_id", "ordinal"},
    "study_legacy_responses": {"id", "quiz_id", "question_id", "live_question_id"},
    "attempt_answers": {"id", "question_id", "live_question_id"},
    "missed_questions": {"id", "question_id", "live_question_id", "attempt_question_number"},
}
_TEXT_IDENTITIES = {
    "study_responses": {"event_id", "session_id"},
    "study_legacy_responses": {"attempt_id", "session_id"},
    "attempt_answers": {"attempt_id", "owner_attempt_id"},
    "missed_questions": {"attempt_id", "owner_attempt_id"},
}
_NAMED_INDEXES = {
    "study_responses": {"idx_study_responses_question": ("question_id", "session_id", "sequence")},
    "study_legacy_responses": {"idx_study_legacy_event": ("attempt_id",)},
    "attempt_answers": {"idx_answers_attempt": ("attempt_id",), "idx_answers_question": ("question_id",)},
    "missed_questions": {"idx_missed_questions_attempt_number": ("attempt_id", "attempt_question_number")},
}


def _index_shape(conn, name):
    # Catalog identifiers may come from a restored database; quote them rather
    # than interpolating an untrusted spelling as SQL.
    quoted = name.replace('"', '""')
    return tuple((r[2], r[3], str(r[4]).upper()) for r in conn.execute(
        f'PRAGMA index_xinfo("{quoted}")') if r[5])


def _ascending_binary(columns):
    return tuple((column, 0, "BINARY") for column in columns)


def _validate_constraints(conn, table, info):
    from .schema_programs import _check_expressions, sql_tokens
    pk = "event_id" if table == "study_responses" else "id"
    if [(r[1], r[5]) for r in info.values() if r[5]] != [(pk, 1)] or str(info[pk][2]).upper() != ("TEXT" if pk == "event_id" else "INTEGER"):
        raise RuntimeError(f"DLMS history table {table} has invalid primary identity.")
    for name, column in info.items():
        expected_type = "INTEGER" if name in _INTEGER_COLUMNS[table] else "TEXT"
        if str(column[2]).upper() != expected_type:
            raise RuntimeError(f"DLMS history table {table} has invalid declared type for {name}.")
    if {name for name, r in info.items() if r[3]} != _REQUIRED_NOT_NULL[table]:
        raise RuntimeError(f"DLMS history table {table} has invalid required columns.")
    # Integer PRIMARY KEY preserves physical row identity. Exam record IDs
    # also retain AUTOINCREMENT so later attempts never reuse old row IDs.
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()[0]
    tokens = sql_tokens(sql)
    if ("autoincrement" in tokens) != (table in EXAM_TABLES):
        raise RuntimeError(f"DLMS history table {table} has invalid row identity allocation.")
    checks = list(_check_expressions(tokens))
    expected_checks = ([["sequence", ">", "0"]] if table == "study_responses" else
                       [["owner_attempt_id", "is", "not", "null", "or", "live_question_id", "is", "null"]]
                       if table == "missed_questions" else [])
    if checks != expected_checks:
        raise RuntimeError(f"DLMS history table {table} has invalid required CHECK constraint.")

    indexes = {r[1]: r for r in conn.execute(f'PRAGMA index_list("{table}")')}
    named = dict(_NAMED_INDEXES[table], **{f"idx_{table}_live_question": ("live_question_id",)})
    if table in EXAM_TABLES:
        named[f"idx_{table}_owner_attempt"] = ("owner_attempt_id",)
    for name, columns in named.items():
        row = indexes.get(name)
        if row is None or (row[2], row[3], row[4]) != (0, "c", 0) or _index_shape(conn, name) != _ascending_binary(columns):
            raise RuntimeError(f"DLMS history table {table} has invalid required index {name}.")
    if table == "study_responses":
        # SQLite affinity plus CHECK(sequence > 0) does not itself exclude
        # noninteger values. Keep valid incomplete/gapped histories intact,
        # but fail closed on malformed sequence values.
        if conn.execute("SELECT 1 FROM study_responses WHERE typeof(sequence) != 'integer' OR sequence < 1 LIMIT 1").fetchone():
            raise RuntimeError("DLMS Study history has invalid response sequence values.")
        for origin, columns in (("pk", ("event_id",)), ("u", ("session_id", "sequence"))):
            if not any(r[2] == 1 and r[3] == origin and r[4] == 0
                       and _index_shape(conn, name) == _ascending_binary(columns)
                       for name, r in indexes.items()):
                raise RuntimeError("DLMS Study history lacks unique event/response sequence identity.")


def _validate_fact_values(conn, table):
    """Check authoritative stored identity/grade values, not free-form text."""
    invalid = []
    for name in _POSITIVE_IDENTITIES[table]:
        invalid.append(f'''("{name}" IS NOT NULL AND (typeof("{name}") != 'integer' OR "{name}" < 1))''')
    for name in _TEXT_IDENTITIES[table]:
        invalid.append(f'''("{name}" IS NOT NULL AND (typeof("{name}") != 'text' OR length("{name}") = 0))''')
    if table != "missed_questions":
        invalid.append("(was_correct IS NOT NULL AND (typeof(was_correct) != 'integer' OR was_correct NOT IN (0,1)))")
    if table == "study_responses":
        invalid.append("(typeof(kind) != 'text' OR kind NOT IN ('response','ai_open','prompt_copy') OR (kind != 'response' AND was_correct IS NOT NULL))")
    if conn.execute(f'SELECT 1 FROM "{table}" WHERE '+" OR ".join(invalid)+" LIMIT 1").fetchone():
        raise RuntimeError(f"DLMS history table {table} has invalid identity or grade values.")



def validate(conn):
    for table, (_, _, owner, parent, parent_id) in TABLES.items():
        columns = _columns(conn, table)
        expected = {*_expected_columns(table, columns), "live_question_id"}
        if table in EXAM_TABLES:
            expected.add("owner_attempt_id")
        if columns != expected:
            raise RuntimeError(f"DLMS history table {table} has an unsupported shape.")
        fk = {(r[3], r[2], r[4], r[6]) for r in conn.execute(f'PRAGMA foreign_key_list("{table}")')}
        if fk != {("live_question_id", "questions", "id", "SET NULL"), (owner, parent, parent_id, "CASCADE")}:
            raise RuntimeError(f"DLMS history table {table} has invalid historical/live references.")
        info = {r[1]: r for r in conn.execute(f'PRAGMA table_info("{table}")')}
        _validate_constraints(conn, table, info)
        _validate_fact_values(conn, table)
        if info["live_question_id"][3] or info["question_id"][3] != int(table in {"study_responses", "attempt_answers"}):
            raise RuntimeError(f"DLMS history table {table} has invalid question nullability.")
        if table in EXAM_TABLES:
            if table == "attempt_answers" and not info["owner_attempt_id"][3]:
                raise RuntimeError(f"DLMS history table {table} is missing its verified attempt owner.")
            if table == "missed_questions" and conn.execute(
                    "SELECT 1 FROM missed_questions WHERE owner_attempt_id IS NULL AND live_question_id IS NOT NULL LIMIT 1").fetchone():
                raise RuntimeError("Detached historical miss cannot have a live question reference.")
            # An FK proves only that some attempt exists. Even a detached
            # or historically-null question must still belong to the exact
            # original attempt reference saved with the historical fact.
            public_match = ""
            if "attempt_id" in _columns(conn, "attempts"):
                public_match = """OR (
                    CAST(a.attempt_id AS TEXT)=CAST(t.attempt_id AS TEXT)
                    AND (SELECT count(*) FROM attempts candidate
                         WHERE CAST(candidate.id AS TEXT)=CAST(t.attempt_id AS TEXT)
                            OR CAST(candidate.attempt_id AS TEXT)=CAST(t.attempt_id AS TEXT))=1
                )"""
            linked_only = "t.owner_attempt_id IS NOT NULL AND " if table == "missed_questions" else ""
            invalid_owner = conn.execute(f'''SELECT 1 FROM "{table}" t WHERE {linked_only}NOT EXISTS (
                SELECT 1 FROM attempts a WHERE a.id=t.owner_attempt_id AND
                    (CAST(a.id AS TEXT)=CAST(t.attempt_id AS TEXT) {public_match})
                ) LIMIT 1''').fetchone()
            if invalid_owner:
                raise RuntimeError(f"DLMS history table {table} has conflicting historical attempt owner.")
        # Only the original numeric identity and owner can be a live link.
        wrong = conn.execute(f'''SELECT 1 FROM "{table}" t
            WHERE t.live_question_id IS NOT NULL AND (
                t.live_question_id IS NOT t.question_id OR
                NOT EXISTS (SELECT 1 FROM questions q WHERE q.id=t.live_question_id AND
                    q.quiz_id = {_owner_quiz(table, 't')})) LIMIT 1''').fetchone()
        if wrong:
            raise RuntimeError(f"DLMS history table {table} has conflicting live question identity.")


def _owner_quiz(table, alias, *, owner_reference=None):
    if table == "study_responses":
        return f"(SELECT quiz_id FROM study_sessions WHERE id={alias}.session_id)"
    if table == "study_legacy_responses":
        return f"{alias}.quiz_id"
    reference = owner_reference or f"{alias}.owner_attempt_id"
    return f"(SELECT quiz_id FROM attempts WHERE id={reference})"


def _attempt_owner_expression(conn, table):
    """Resolve the original recorded attempt reference without rewriting it."""
    parent_columns = _columns(conn, "attempts")
    original_fk = {r[4] for r in conn.execute(f'PRAGMA foreign_key_list("{table}")')
                   if r[3] == "attempt_id" and r[2] == "attempts"}
    if original_fk == {"id"}:
        condition = "CAST(a.id AS TEXT) = CAST(t.attempt_id AS TEXT)"
    elif original_fk == {"attempt_id"} and "attempt_id" in parent_columns:
        condition = "CAST(a.attempt_id AS TEXT) = CAST(t.attempt_id AS TEXT)"
    elif not original_fk:
        condition = "CAST(a.id AS TEXT) = CAST(t.attempt_id AS TEXT)"
        if "attempt_id" in parent_columns:
            condition += " OR CAST(a.attempt_id AS TEXT) = CAST(t.attempt_id AS TEXT)"
    else:
        raise RuntimeError(f"Historical attempt ownership in {table} is unsupported.")
    # The historic v2 missed-question rebuild intentionally had no parent
    # FK. Deleting its quiz/attempt could therefore leave a valid snapshot
    # with no owner. Retain that row detached, never guess or erase it.
    allow_detached = table == "missed_questions" and not original_fk
    invalid_count = "> 1" if allow_detached else "!= 1"
    if conn.execute(f"""SELECT 1 FROM "{table}" t WHERE
        (SELECT count(*) FROM attempts a WHERE {condition}) {invalid_count} LIMIT 1""").fetchone():
        raise RuntimeError(f"Historical attempt owner in {table} is missing or ambiguous; original history retained.")
    return f"(SELECT a.id FROM attempts a WHERE {condition})"


def _projection(columns):
    # Include storage classes: SQL equality alone can treat integer/real as
    # equal. Preserve exact historic column values and all rowids.
    return ", ".join(["rowid", *[f'"{col}"' for col in columns],
                      *[f'typeof("{col}")' for col in columns]])


def migrate(conn):
    """Run within bootstrap's single BEGIN IMMEDIATE with foreign keys ON."""
    if not conn.in_transaction or not conn.execute("PRAGMA foreign_keys").fetchone()[0]:
        raise RuntimeError("History migration requires an active foreign-key-aware transaction.")
    existing = {name: _columns(conn, name) for name in TABLES}
    if all("live_question_id" in columns for columns in existing.values()):
        validate(conn)
        return
    if any("live_question_id" in columns for columns in existing.values()):
        raise RuntimeError("Incomplete DLMS history migration; no records changed.")
    for table, columns in existing.items():
        if columns != set(_expected_columns(table, columns)):
            raise RuntimeError(f"Unknown historical columns in {table}; the migration will not discard them.")

    for table, (definition, _, owner, parent, parent_id) in TABLES.items():
        old_columns = _expected_columns(table, existing[table])
        if "response_json" in old_columns and table == "attempt_answers":
            definition += ", response_json TEXT"
        # Table constraints must follow columns; UNIQUE is in the Study DDL.
        unique = ", UNIQUE(session_id, sequence)" if table == "study_responses" else ""
        if unique:
            definition = definition.removesuffix(unique)
        new = f"{table}_v14_new"
        # Preserve the high-water mark for legacy integer AUTOINCREMENT IDs.
        seq = (conn.execute("SELECT seq FROM sqlite_sequence WHERE name=?", (table,)).fetchone()
               if conn.execute("SELECT 1 FROM sqlite_master WHERE name='sqlite_sequence'").fetchone() else None)
        owner_reference = _attempt_owner_expression(conn, table) if table in EXAM_TABLES else None
        owner_column = ("owner_attempt_id TEXT," if table == "missed_questions" else
                        "owner_attempt_id TEXT NOT NULL," if owner_reference else "")
        detached_check = "CHECK(owner_attempt_id IS NOT NULL OR live_question_id IS NULL)," if table == "missed_questions" else ""
        conn.execute(f'''CREATE TABLE "{new}" ({definition},
            live_question_id INTEGER, {owner_column} {unique.lstrip(', ') + ',' if unique else ''} {detached_check}
            FOREIGN KEY({owner}) REFERENCES {parent}({parent_id}) ON DELETE CASCADE,
            FOREIGN KEY(live_question_id) REFERENCES questions(id) ON DELETE SET NULL)''')
        names = ", ".join(f'"{name}"' for name in old_columns)
        selected = ", ".join(f't."{name}"' for name in old_columns)
        # A historical ID gains a live pointer only if the *same owning quiz*
        # still contains it. A missing or mismatched question remains a fact.
        owner_name = ", owner_attempt_id" if owner_reference else ""
        owner_value = ", " + owner_reference if owner_reference else ""
        conn.execute(f'''INSERT INTO "{new}" (rowid, {names}, live_question_id{owner_name})
            SELECT t.rowid, {selected}, (SELECT q.id FROM questions q
                WHERE q.id=t.question_id AND q.quiz_id={_owner_quiz(table, 't', owner_reference=owner_reference)}){owner_value}
            FROM "{table}" t''')
        projection = _projection(old_columns)
        for first, second in ((table, new), (new, table)):
            if conn.execute(f'SELECT {projection} FROM "{first}" EXCEPT SELECT {projection} FROM "{second}" LIMIT 1').fetchone():
                raise RuntimeError(f"Historical row verification failed for {table}.")
        if conn.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0] != conn.execute(f'SELECT count(*) FROM "{new}"').fetchone()[0]:
            raise RuntimeError(f"Historical row count verification failed for {table}.")
        conn.execute(f'DROP TABLE "{table}"')
        conn.execute(f'ALTER TABLE "{new}" RENAME TO "{table}"')
        if seq is not None and table in {"attempt_answers", "missed_questions"}:
            current = conn.execute("SELECT seq FROM sqlite_sequence WHERE name=?", (table,)).fetchone()
            if current is None:
                conn.execute("INSERT INTO sqlite_sequence(name,seq) VALUES (?,?)", (table, seq[0]))
            elif current[0] < seq[0]:
                conn.execute("UPDATE sqlite_sequence SET seq=? WHERE name=?", (seq[0], table))
    for index in INDEXES:
        conn.execute(index)
    validate(conn)
    if conn.execute("PRAGMA foreign_key_check").fetchone():
        raise RuntimeError("Foreign-key validation failed after history migration.")
