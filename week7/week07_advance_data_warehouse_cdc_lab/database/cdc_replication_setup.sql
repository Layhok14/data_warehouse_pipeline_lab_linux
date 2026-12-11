-- Run as PostgreSQL administrator while connected to loan_oltp.
-- Set the role password separately with: \password debezium_user

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'debezium_user') THEN
        CREATE ROLE debezium_user WITH LOGIN REPLICATION;
    ELSE
        ALTER ROLE debezium_user WITH LOGIN REPLICATION;
    END IF;
END
$$;

GRANT CONNECT ON DATABASE loan_oltp TO debezium_user;
GRANT USAGE ON SCHEMA public TO debezium_user;
GRANT SELECT ON TABLE
    public.customers,
    public.loan_products,
    public.loan_applications,
    public.loan_status_history
TO debezium_user;

-- Future tables created by etl_user are readable by the CDC role.
ALTER DEFAULT PRIVILEGES FOR ROLE etl_user IN SCHEMA public
    GRANT SELECT ON TABLES TO debezium_user;

-- A publication is explicitly managed rather than auto-created by Debezium.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_publication WHERE pubname = 'loan_dw_publication'
    ) THEN
        EXECUTE 'CREATE PUBLICATION loan_dw_publication FOR TABLE '
             || 'public.customers, public.loan_products, '
             || 'public.loan_applications, public.loan_status_history';
    END IF;
END
$$;

-- The source tables have primary keys, so REPLICA IDENTITY DEFAULT is sufficient.
