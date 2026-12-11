-- Run as PostgreSQL administrator. These settings require a PostgreSQL restart.
ALTER SYSTEM SET wal_level = 'logical';
ALTER SYSTEM SET max_replication_slots = '10';
ALTER SYSTEM SET max_wal_senders = '10';
ALTER SYSTEM SET wal_sender_timeout = '60s';
