-- Comptes publicitaires (Google Ads, Meta Ads) connectés depuis les Paramétrages du Pilotage.
-- Le jeton est chiffré par l'application (clé CONNEXIONS_KEY, dans les secrets Streamlit et GitHub) : la base ne le voit
-- jamais en clair. La collecte (tracking.yml) et l'onglet Publicité (publicite.yml) lisent cette table avant les secrets GitHub.

CREATE TABLE IF NOT EXISTS ui_connexions (
  plateforme TEXT PRIMARY KEY,     -- google, meta
  statut TEXT NOT NULL,            -- a_choisir (autorisé, compte à choisir), connecte, deconnecte (plateforme désactivée)
  compte_id TEXT,                  -- Google : identifiant client sans tirets ; Meta : act_…
  compte_nom TEXT,
  gestionnaire_id TEXT,            -- Google : compte administrateur (login-customer-id) si le compte est géré
  jeton TEXT,                      -- chiffré (Google : jeton d'actualisation ; Meta : jeton longue durée)
  comptes TEXT,                    -- JSON : comptes accessibles proposés au choix
  expire_le TEXT,                  -- Meta : fin de validité du jeton
  connecte_par TEXT,
  maj_le TEXT,
  erreur TEXT
);

ALTER TABLE ui_connexions ENABLE ROW LEVEL SECURITY;  -- aucune politique : pas d'accès par l'API publique

GRANT SELECT, INSERT, UPDATE, DELETE ON ui_connexions TO service_role;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'lecture_tableau') THEN
    GRANT SELECT, INSERT, UPDATE, DELETE ON ui_connexions TO lecture_tableau;
  END IF;
END $$;
