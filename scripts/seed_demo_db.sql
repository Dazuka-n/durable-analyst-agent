-- Demo e-commerce schema for the durable analyst agent.
-- Runs on first Postgres start via /docker-entrypoint-initdb.d/ (see infra/docker/compose.yml)
-- and in CI via psql. Idempotent: safe to re-run against an already seeded database.
--
-- Data is deterministic on purpose (ADR-004): eval tasks assert on exact answers, so the
-- seed must produce identical rows on every machine. No random(); every "random" value is
-- a hash of the row number.

-- 28-bit hash of an integer (7 hex chars, so never negative, no abs() overflow). Replaces random() so reseeds are identical.
CREATE OR REPLACE FUNCTION demo_hash(n integer, salt text) RETURNS integer
LANGUAGE sql IMMUTABLE AS $$
  SELECT ('x' || substr(md5(salt || ':' || n::text), 1, 7))::bit(28)::integer
$$;

CREATE TABLE IF NOT EXISTS customers (
  id          integer PRIMARY KEY,
  name        text NOT NULL,
  email       text NOT NULL UNIQUE,
  country     text NOT NULL,
  signup_date date NOT NULL
);
COMMENT ON TABLE customers IS 'One row per registered shopper. 200 rows.';
COMMENT ON COLUMN customers.country IS 'ISO 3166-1 alpha-2 code (US, DE, GB, FR, IN, BR, JP, AU).';
COMMENT ON COLUMN customers.signup_date IS 'Date the account was created (2022). All orders are 2023 or later.';

CREATE TABLE IF NOT EXISTS products (
  id         integer PRIMARY KEY,
  name       text NOT NULL,
  category   text NOT NULL,
  unit_price numeric(10, 2) NOT NULL CHECK (unit_price > 0)
);
COMMENT ON TABLE products IS 'Catalogue. 50 rows across 5 categories.';
COMMENT ON COLUMN products.category IS 'One of: electronics, books, clothing, home, sports.';
COMMENT ON COLUMN products.unit_price IS 'Current list price. Price actually paid lives in order_items.unit_price.';

CREATE TABLE IF NOT EXISTS orders (
  id          integer PRIMARY KEY,
  customer_id integer NOT NULL REFERENCES customers (id),
  order_date  date NOT NULL,
  status      text NOT NULL CHECK (status IN ('pending', 'shipped', 'delivered', 'cancelled'))
);
COMMENT ON TABLE orders IS 'Order headers, 2023-01-01 .. 2024-12-31. 2,000 rows. Order total = sum of its order_items.';
COMMENT ON COLUMN orders.status IS 'pending | shipped | delivered | cancelled. Revenue analyses usually exclude cancelled.';
COMMENT ON COLUMN orders.order_date IS 'Date the order was placed.';

CREATE TABLE IF NOT EXISTS order_items (
  id         integer PRIMARY KEY,
  order_id   integer NOT NULL REFERENCES orders (id),
  product_id integer NOT NULL REFERENCES products (id),
  quantity   integer NOT NULL CHECK (quantity > 0),
  unit_price numeric(10, 2) NOT NULL
);
COMMENT ON TABLE order_items IS 'Order lines, exactly 3 per order (6,000 rows). Line total = quantity * unit_price.';
COMMENT ON COLUMN order_items.unit_price IS 'Price paid per unit at order time (equals products.unit_price in this seed).';
COMMENT ON COLUMN order_items.quantity IS 'Units ordered, 1..5.';

CREATE INDEX IF NOT EXISTS orders_customer_id_idx ON orders (customer_id);
CREATE INDEX IF NOT EXISTS orders_order_date_idx ON orders (order_date);
CREATE INDEX IF NOT EXISTS order_items_order_id_idx ON order_items (order_id);
CREATE INDEX IF NOT EXISTS order_items_product_id_idx ON order_items (product_id);

INSERT INTO customers (id, name, email, country, signup_date)
SELECT i,
       'Customer ' || i,
       'customer' || i || '@example.com',
       (ARRAY['US', 'US', 'US', 'DE', 'GB', 'FR', 'IN', 'BR', 'JP', 'AU'])[1 + demo_hash(i, 'country') % 10],
       date '2022-01-01' + demo_hash(i, 'signup') % 365
FROM generate_series(1, 200) AS i
ON CONFLICT (id) DO NOTHING;

INSERT INTO products (id, name, category, unit_price)
SELECT i,
       (ARRAY['Electronics', 'Book', 'Apparel', 'Home', 'Sports'])[1 + (i - 1) % 5] || ' item ' || i,
       (ARRAY['electronics', 'books', 'clothing', 'home', 'sports'])[1 + (i - 1) % 5],
       5 + (demo_hash(i, 'price') % 19500) / 100.0
FROM generate_series(1, 50) AS i
ON CONFLICT (id) DO NOTHING;

INSERT INTO orders (id, customer_id, order_date, status)
SELECT i,
       1 + demo_hash(i, 'customer') % 200,
       date '2023-01-01' + demo_hash(i, 'date') % 731,
       (ARRAY['delivered', 'delivered', 'delivered', 'delivered', 'delivered', 'delivered',
              'shipped', 'shipped', 'pending', 'cancelled'])[1 + demo_hash(i, 'status') % 10]
FROM generate_series(1, 2000) AS i
ON CONFLICT (id) DO NOTHING;

-- 3 lines per order: order_id = ceil(i / 3). Price copied from the catalogue.
INSERT INTO order_items (id, order_id, product_id, quantity, unit_price)
SELECT i,
       (i + 2) / 3,
       p.id,
       1 + demo_hash(i, 'qty') % 5,
       p.unit_price
FROM generate_series(1, 6000) AS i
JOIN products p ON p.id = 1 + demo_hash(i, 'product') % 50
ON CONFLICT (id) DO NOTHING;

-- Read-only role for the agent's data connection (DATA_DATABASE_URL). The owner role
-- (analyst) keeps checkpoints and run metadata; the agent's generated SQL can only read.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'analyst_ro') THEN
    CREATE ROLE analyst_ro LOGIN PASSWORD 'analyst_ro';
  END IF;
END
$$;

GRANT CONNECT ON DATABASE analyst TO analyst_ro;
GRANT USAGE ON SCHEMA public TO analyst_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO analyst_ro;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO analyst_ro;
-- Server-side ceiling; the adapter also sets STATEMENT_TIMEOUT_MS per transaction (SET LOCAL).
ALTER ROLE analyst_ro SET statement_timeout = '10s';
ALTER ROLE analyst_ro SET default_transaction_read_only = on;
