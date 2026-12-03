-- Hosts such as Supabase expose tables in the public schema through an automatic REST API. Switching on row level
-- security with no policies makes that API return nothing. The app connects as the table owner (which bypasses RLS),
-- so it is unaffected. Every later migration that adds a table must do the same (a test enforces this).
DO $$
DECLARE t text;
BEGIN
  FOR t IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' LOOP
    EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', t);
  END LOOP;
END $$;
