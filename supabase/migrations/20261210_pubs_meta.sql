-- Pubs Meta (section « Pubs Meta » du Pilotage) : rapports du matin et actions proposées sur le compte publicitaire.
-- Méthode reprise de claude-ads (AgriciDaniel/claude-ads, MIT). Tables lues/écrites par l'interface (lecture_tableau)
-- et par le workflow pubs-meta.yml (DATABASE_URL). Une action n'est appliquée sur Meta qu'après validation dans l'interface.

CREATE TABLE IF NOT EXISTS ui_pubs_rapports (
  id TEXT PRIMARY KEY,
  cree_le TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT 'meta',
  analyse TEXT,      -- JSON : pubs, ensembles, décisions, contrôles d'audit, propositions
  synthese TEXT,     -- JSON : rapport rédigé par Claude (résumé, points, nouvelle série)
  erreur TEXT
);

CREATE TABLE IF NOT EXISTS ui_pubs_actions (
  id TEXT PRIMARY KEY,
  cree_le TEXT NOT NULL,
  rapport_id TEXT,
  type TEXT NOT NULL,              -- pause_ad, activate_ad, set_budget (jamais de suppression)
  cible_id TEXT NOT NULL,
  cible_nom TEXT,
  avant TEXT,                      -- JSON : état avant (sert au retour arrière et au contrôle avant écriture)
  apres TEXT,                      -- JSON : état demandé
  raison TEXT,                     -- JSON : justification et garde-fous
  statut TEXT NOT NULL DEFAULT 'proposee',  -- proposee, validee, appliquee, refusee, erreur, annulee
  decide_par TEXT,
  decide_le TEXT,
  applique_le TEXT,
  erreur TEXT,
  annule_action TEXT               -- pour un retour arrière : identifiant de l'action annulée
);

CREATE INDEX IF NOT EXISTS ui_pubs_actions_statut ON ui_pubs_actions (statut);

ALTER TABLE ui_pubs_rapports ENABLE ROW LEVEL SECURITY;  -- aucune politique : pas d'accès par l'API publique
ALTER TABLE ui_pubs_actions ENABLE ROW LEVEL SECURITY;

GRANT SELECT, INSERT, UPDATE, DELETE ON ui_pubs_rapports, ui_pubs_actions TO service_role;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'lecture_tableau') THEN
    GRANT SELECT, INSERT, UPDATE, DELETE ON ui_pubs_rapports, ui_pubs_actions TO lecture_tableau;
  END IF;
END $$;
