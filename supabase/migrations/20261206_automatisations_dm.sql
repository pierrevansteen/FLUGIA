-- Automatisations DM (section « Automatisations » du Pilotage) : tables lues/écrites par les fonctions
-- meta-webhook et r, et par l'interface. RLS activé sans politique : seules la clé service (fonctions) et
-- la connexion Postgres de l'interface y ont accès.

CREATE TABLE IF NOT EXISTS ui_dm_automations (
  id TEXT PRIMARY KEY,
  nom TEXT NOT NULL,
  reseau TEXT NOT NULL,
  publication TEXT,
  mots_cles TEXT,
  exiger_abonnement INTEGER DEFAULT 0,
  reponse_publique TEXT,
  message TEXT,
  bouton TEXT,
  lien TEXT,
  message_abonnement TEXT,
  bouton_abonnement TEXT,
  actif INTEGER DEFAULT 1,
  cree_le TEXT,
  maj_le TEXT
);

CREATE TABLE IF NOT EXISTS ui_dm_contacts (
  id TEXT PRIMARY KEY,
  automation_id TEXT NOT NULL,
  reseau TEXT NOT NULL,
  user_id TEXT,
  username TEXT,
  nom TEXT,
  profil_url TEXT,
  commentaire TEXT,
  comment_id TEXT,
  statut TEXT,
  lien_code TEXT,
  message TEXT,
  relances INTEGER DEFAULT 0,
  erreur TEXT,
  cree_le TEXT,
  maj_le TEXT,
  envoye_le TEXT
);

CREATE TABLE IF NOT EXISTS ui_dm_liens (
  code TEXT PRIMARY KEY,
  automation_id TEXT,
  contact_id TEXT,
  url TEXT NOT NULL,
  cree_le TEXT
);

CREATE TABLE IF NOT EXISTS ui_dm_clics (
  id TEXT PRIMARY KEY,
  code TEXT NOT NULL,
  automation_id TEXT,
  contact_id TEXT,
  clique_le TEXT NOT NULL,
  robot INTEGER DEFAULT 0,
  agent TEXT,
  referent TEXT
);

CREATE TABLE IF NOT EXISTS ui_dm_evenements (
  id TEXT PRIMARY KEY,
  le TEXT NOT NULL,
  automation_id TEXT,
  contact_id TEXT,
  type TEXT NOT NULL,
  detail TEXT
);

ALTER TABLE public.ui_dm_automations ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ui_dm_contacts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ui_dm_liens ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ui_dm_clics ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ui_dm_evenements ENABLE ROW LEVEL SECURITY;

CREATE INDEX IF NOT EXISTS ui_dm_contacts_user ON ui_dm_contacts (reseau, user_id, statut);
CREATE INDEX IF NOT EXISTS ui_dm_clics_auto ON ui_dm_clics (automation_id, clique_le);

-- Les fonctions passent par l'API (rôle service_role), qui n'a pas de droits par défaut sur les nouvelles tables de ce projet.
GRANT SELECT, INSERT, UPDATE, DELETE ON ui_dm_automations, ui_dm_contacts, ui_dm_liens, ui_dm_clics, ui_dm_evenements TO service_role;

-- Deux liens par message, chacun suivi ou non.
ALTER TABLE ui_dm_automations ADD COLUMN IF NOT EXISTS lien_suivi INTEGER DEFAULT 1;
ALTER TABLE ui_dm_automations ADD COLUMN IF NOT EXISTS bouton2 TEXT;
ALTER TABLE ui_dm_automations ADD COLUMN IF NOT EXISTS lien2 TEXT;
ALTER TABLE ui_dm_automations ADD COLUMN IF NOT EXISTS lien2_suivi INTEGER DEFAULT 1;
ALTER TABLE ui_dm_liens ADD COLUMN IF NOT EXISTS no INTEGER DEFAULT 1;
ALTER TABLE ui_dm_clics ADD COLUMN IF NOT EXISTS no INTEGER DEFAULT 1;

-- Plusieurs Pages Facebook / comptes Instagram (une seule app Meta).
CREATE TABLE IF NOT EXISTS ui_dm_comptes (
  id TEXT PRIMARY KEY, nom TEXT, page_id TEXT, ig_id TEXT, ig_username TEXT, page_token TEXT, statut TEXT,
  actif INTEGER DEFAULT 1, connecte_le TEXT
);
ALTER TABLE public.ui_dm_comptes ENABLE ROW LEVEL SECURITY;
GRANT SELECT, INSERT, UPDATE, DELETE ON ui_dm_comptes TO service_role;
ALTER TABLE ui_dm_automations ADD COLUMN IF NOT EXISTS compte_id TEXT;

-- Pages entreprise LinkedIn (relevé des commentaires par la fonction linkedin-poll).
ALTER TABLE ui_dm_comptes ADD COLUMN IF NOT EXISTS reseau TEXT DEFAULT 'meta';
ALTER TABLE ui_dm_comptes ADD COLUMN IF NOT EXISTS org_urn TEXT;
ALTER TABLE ui_dm_comptes ADD COLUMN IF NOT EXISTS token_expire TEXT;
ALTER TABLE ui_dm_comptes ADD COLUMN IF NOT EXISTS refresh_token TEXT;
-- Relevé toutes les 10 minutes (extensions pg_cron et pg_net de Supabase).
CREATE EXTENSION IF NOT EXISTS pg_cron;
CREATE EXTENSION IF NOT EXISTS pg_net;
SELECT cron.schedule('dm-linkedin-releve', '*/10 * * * *', $$
  SELECT net.http_post(url := 'https://fklqbarlyxyzxvlsnaeu.supabase.co/functions/v1/linkedin-poll',
                       headers := '{"Content-Type": "application/json"}'::jsonb, body := '{}'::jsonb)
$$);

-- Interface du Pilotage (utilisateur lecture_tableau, RLS activé) : lecture et écriture des tables d'automatisations.
GRANT SELECT, INSERT, UPDATE, DELETE ON ui_dm_automations, ui_dm_contacts, ui_dm_liens, ui_dm_clics, ui_dm_evenements TO lecture_tableau;
DO $$ DECLARE t text; BEGIN
  FOREACH t IN ARRAY ARRAY['ui_dm_automations','ui_dm_contacts','ui_dm_liens','ui_dm_clics','ui_dm_evenements','ui_dm_comptes'] LOOP
    EXECUTE format('DROP POLICY IF EXISTS interface_ecriture ON public.%I', t);
    EXECUTE format('CREATE POLICY interface_ecriture ON public.%I FOR ALL TO lecture_tableau USING (true) WITH CHECK (true)', t);
  END LOOP;
END $$;
-- Comptes : l'interface ne voit pas les jetons et ne peut changer que la case « Utiliser ».
REVOKE ALL ON ui_dm_comptes FROM lecture_tableau;
GRANT SELECT (id, reseau, nom, page_id, ig_id, ig_username, org_urn, statut, actif, connecte_le, token_expire) ON ui_dm_comptes TO lecture_tableau;
GRANT UPDATE (actif) ON ui_dm_comptes TO lecture_tableau;
