"""Thin PostgreSQL access for the supply-switch / inventory / print-order
workflow. Every function takes an open connection so services can compose
multiple statements into one transaction."""

from uuid import uuid4

from psycopg.types.json import Jsonb


# ---------------------------------------------------------------------------
# Model switch evaluations
# ---------------------------------------------------------------------------

EVAL_SUMMARY = (
    "id, dataset_id, created_by, current_power, candidate_power, threshold, "
    "total_demand, switch_allowed, decision, decision_note, decided_by, "
    "decided_at, created_at"
)


def insert_evaluation(conn, *, dataset_id, actor_id, current_power, candidate_power,
                      threshold, total_demand, payload, switch_allowed):
    evaluation_id = uuid4()
    row = conn.execute(
        """INSERT INTO supply_switch_evaluations
               (id, dataset_id, created_by, current_power, candidate_power,
                threshold, total_demand, payload, switch_allowed)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
           RETURNING *""",
        (evaluation_id, dataset_id, actor_id, current_power, candidate_power,
         threshold, total_demand, Jsonb(payload), switch_allowed),
    ).fetchone()
    return row


def get_evaluation(conn, evaluation_id):
    return conn.execute(
        "SELECT * FROM supply_switch_evaluations WHERE id=%s", (evaluation_id,),
    ).fetchone()


def list_evaluations(conn, limit, offset):
    return conn.execute(
        f"SELECT {EVAL_SUMMARY} FROM supply_switch_evaluations "
        "ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
        (limit, offset),
    ).fetchall()


def set_decision(conn, evaluation_id, reviewer_id, verdict, note):
    return conn.execute(
        """UPDATE supply_switch_evaluations
              SET decision=%s, decision_note=%s, decided_by=%s, decided_at=now()
            WHERE id=%s RETURNING *""",
        (verdict, note, reviewer_id, evaluation_id),
    ).fetchone()


# ---------------------------------------------------------------------------
# Inventory counts and corrections
# ---------------------------------------------------------------------------

def next_revision(conn, dataset_id):
    row = conn.execute(
        "SELECT COALESCE(MAX(revision), 0) + 1 AS next_revision "
        "FROM inventory_counts WHERE dataset_id=%s",
        (dataset_id,),
    ).fetchone()
    return int(row["next_revision"])


def insert_count(conn, *, dataset_id, revision, kind, total_demand, note, actor_id):
    count_id = uuid4()
    row = conn.execute(
        """INSERT INTO inventory_counts
               (id, dataset_id, revision, kind, total_demand, note, created_by)
           VALUES (%s,%s,%s,%s,%s,%s,%s)
           RETURNING id, dataset_id, revision, kind, total_demand, note,
                     created_by, created_at""",
        (count_id, dataset_id, revision, kind, total_demand, note, actor_id),
    ).fetchone()
    return row


def insert_count_items(conn, count_id, items):
    with conn.cursor() as cursor:
        cursor.executemany(
            """INSERT INTO inventory_count_items
                   (count_id, stop_id, station, demand_lower, demand_upper)
               VALUES (%s,%s,%s,%s,%s)""",
            [(count_id, item["stop_id"], item.get("station", ""),
              item["demand_lower"], item["demand_upper"]) for item in items],
        )


def list_items(conn, count_id):
    return conn.execute(
        """SELECT stop_id, station, demand_lower, demand_upper
             FROM inventory_count_items WHERE count_id=%s ORDER BY id""",
        (count_id,),
    ).fetchall()


def get_count(conn, count_id):
    return conn.execute(
        """SELECT id, dataset_id, revision, kind, total_demand, note,
                  created_by, created_at
             FROM inventory_counts WHERE id=%s""",
        (count_id,),
    ).fetchone()


def list_counts(conn, dataset_id, limit, offset):
    return conn.execute(
        """SELECT id, dataset_id, revision, kind, total_demand, note,
                  created_by, created_at
             FROM inventory_counts WHERE dataset_id=%s
             ORDER BY revision DESC, id DESC LIMIT %s OFFSET %s""",
        (dataset_id, limit, offset),
    ).fetchall()


def latest_count(conn, dataset_id):
    return conn.execute(
        """SELECT id, dataset_id, revision, kind, total_demand, note,
                  created_by, created_at
             FROM inventory_counts WHERE dataset_id=%s
             ORDER BY revision DESC, id DESC LIMIT 1""",
        (dataset_id,),
    ).fetchone()


def upsert_state(conn, dataset_id, count_id, revision):
    conn.execute(
        """INSERT INTO batch_inventory_state (dataset_id, latest_count_id, latest_revision, updated_at)
           VALUES (%s,%s,%s,now())
           ON CONFLICT (dataset_id) DO UPDATE
             SET latest_count_id=EXCLUDED.latest_count_id,
                 latest_revision=EXCLUDED.latest_revision,
                 updated_at=now()""",
        (dataset_id, count_id, revision),
    )


def latest_state(conn, dataset_id):
    return conn.execute(
        "SELECT * FROM batch_inventory_state WHERE dataset_id=%s", (dataset_id,),
    ).fetchone()


def cascade_pending_to_revalidation(conn, dataset_id):
    """Correction cascade: unaccepted orders wait for the latest count;
    already accepted orders are deliberately untouched (they print the
    original version)."""
    rows = conn.execute(
        """UPDATE print_orders SET status='awaiting_revalidation', updated_at=now()
            WHERE dataset_id=%s AND status='pending'
            RETURNING id""",
        (dataset_id,),
    ).fetchall()
    return [str(row["id"]) for row in rows]


# ---------------------------------------------------------------------------
# Print orders and acceptances (the 接印 ledger)
# ---------------------------------------------------------------------------

ORDER_COLUMNS = (
    "id, dataset_id, run_id, evaluation_id, order_ref, model_version, status, "
    "items, gate_snapshot, validated_revision, created_by, created_at, updated_at"
)


def insert_order(conn, *, dataset_id, actor_id, model_version, items,
                 run_id=None, evaluation_id=None, order_ref=None,
                 status="pending", gate_snapshot=None, validated_revision=None):
    order_id = uuid4()
    row = conn.execute(
        f"""INSERT INTO print_orders
               (id, dataset_id, run_id, evaluation_id, order_ref, model_version,
                status, items, gate_snapshot, validated_revision, created_by)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
           RETURNING {ORDER_COLUMNS}""",
        (order_id, dataset_id, run_id, evaluation_id, order_ref, model_version,
         status, Jsonb(items), Jsonb(gate_snapshot) if gate_snapshot is not None else None,
         validated_revision, actor_id),
    ).fetchone()
    return row


def get_order(conn, order_id, lock=False):
    statement = f"SELECT {ORDER_COLUMNS} FROM print_orders WHERE id=%s"
    if lock:
        statement += " FOR UPDATE"
    return conn.execute(statement, (order_id,)).fetchone()


def list_orders(conn, dataset_id=None, status=None, limit=30, offset=0):
    where, args = [], []
    if dataset_id is not None:
        where.append("dataset_id=%s")
        args.append(dataset_id)
    if status is not None:
        where.append("status=%s")
        args.append(status)
    query = f"SELECT {ORDER_COLUMNS} FROM print_orders"
    if where:
        query += " WHERE " + " AND ".join(where)
    query += " ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s"
    args.extend((limit, offset))
    return conn.execute(query, args).fetchall()


def mark_accepted(conn, order_id, gate_snapshot, validated_revision):
    return conn.execute(
        """UPDATE print_orders
              SET status='accepted', gate_snapshot=%s, validated_revision=%s,
                  updated_at=now()
            WHERE id=%s RETURNING """ + ORDER_COLUMNS,
        (Jsonb(gate_snapshot), validated_revision, order_id),
    ).fetchone()


def insert_acceptance(conn, *, acceptance_id, credential_code, order_id, dataset_id,
                       actor_id, idempotency_key, model_version, revalidated,
                       gate_snapshot, ledger_seq):
    return conn.execute(
        """INSERT INTO print_acceptances
               (id, credential_code, print_order_id, dataset_id, actor_id,
                idempotency_key, model_version, revalidated, gate_snapshot,
                ledger_seq)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
           RETURNING id, credential_code, print_order_id, dataset_id, actor_id,
                     idempotency_key, model_version, revalidated, created_at, ledger_seq""",
        (acceptance_id, credential_code, order_id, dataset_id, actor_id,
         idempotency_key, model_version, revalidated, Jsonb(gate_snapshot), ledger_seq),
    ).fetchone()


def get_acceptance_by_order(conn, order_id):
    return conn.execute(
        """SELECT id, credential_code, print_order_id, dataset_id, actor_id,
                  idempotency_key, model_version, revalidated, gate_snapshot,
                  ledger_seq, created_at
             FROM print_acceptances WHERE print_order_id=%s""",
        (order_id,),
    ).fetchone()


def get_acceptance_by_key(conn, actor_id, idempotency_key):
    if not idempotency_key:
        return None
    return conn.execute(
        """SELECT id, credential_code, print_order_id, dataset_id, actor_id,
                  idempotency_key, model_version, revalidated, gate_snapshot,
                  ledger_seq, created_at
             FROM print_acceptances WHERE actor_id=%s AND idempotency_key=%s""",
        (actor_id, idempotency_key),
    ).fetchone()


# ---------------------------------------------------------------------------
# Append-only batch ledger (入账顺序)
# ---------------------------------------------------------------------------

def insert_ledger(conn, *, dataset_id, entry_type, ref_id, actor_id, payload):
    return conn.execute(
        """INSERT INTO supply_ledger (dataset_id, entry_type, ref_id, actor_id, payload)
           VALUES (%s,%s,%s,%s,%s) RETURNING seq, created_at""",
        (dataset_id, entry_type, str(ref_id), actor_id, Jsonb(payload or {})),
    ).fetchone()


def list_ledger(conn, dataset_id, limit=100):
    return conn.execute(
        """SELECT l.seq, l.dataset_id, l.entry_type, l.ref_id, l.actor_id,
                  l.payload, l.created_at, u.username AS actor
             FROM supply_ledger l
             LEFT JOIN users u ON u.id=l.actor_id
            WHERE l.dataset_id=%s ORDER BY l.seq DESC LIMIT %s""",
        (dataset_id, limit),
    ).fetchall()
