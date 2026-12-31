-- Copyright (c) 2026- Tight Line LLC
-- SPDX-License-Identifier: MIT

-- The demo database the documentation's screenshots survey: an invented
-- online shop. Every value is made up here, from short lists, so nothing in
-- it is anyone's data. Dates are relative to now, so the size windows always
-- have rows in them.

CREATE TABLE customers (
    id integer PRIMARY KEY,
    name text NOT NULL,
    email text NOT NULL UNIQUE,
    phone text,
    notes text,
    created_at timestamptz NOT NULL
);

CREATE TABLE categories (
    id integer PRIMARY KEY,
    name text NOT NULL
);

CREATE TABLE products (
    id integer PRIMARY KEY,
    name text NOT NULL,
    description text,
    category_id integer NOT NULL REFERENCES categories (id)
);

CREATE TABLE orders (
    id integer PRIMARY KEY,
    customer_id integer NOT NULL REFERENCES customers (id),
    status text NOT NULL,
    shipping_address text,
    created_at timestamptz NOT NULL
);

CREATE TABLE order_items (
    id integer PRIMARY KEY,
    order_id integer NOT NULL REFERENCES orders (id),
    product_id integer NOT NULL REFERENCES products (id),
    quantity integer NOT NULL
);

CREATE TABLE reviews (
    id integer PRIMARY KEY,
    product_id integer NOT NULL REFERENCES products (id),
    customer_id integer NOT NULL REFERENCES customers (id),
    body text,
    created_at timestamptz NOT NULL
);

CREATE TABLE vendors (
    id integer PRIMARY KEY,
    name text NOT NULL,
    contact_phone text,
    website text
);

CREATE TABLE events (
    id integer PRIMARY KEY,
    ip_address text,
    user_agent text,
    payload jsonb,
    created_at timestamptz NOT NULL
);

-- The price lists the shop's suppliers sent, each kept whole. Its text fills
-- the database, so the survey suggests shortening it. The text is stored as it
-- is, since PostgreSQL would compress the repeated lines to almost nothing.
CREATE TABLE import_log (
    id integer PRIMARY KEY,
    file_name text NOT NULL,
    contents text,
    imported_at timestamptz NOT NULL
);
ALTER TABLE import_log ALTER COLUMN contents SET STORAGE EXTERNAL;
CREATE INDEX import_log_imported_at ON import_log (imported_at);

CREATE TABLE orders_backup_2023 (LIKE orders);

CREATE TABLE tmp_import_0412 (
    line integer,
    raw text,
    created_at timestamptz
);

-- Invented first and last names, streets and words to build values from.
CREATE TEMP TABLE first_names (n integer, v text);
INSERT INTO first_names
SELECT ordinality, v
FROM unnest(ARRAY[
    'Avery', 'Blake', 'Casey', 'Dana', 'Emery', 'Finley', 'Gray', 'Harper',
    'Indy', 'Jules', 'Kai', 'Lane', 'Morgan', 'Noel', 'Oakley', 'Parker',
    'Quinn', 'Reese', 'Sage', 'Tatum'
]) WITH ORDINALITY AS t (v, ordinality);

CREATE TEMP TABLE last_names (n integer, v text);
INSERT INTO last_names
SELECT ordinality, v
FROM unnest(ARRAY[
    'Ashdown', 'Brightwater', 'Copperfield', 'Dunmore', 'Elmswood', 'Foxglove',
    'Greystone', 'Hollowell', 'Ironside', 'Juniper', 'Kettering', 'Larkspur',
    'Marrowby', 'Northcott', 'Oakhurst', 'Pennywhistle', 'Quillfeather'
]) WITH ORDINALITY AS t (v, ordinality);

CREATE TEMP TABLE streets (n integer, v text);
INSERT INTO streets
SELECT ordinality, v
FROM unnest(ARRAY[
    'Example Lane', 'Sample Street', 'Placeholder Road', 'Fictional Avenue',
    'Demo Court', 'Testing Way', 'Mockingbird Row'
]) WITH ORDINALITY AS t (v, ordinality);

INSERT INTO customers
SELECT
    i,
    f.v || ' ' || l.v,
    lower(f.v) || '.' || lower(l.v) || i || '@example.com',
    '555-01' || lpad((i % 100)::text, 2, '0'),
    CASE i % 4
        WHEN 0 THEN 'Asked to be called back at 555-0142 about a late parcel.'
        WHEN 1 THEN 'Prefers email: write to ' || lower(f.v) || '@example.com before shipping.'
        WHEN 2 THEN 'Gift order for ' || f2.v || ' ' || l.v || ', wrap it please.'
        ELSE NULL
    END,
    now() - make_interval(days => (i * 7) % 400)
FROM generate_series(1, 240) AS i
JOIN first_names AS f ON f.n = 1 + i % 20
JOIN first_names AS f2 ON f2.n = 1 + (i * 3) % 20
JOIN last_names AS l ON l.n = 1 + (i * 7) % 17;

INSERT INTO categories VALUES
    (1, 'Kitchen'), (2, 'Garden'), (3, 'Toys'), (4, 'Books'), (5, 'Outdoor');

INSERT INTO products
SELECT
    i,
    (ARRAY['Teapot', 'Trowel', 'Kite', 'Notebook', 'Lantern', 'Colander', 'Rake', 'Puzzle'])[1 + i % 8]
        || ' ' || i,
    'A sturdy, everyday ' || lower((ARRAY['teapot', 'trowel', 'kite', 'notebook', 'lantern', 'colander', 'rake', 'puzzle'])[1 + i % 8])
        || ' in ' || (ARRAY['blue', 'green', 'red', 'oak', 'steel'])[1 + i % 5] || '.',
    1 + i % 5
FROM generate_series(1, 60) AS i;

INSERT INTO orders
SELECT
    i,
    1 + (i * 13) % 240,
    (ARRAY['placed', 'paid', 'shipped', 'delivered', 'returned'])[1 + i % 5],
    (10 + i % 90) || ' ' || s.v || ', Exampleton',
    now() - make_interval(days => (i * 3) % 400, hours => i % 24)
FROM generate_series(1, 900) AS i
JOIN streets AS s ON s.n = 1 + i % 7;

INSERT INTO order_items
SELECT i, 1 + (i - 1) / 2, 1 + (i * 11) % 60, 1 + i % 4
FROM generate_series(1, 1800) AS i;

INSERT INTO reviews
SELECT
    i,
    1 + (i * 5) % 60,
    1 + (i * 17) % 240,
    (ARRAY[
        'Works well, would buy again.',
        'Arrived late but in good shape.',
        'My neighbour ' || f.v || ' loved it too.',
        'Smaller than it looks.'
    ])[1 + i % 4],
    now() - make_interval(days => (i * 5) % 400)
FROM generate_series(1, 300) AS i
JOIN first_names AS f ON f.n = 1 + i % 20;

INSERT INTO vendors
SELECT
    i,
    (ARRAY['Kettle & Co', 'Garden Goods Ltd', 'Paper Kite Supply', 'Lantern Works', 'Example Traders'])[i],
    '555-02' || lpad(i::text, 2, '0'),
    'https://vendor' || i || '.example.com'
FROM generate_series(1, 5) AS i;

INSERT INTO events
SELECT
    i,
    '192.0.2.' || (i % 250),
    (ARRAY['ExampleBrowser/1.0', 'DemoClient/2.3', 'SampleApp/4.1'])[1 + i % 3],
    jsonb_build_object(
        'action', (ARRAY['view', 'add_to_cart', 'checkout'])[1 + i % 3],
        'user', jsonb_build_object(
            'email', lower(f.v) || i || '@example.com',
            'ip', '198.51.100.' || (i % 250)
        )
    ),
    now() - make_interval(days => i % 400, mins => i)
FROM generate_series(1, 1200) AS i
JOIN first_names AS f ON f.n = 1 + i % 20;

INSERT INTO import_log
SELECT
    i,
    'price-list-' || i || '.csv',
    'sku,product,price' || repeat(E'\n' || (1000 + i % 60) || ',Teapot ' || i || ',19.50', 9000),
    now() - make_interval(days => i % 400, mins => i)
FROM generate_series(1, 600) AS i;

INSERT INTO orders_backup_2023
SELECT * FROM orders WHERE id <= 200;

INSERT INTO tmp_import_0412
SELECT i, 'row ' || i, now() - interval '240 days' FROM generate_series(1, 50) AS i;

ANALYZE;
