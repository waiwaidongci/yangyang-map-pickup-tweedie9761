-- 补给模型换版：同批留出比较结论、盘点记录与更正、印单及接印入账。
-- 所有写操作按批次获取 pg_advisory_xact_lock('supply:'||dataset_id) 串行化，
-- 接印与盘点更正并发时以先提交入账的事务结果为准。

CREATE TABLE supply_switch_evaluations (
    id uuid PRIMARY KEY,
    dataset_id uuid NOT NULL REFERENCES datasets(id),
    created_by uuid NOT NULL REFERENCES users(id),
    current_power numeric(4,3) NOT NULL,
    candidate_power numeric(4,3) NOT NULL,
    threshold numeric(6,3) NOT NULL DEFAULT 4.8,
    total_demand numeric(12,3) NOT NULL CHECK (total_demand >= 0),
    payload jsonb NOT NULL,
    switch_allowed boolean NOT NULL,
    decision text CHECK (decision IN ('switch','keep')),
    decision_note text CHECK (decision_note IS NULL OR char_length(decision_note) BETWEEN 8 AND 600),
    decided_by uuid REFERENCES users(id),
    decided_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX supply_switch_dataset ON supply_switch_evaluations (dataset_id, created_at DESC, id DESC);

-- 盘点记录：同一批次每次录入/更正都是一个递增修订版本。
CREATE TABLE inventory_counts (
    id uuid PRIMARY KEY,
    dataset_id uuid NOT NULL REFERENCES datasets(id),
    revision integer NOT NULL CHECK (revision >= 1),
    kind text NOT NULL CHECK (kind IN ('count','correction')),
    total_demand numeric(12,3) NOT NULL CHECK (total_demand >= 0),
    note text NOT NULL DEFAULT '',
    created_by uuid REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (dataset_id, revision)
);

CREATE TABLE inventory_count_items (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    count_id uuid NOT NULL REFERENCES inventory_counts(id) ON DELETE CASCADE,
    stop_id text NOT NULL CHECK (char_length(stop_id) BETWEEN 1 AND 48),
    station text NOT NULL DEFAULT '',
    demand_lower numeric(12,3) NOT NULL CHECK (demand_lower >= 0),
    demand_upper numeric(12,3) NOT NULL CHECK (demand_upper >= demand_lower),
    UNIQUE (count_id, stop_id)
);
CREATE INDEX inventory_items_count ON inventory_count_items (count_id);
CREATE INDEX inventory_items_stop ON inventory_count_items (stop_id);

-- 每批次最新盘点指针，更正后原子推进。
CREATE TABLE batch_inventory_state (
    dataset_id uuid PRIMARY KEY REFERENCES datasets(id),
    latest_count_id uuid NOT NULL REFERENCES inventory_counts(id),
    latest_revision integer NOT NULL CHECK (latest_revision >= 1),
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- 印单：一张印单对应一个批次的一次地图印刷交接，创建时锁定模型版本。
CREATE TABLE print_orders (
    id uuid PRIMARY KEY,
    dataset_id uuid NOT NULL REFERENCES datasets(id),
    run_id uuid REFERENCES runs(id),
    evaluation_id uuid REFERENCES supply_switch_evaluations(id),
    order_ref text,
    model_version text NOT NULL,
    status text NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending','awaiting_revalidation','accepted','printed','cancelled')),
    items jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(items) = 'array'),
    gate_snapshot jsonb,
    validated_revision integer,
    created_by uuid NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX print_orders_batch_ref ON print_orders (dataset_id, order_ref)
    WHERE order_ref IS NOT NULL;
CREATE INDEX print_orders_batch_status ON print_orders (dataset_id, status, created_at DESC);

-- 接印凭据：一张印单至多一张有效凭据；同一操作者的幂等键重试返回原凭据。
CREATE TABLE print_acceptances (
    id uuid PRIMARY KEY,
    credential_code text NOT NULL UNIQUE,
    print_order_id uuid NOT NULL UNIQUE REFERENCES print_orders(id),
    dataset_id uuid NOT NULL REFERENCES datasets(id),
    actor_id uuid NOT NULL REFERENCES users(id),
    idempotency_key text,
    model_version text NOT NULL,
    revalidated boolean NOT NULL DEFAULT false,
    gate_snapshot jsonb NOT NULL,
    ledger_seq bigint NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (actor_id, idempotency_key)
);

-- 批次补给流水账：seq 即入账先后，并发事务按批次 advisory lock 串行后插入。
CREATE TABLE supply_ledger (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    dataset_id uuid NOT NULL REFERENCES datasets(id),
    entry_type text NOT NULL CHECK (entry_type IN (
        'switch.evaluated', 'switch.decided',
        'inventory.counted', 'inventory.corrected',
        'print_order.created', 'print.accepted'
    )),
    ref_id text NOT NULL,
    actor_id uuid REFERENCES users(id),
    payload jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(payload) = 'object'),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX supply_ledger_dataset ON supply_ledger (dataset_id, seq);
