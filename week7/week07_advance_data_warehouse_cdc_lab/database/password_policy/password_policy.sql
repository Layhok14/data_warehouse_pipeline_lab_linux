-- Run as postgres in database "postgres", on a server started with compose.policy.yaml.
CREATE EXTENSION IF NOT EXISTS credcheck;
CREATE EXTENSION IF NOT EXISTS pg_cron;

-- Locks end after 60 minutes, as in the portal.
CREATE OR REPLACE FUNCTION public.release_expired_locks() RETURNS integer
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    SELECT count(pg_banned_role_reset(r.rolname))::integer
    FROM pg_banned_role b JOIN pg_roles r ON r.oid = b.roleid
    WHERE b.banned_date < now() - interval '60 minutes'
$$;
REVOKE ALL ON FUNCTION public.release_expired_locks() FROM PUBLIC;
SELECT cron.schedule('release-expired-locks', '* * * * *', 'SELECT public.release_expired_locks()');
